from __future__ import annotations

import hashlib
import io
import json
import logging
import os
import shutil
import uuid
import zipfile
from datetime import datetime
from pathlib import Path
from typing import Any

from ..core.db import Database
from ..core.events import EventBus
from ..core.timeutil import now_iso, to_local_iso
from .media import MediaStore

log = logging.getLogger(__name__)

FORMAT = "agentluo-lite-data"
FORMAT_VERSION = 2
CHAT_TABLES = ("messages", "chat_rounds", "call_records")
MEMORY_TABLES = (
    "memory_items",
    "memory_chunks",
    "context_state",
    "user_profile",
    "preferences",
    "dynamic_posts",
    "dynamic_comments",
    "dynamic_read_state",
    "events",
    "event_notifications",
    "knowledge_songs",
    "proactive_state",
)
ALL_TABLES = (*CHAT_TABLES, *MEMORY_TABLES)


class TransferError(ValueError):
    pass


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


class TransferService:
    """本地数据备份/恢复：ZIP（agentluo-lite-data v2）、阅读副本（Markdown/TXT）、替换前自动备份。"""

    def __init__(
        self,
        db: Database,
        media_store: MediaStore,
        backups_dir: Path,
        *,
        events: EventBus | None = None,
        memory: Any | None = None,
    ) -> None:
        self.db = db
        self.media = media_store
        self.backups_dir = Path(backups_dir)
        self.backups_dir.mkdir(parents=True, exist_ok=True)
        self.events = events
        self.memory = memory
        self._previews: dict[str, dict[str, Any]] = {}

    # ------------------------------------------------------------------ 导出
    def _columns(self, table: str) -> list[str]:
        return [row["name"] for row in self.db.query(f"PRAGMA table_info({table})")]

    def _export_table(self, table: str, scope: str) -> list[dict[str, Any]]:
        columns = self._columns(table)
        if table == "memory_chunks":
            keep = [c for c in columns if c not in {"embedding", "embedding_model", "embedding_dim"}]
            rows = self.db.query(f"SELECT {', '.join(keep)} FROM {table}")
            for row in rows:
                row["index_state"] = "pending" if row.get("index_state") != "stale" else "pending"
                row["retry_count"] = 0
                row["next_retry_at"] = None
            return rows
        return self.db.query(f"SELECT * FROM {table}")

    def _build_payload(self, scope: str) -> dict[str, Any]:
        if scope not in {"all", "chat", "memory"}:
            raise TransferError("scope 只能是 all、chat 或 memory")
        tables = ALL_TABLES if scope == "all" else CHAT_TABLES if scope == "chat" else MEMORY_TABLES
        data: dict[str, Any] = {"format": FORMAT, "version": FORMAT_VERSION, "scope": scope, "exported_at": now_iso(), "tables": {}}
        for table in tables:
            data["tables"][table] = self._export_table(table, scope)
        return data

    def _media_items(self, scope: str) -> list[dict[str, Any]]:
        rows = self.db.query("SELECT * FROM media ORDER BY created_at")
        items: list[dict[str, Any]] = []
        for row in rows:
            path = Path(row["path"])
            if not path.is_file():
                continue
            blob = path.read_bytes()
            if _sha256(blob) != row["sha256"]:
                continue
            name = path.name
            items.append(
                {
                    "id": row["id"],
                    "kind": row["kind"],
                    "mime_type": row["mime_type"],
                    "sha256": row["sha256"],
                    "size_bytes": row["size_bytes"],
                    "width": row["width"],
                    "height": row["height"],
                    "duration_ms": row["duration_ms"],
                    "original_name": row["original_name"],
                    "created_at": row["created_at"],
                    "file": f"media/{row['id']}/{name}",
                }
            )
        return items

    def export_zip(self, target: Path, *, scope: str = "all") -> Path:
        target = Path(target)
        target.parent.mkdir(parents=True, exist_ok=True)
        data = self._build_payload(scope)
        media_items = self._media_items(scope)
        data["media"] = media_items
        data_bytes = json.dumps(data, ensure_ascii=False, indent=2).encode("utf-8")
        manifest = {
            "format": FORMAT,
            "version": FORMAT_VERSION,
            "scope": scope,
            "exported_at": data["exported_at"],
            "counts": {table: len(rows) for table, rows in data["tables"].items()},
            "media_count": len(media_items),
            "files": {"data.json": _sha256(data_bytes)},
            "media_hashes": {item["id"]: item["sha256"] for item in media_items},
        }
        fd, tmp = tempfile_path(target.parent)
        try:
            with os.fdopen(fd, "wb") as raw:
                with zipfile.ZipFile(raw, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as archive:
                    archive.writestr("manifest.json", json.dumps(manifest, ensure_ascii=False, indent=2))
                    archive.writestr("data.json", data_bytes)
                    for item in media_items:
                        row = self.db.query_one("SELECT path FROM media WHERE id=?", (item["id"],))
                        if row and Path(row["path"]).is_file():
                            archive.write(row["path"], item["file"])
            os.replace(tmp, target)
        finally:
            if os.path.exists(tmp):
                try:
                    os.unlink(tmp)
                except OSError:
                    pass
        return target

    def export_readable(self, target: Path, *, scope: str = "all", fmt: str = "markdown") -> Path:
        target = Path(target)
        target.parent.mkdir(parents=True, exist_ok=True)
        text = self.render_readable(scope=scope, fmt=fmt)
        target.write_text(text, encoding="utf-8")
        return target

    def render_readable(self, *, scope: str = "all", fmt: str = "markdown") -> str:
        tz = "Asia/Shanghai"
        lines: list[str] = []
        md = fmt == "markdown"
        lines.append("# AgentLuo Lite 聊天与记忆阅读副本" if md else "AgentLuo Lite 聊天与记忆阅读副本")
        lines.append("")
        lines.append("> 这是供阅读的副本，不能用于恢复数据；恢复请使用 ZIP 备份。")
        lines.append(f"导出时间：{to_local_iso(now_iso(), tz)}　范围：{scope}")
        lines.append("")
        if scope in {"all", "chat"}:
            lines.append("## 聊天记录" if md else "=== 聊天记录 ===")
            for row in self.db.query("SELECT * FROM messages WHERE is_ephemeral=0 ORDER BY seq"):
                role = {"user": "用户", "assistant": "洛天依", "system": "系统"}.get(row["role"], row["role"])
                stamp = to_local_iso(row["created_at"], tz)
                if md:
                    lines.append(f"- **{stamp} · {role}**：{str(row['content']).replace(chr(10), ' ')}")
                else:
                    lines.append(f"{stamp} [{role}] {row['content']}")
            lines.append("")
        if scope in {"all", "memory"}:
            profile = self.db.query_one("SELECT description FROM user_profile WHERE id=1")
            state = self.db.query_one("SELECT summary FROM context_state WHERE id=1")
            prefs = self.db.query_one("SELECT * FROM preferences WHERE id=1") or {}
            lines.append("## 对话概要" if md else "=== 对话概要 ===")
            lines.append(str((state or {}).get("summary") or "（无）"))
            lines.append("")
            lines.append("## 用户画像" if md else "=== 用户画像 ===")
            lines.append(str((profile or {}).get("description") or "（无）"))
            lines.append("")
            lines.append("## 相处约定" if md else "=== 相处约定 ===")
            for key, label in (("address", "称呼"), ("expression", "表达习惯"), ("wish", "相处愿望"), ("agreement", "正式约定")):
                if prefs.get(key):
                    lines.append(f"- {label}：{prefs[key]}" if md else f"{label}：{prefs[key]}")
            lines.append("")
            lines.append("## 长期记忆" if md else "=== 长期记忆 ===")
            for row in self.db.query("SELECT * FROM memory_items WHERE history_only=0 ORDER BY occurred_at"):
                lines.append(f"- [{row['kind']}] {to_local_iso(row['occurred_at'], tz)}：{str(row['content']).replace(chr(10), ' ')}")
            lines.append("")
            lines.append("## 动态" if md else "=== 动态 ===")
            for row in self.db.query("SELECT * FROM dynamic_posts WHERE status='published' ORDER BY created_at"):
                author = "洛天依" if row["author_type"] == "agent" else "用户"
                lines.append(f"- {to_local_iso(row['created_at'], tz)} · {author}：{str(row['content']).replace(chr(10), ' ')}")
            lines.append("")
        return "\n".join(lines) + "\n"

    # ------------------------------------------------------------------ 预览
    def _load_archive(self, archive_path: Path, scope: str | None = None) -> dict[str, Any]:
        archive_path = Path(archive_path)
        if not archive_path.is_file():
            raise TransferError("备份文件不存在")
        max_bytes = 1024 * 1024 * 1024
        if archive_path.stat().st_size > max_bytes:
            raise TransferError("备份文件过大")
        try:
            archive = zipfile.ZipFile(archive_path, "r")
        except zipfile.BadZipFile as exc:
            raise TransferError("不是有效的 ZIP 备份文件") from exc
        with archive:
            infos = archive.infolist()
            if len(infos) > 4096:
                raise TransferError("备份包条目过多")
            total = 0
            for info in infos:
                name = info.filename
                if name.startswith("/") or ".." in Path(name).parts or "\\" in name and ".." in name.split("\\"):
                    raise TransferError("备份包包含非法路径")
                if info.compress_type not in {zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED}:
                    raise TransferError("备份包使用了不支持的压缩方式")
                if info.file_size > 64 * 1024 * 1024:
                    raise TransferError("备份包内单个文件过大")
                total += info.file_size
                if total > 2 * 1024 * 1024 * 1024:
                    raise TransferError("备份包解压后体积过大")
            names = {info.filename for info in infos}
            if "manifest.json" not in names or "data.json" not in names:
                raise TransferError("备份包缺少 manifest.json 或 data.json")
            try:
                manifest = json.loads(archive.read("manifest.json").decode("utf-8"))
                data_bytes = archive.read("data.json")
                data = json.loads(data_bytes.decode("utf-8"))
            except (ValueError, UnicodeDecodeError, KeyError) as exc:
                raise TransferError("备份包元数据损坏") from exc
            if manifest.get("format") != FORMAT:
                if manifest.get("format") == "agentluo-data":
                    raise TransferError("当前版本暂不支持直接导入上游服务端归档，请使用 AgentLuo Lite 导出的 ZIP 备份")
                raise TransferError(f"不支持的备份格式：{manifest.get('format')}")
            if manifest.get("version") != FORMAT_VERSION:
                raise TransferError(f"不支持的备份版本：{manifest.get('version')}")
            if _sha256(data_bytes) != (manifest.get("files") or {}).get("data.json"):
                raise TransferError("data.json 校验失败（sha256 不匹配）")
            if data.get("format") != FORMAT or data.get("version") != FORMAT_VERSION:
                raise TransferError("data.json 格式或版本不符")
            tables = data.get("tables")
            if not isinstance(tables, dict):
                raise TransferError("备份数据缺少 tables")
            media_items = data.get("media") or []
            warnings: list[str] = []
            blobs: dict[str, bytes] = {}
            for item in media_items:
                file_name = item.get("file")
                digest = item.get("sha256")
                if not file_name or file_name not in names:
                    warnings.append(f"缺少媒体文件：{item.get('id')}")
                    continue
                payload = archive.read(file_name)
                if _sha256(payload) != digest:
                    raise TransferError(f"媒体校验失败：{item.get('id')}")
                blobs[item["id"]] = payload
            import_scope = scope or manifest.get("scope") or "all"
            if import_scope not in {"all", "chat", "memory"}:
                raise TransferError("备份范围非法")
            allowed = set(ALL_TABLES if import_scope == "all" else CHAT_TABLES if import_scope == "chat" else MEMORY_TABLES)
            filtered = {table: rows for table, rows in tables.items() if table in allowed and isinstance(rows, list)}
            counts = {table: len(rows) for table, rows in filtered.items()}
            return {
                "manifest": manifest,
                "data": data,
                "tables": filtered,
                "media": media_items,
                "media_blobs": blobs,
                "scope": import_scope,
                "counts": counts,
                "warnings": warnings,
                "archive_path": str(archive_path),
            }

    def preview_import(self, archive_path: Path, *, scope: str | None = None) -> dict[str, Any]:
        loaded = self._load_archive(archive_path, scope)
        preview_id = uuid.uuid4().hex
        self._previews[preview_id] = loaded
        return {
            "preview_id": preview_id,
            "scope": loaded["scope"],
            "counts": loaded["counts"],
            "media_count": len(loaded["media"]),
            "warnings": loaded["warnings"],
            "exported_at": loaded["data"].get("exported_at"),
            "archive_path": loaded["archive_path"],
        }

    # ------------------------------------------------------------------ 提交
    def _restore_rows(self, table: str, rows: list[dict[str, Any]], *, replace: bool) -> tuple[int, int]:
        if table not in ALL_TABLES:
            return 0, 0
        target_columns = set(self._columns(table))
        inserted = 0
        skipped = 0
        with self.db.transaction():
            for row in rows:
                if not isinstance(row, dict):
                    skipped += 1
                    continue
                values = {k: v for k, v in row.items() if k in target_columns}
                if table == "memory_chunks":
                    values["index_state"] = "pending"
                    values["retry_count"] = 0
                    values["next_retry_at"] = None
                    values["embedding"] = None
                    values["embedding_model"] = None
                    values["embedding_dim"] = None
                if table == "knowledge_songs":
                    values["memory_id"] = None
                if not values:
                    skipped += 1
                    continue
                columns = ", ".join(values.keys())
                placeholders = ", ".join("?" for _ in values)
                try:
                    if replace:
                        self.db.execute(f"INSERT OR REPLACE INTO {table} ({columns}) VALUES ({placeholders})", list(values.values()))
                        inserted += 1
                    else:
                        cursor = self.db.execute(f"INSERT OR IGNORE INTO {table} ({columns}) VALUES ({placeholders})", list(values.values()))
                        if cursor.rowcount > 0:
                            inserted += 1
                        else:
                            skipped += 1
                except Exception as exc:  # noqa: BLE001
                    log.info("导入表 %s 单行失败（已跳过）：%s", table, exc)
                    skipped += 1
        return inserted, skipped

    def _restore_media(self, loaded: dict[str, Any]) -> tuple[int, int]:
        inserted = 0
        skipped = 0
        allowed = {"all", "chat", "memory"}
        for item in loaded["media"]:
            media_id = str(item.get("id") or "")
            blob = loaded["media_blobs"].get(media_id)
            if not media_id or blob is None or "/" in media_id or "\\" in media_id or ".." in media_id:
                skipped += 1
                continue
            existing = self.db.query_one("SELECT id FROM media WHERE id=?", (media_id,))
            if existing is not None and loaded.get("_mode") == "merge":
                skipped += 1
                continue
            ext = Path(str(item.get("file") or "content.bin")).suffix.lstrip(".") or "bin"
            folder = self.media.media_dir / media_id
            folder.mkdir(parents=True, exist_ok=True)
            target = folder / f"content.{ext}"
            target.write_bytes(blob)
            ts = item.get("created_at") or now_iso()
            self.db.execute(
                "INSERT OR REPLACE INTO media(id, kind, mime_type, path, sha256, size_bytes, width, height, duration_ms, original_name, created_at, meta_json) "
                "VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                (
                    media_id,
                    item.get("kind") or "image",
                    item.get("mime_type") or "application/octet-stream",
                    str(target),
                    item.get("sha256") or _sha256(blob),
                    item.get("size_bytes") or len(blob),
                    item.get("width"),
                    item.get("height"),
                    item.get("duration_ms"),
                    item.get("original_name"),
                    ts,
                    "{}",
                ),
            )
            inserted += 1
        return inserted, skipped

    def _backup_before_replace(self) -> Path:
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        target = self.backups_dir / f"pre-replace-{stamp}-{uuid.uuid4().hex[:6]}.zip"
        return self.export_zip(target, scope="all")

    async def commit_import(self, preview_id: str, *, mode: str = "merge", confirm_replace: bool = False) -> dict[str, Any]:
        loaded = self._previews.get(preview_id)
        if loaded is None:
            raise TransferError("预览已失效，请重新选择备份文件预览")
        if mode not in {"merge", "replace"}:
            raise TransferError("mode 只能是 merge 或 replace")
        if mode == "replace" and not confirm_replace:
            raise TransferError("替换导入需要确认 confirm_replace")
        backup_path: Path | None = None
        if mode == "replace":
            backup_path = self._backup_before_replace()
        loaded["_mode"] = mode
        tables = loaded["tables"]
        imported = 0
        skipped = 0
        with self.db.transaction():
            if mode == "replace":
                for table in loaded["tables"].keys():
                    if table in ALL_TABLES:
                        self.db.execute(f"DELETE FROM {table}")
                if loaded["scope"] == "all":
                    self.db.execute("DELETE FROM media")
            for table, rows in tables.items():
                ins, skip = self._restore_rows(table, rows, replace=mode == "replace")
                imported += ins
                skipped += skip
        media_ins, media_skip = self._restore_media(loaded)
        # 恢复后的向量需要重算
        self.db.execute("UPDATE memory_chunks SET index_state='pending', embedding=NULL WHERE index_state='pending' OR embedding IS NULL")
        if self.memory is not None:
            try:
                self.memory.notify()
            except Exception:  # noqa: BLE001
                pass
        if self.events:
            await self.events.emit("data.imported", mode=mode, imported=imported, media=media_ins)
        return {
            "committed": True,
            "mode": mode,
            "imported": imported + media_ins,
            "skipped": skipped + media_skip,
            "media_imported": media_ins,
            "backup_path": str(backup_path) if backup_path else None,
            "warnings": loaded["warnings"],
        }

    async def reset_all(self) -> dict[str, Any]:
        backup = self._backup_before_replace()
        with self.db.transaction():
            for table in ALL_TABLES:
                self.db.execute(f"DELETE FROM {table}")
            self.db.execute("DELETE FROM sqlite_sequence WHERE name IN ('messages','events')")
            ts = now_iso()
            self.db.execute("INSERT OR REPLACE INTO context_state(id, updated_at) VALUES(1, ?)", (ts,))
            self.db.execute("INSERT OR REPLACE INTO user_profile(id, updated_at) VALUES(1, ?)", (ts,))
            self.db.execute("INSERT OR REPLACE INTO preferences(id, updated_at) VALUES(1, ?)", (ts,))
            self.db.execute("INSERT OR REPLACE INTO dynamic_read_state(id) VALUES(1)")
            self.db.execute("INSERT OR REPLACE INTO proactive_state(id, updated_at) VALUES(1, ?)", (ts,))
        if self.events:
            await self.events.emit("data.reset", backup_path=str(backup))
        return {"reset": True, "backup_path": str(backup)}

    async def restore_backup(self, backup_path: Path) -> dict[str, Any]:
        preview = self.preview_import(backup_path, scope=None)
        return await self.commit_import(preview["preview_id"], mode="replace", confirm_replace=True)


def tempfile_path(directory: Path) -> tuple[int, str]:
    import tempfile

    return tempfile.mkstemp(prefix=".export-", suffix=".tmp", dir=str(directory))
