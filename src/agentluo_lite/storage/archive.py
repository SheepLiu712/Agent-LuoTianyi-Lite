"""原项目 v2 完整归档一次性导入 + Lite 整档备份/恢复。

所有校验都在只读解包阶段完成；确认导入/恢复时重新校验，再写入一份全新的档案目录。
导入与恢复都不调用模型、不读取也不写入任何密钥。
"""

from __future__ import annotations

import hashlib
import json
import math
import os
import re
import shutil
import sqlite3
import stat
import sys
import tempfile
import zipfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from ..paths import ProfilePaths, write_json_atomic
from ..timeutil import BEIJING, get_zone, now_iso, parse_iso
from .chat_db import ChatDB, SCHEMA_VERSION as CHAT_SCHEMA_VERSION
from .memory_db import MemoryDB, MEMORY_SCHEMA_VERSION

MAX_ARCHIVE_BYTES = 1024 * 1024 * 1024
MAX_EXPANDED_BYTES = 2 * 1024 * 1024 * 1024
MAX_ENTRY_BYTES = 64 * 1024 * 1024
MAX_ENTRIES = 4096
MAX_RECORDS = 100_000
UPSTREAM_FORMAT = "agentluo-data"
UPSTREAM_VERSION = 2
LITE_BACKUP_FORMAT = "agentluo-lite-backup"
LITE_BACKUP_VERSION = 1
_SHA_RE = re.compile(r"^[0-9a-f]{64}$")
_MEDIA_PATH_RE = re.compile(r"^media/([A-Za-z0-9_-]{1,128})/content\.bin$")
_MEDIA_SIZE_RE = re.compile(r"^[A-Za-z0-9._/-]{1,240}$")

_DYNAMIC_POST_FIELDS = {
    "id", "author_type", "author_id", "owner_user_id", "visibility", "content", "image_refs",
    "source_type", "source_id", "allow_comment", "memory_policy", "memory_status", "reply_status",
    "status", "created_at", "updated_at",
}
_DYNAMIC_COMMENT_FIELDS = {
    "id", "dynamic_id", "author_type", "author_id", "owner_user_id", "parent_comment_id", "content",
    "memory_policy", "memory_status", "reply_status", "status", "created_at", "updated_at",
}
_OBJECT_FIELDS = {
    "id", "kind", "source_namespace", "source_record_id", "owner_character_id", "subject_user_id",
    "visibility", "occurred_at", "created_at",
}
_ACCEPTANCE_FIELDS = {
    "id", "owner_character_id", "source_namespace", "source_record_id", "input_kind", "object_id",
    "input_hash", "created_at",
}
_CONTENT_FIELDS = {
    "id", "object_id", "acceptance_id", "content_kind", "position", "owner_character_id",
    "subject_user_id", "visibility", "content", "material_map", "reply_to_content_id",
    "occurred_at", "created_at",
}
_CALL_FIELDS = {
    "call_id", "user_id", "character_id", "state", "outcome", "end_reason", "requested_at",
    "connected_at", "disconnected_at", "ended_at", "active_duration_ms", "summary_status",
    "maintenance_status", "conversation_id", "maintenance_turn_seq", "settlement_input_digest",
    "created_at", "updated_at",
}
_ROUND_FIELDS = {
    "round_id", "character_id", "user_id", "kind", "status", "memory_write_state", "occurred_at",
    "materials_json",
}
_PERSONAL = {"user_private", "user_character_private"}
_TOP_FIELDS = {
    "format", "version", "scope", "source_user_id", "exported_at", "conversations", "memories",
    "contexts", "profile", "media", "warnings",
}
_OPTIONAL_TOP_FIELDS = {"source_format"}
_BUSINESS_LISTS = (
    "chat_rounds", "chat_maintenance", "call_sessions", "call_maintenance",
    "dynamic_posts", "dynamic_comments", "memory_maintenance", "memory_objects",
    "memory_acceptances",
)


class ArchiveError(ValueError):
    pass


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _unique_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ArchiveError("JSON 包含重复键")
        result[key] = value
    return result


def _reject_constant(value: str) -> Any:
    raise ArchiveError(f"JSON 包含非法数值：{value}")


def _finite_float(value: str) -> float:
    result = float(value)
    if not math.isfinite(result):
        raise ArchiveError("JSON 包含非有限数值")
    return result


def _read_json(data: bytes) -> Any:
    try:
        text = data.decode("utf-8-sig")
        return json.loads(text, object_pairs_hook=_unique_object, parse_constant=_reject_constant, parse_float=_finite_float)
    except ArchiveError:
        raise
    except Exception as exc:  # noqa: BLE001
        raise ArchiveError("归档 JSON 无效") from exc


def _safe_name(name: str) -> str:
    if not name or name.startswith("/") or "\\" in name or ".." in name.split("/") or name.startswith("./"):
        raise ArchiveError("归档包含非法路径")
    if any(part in {"", ".", ".."} for part in name.split("/")):
        raise ArchiveError("归档包含非法路径")
    if len(name) > 512 or ":" in name or "\x00" in name:
        raise ArchiveError("归档包含非法路径")
    return name


def _read_members(path: Path) -> tuple[dict[str, bytes], str]:
    """读取 ZIP 或目录包，返回 ({相对路径: 内容}, kind)。只读，不写任何文件。"""
    path = Path(path)
    if not path.exists():
        raise ArchiveError("归档文件或目录不存在")
    members: dict[str, bytes] = {}
    if path.is_dir():
        total = 0
        count = 0
        root_resolved = path.resolve()
        stack: list[tuple[Path, str]] = [(path, "")]
        while stack:
            directory, prefix = stack.pop()
            try:
                entries = sorted(os.scandir(directory), key=lambda entry: entry.name)
            except OSError as exc:
                raise ArchiveError("归档目录无法读取") from exc
            for entry in entries:
                rel = _safe_name(f"{prefix}/{entry.name}" if prefix else entry.name)
                try:
                    info = entry.stat(follow_symlinks=False)
                except OSError as exc:
                    raise ArchiveError("归档条目无法读取") from exc
                # Windows junction/挂载点/符号链接都带 reparse point 属性；不跟随也不读取
                reparse = bool(getattr(info, "st_file_attributes", 0) & 0x400)  # FILE_ATTRIBUTE_REPARSE_POINT
                if entry.is_symlink() or reparse or stat.S_ISLNK(info.st_mode):
                    raise ArchiveError("归档目录不能包含符号链接、junction 或重解析点")
                full = Path(entry.path)
                try:
                    resolved = full.resolve(strict=True)
                    if resolved != root_resolved and root_resolved not in resolved.parents:
                        raise ArchiveError("归档条目越界")
                except OSError as exc:
                    raise ArchiveError("归档条目无法解析") from exc
                if stat.S_ISDIR(info.st_mode):
                    stack.append((full, rel))
                    continue
                if not stat.S_ISREG(info.st_mode):
                    raise ArchiveError("归档目录包含不支持的文件类型")
                size = int(info.st_size)
                if size > MAX_ENTRY_BYTES:
                    raise ArchiveError("归档内单个文件过大")
                total += size
                count += 1
                if count > MAX_ENTRIES or total > MAX_EXPANDED_BYTES:
                    raise ArchiveError("归档条目过多或展开后过大")
                try:
                    with open(full, "rb") as handle:
                        data = handle.read(MAX_ENTRY_BYTES + 1)
                except OSError as exc:
                    raise ArchiveError("归档文件无法读取") from exc
                if len(data) != size or len(data) > MAX_ENTRY_BYTES:
                    raise ArchiveError("归档文件在读取期间发生变化")
                members[rel] = data
        return members, "dir"
    if path.stat().st_size > MAX_ARCHIVE_BYTES:
        raise ArchiveError("归档文件过大")
    try:
        with zipfile.ZipFile(path, "r") as archive:
            infos = archive.infolist()
            if len(infos) > MAX_ENTRIES:
                raise ArchiveError("归档条目过多")
            total = 0
            for info in infos:
                if info.is_dir():
                    _safe_name(info.filename.rstrip("/"))
                    continue
                name = _safe_name(info.filename)
                if name in members:
                    raise ArchiveError("归档包含重复条目")
                if info.compress_type not in {zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED}:
                    raise ArchiveError("归档使用了不支持的压缩方式")
                if info.file_size > MAX_ENTRY_BYTES:
                    raise ArchiveError("归档内单个文件过大")
                total += info.file_size
                if total > MAX_EXPANDED_BYTES:
                    raise ArchiveError("归档展开后过大")
                data = archive.read(info)
                if len(data) > MAX_ENTRY_BYTES:
                    raise ArchiveError("归档内单个文件过大")
                members[name] = data
    except ArchiveError:
        raise
    except (zipfile.BadZipFile, OSError, RuntimeError) as exc:
        raise ArchiveError("不是有效的 ZIP 归档") from exc
    return members, "zip"


# ============================================================================
# 原项目 v2 归档
# ============================================================================


def _obj(value: Any, label: str) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise ArchiveError(f"{label} 记录非法")
    return value


def _fields(row: dict[str, Any], required: set[str] | tuple[str, ...], label: str) -> None:
    missing = set(required) - set(row)
    if missing:
        raise ArchiveError(f"{label} 缺少字段：{sorted(missing)[0]}")


def _text(value: Any, label: str, *, allow_empty: bool = False) -> str:
    if not isinstance(value, str) or (not allow_empty and not value.strip()):
        raise ArchiveError(f"{label} 非法")
    return value


def _time(value: Any, label: str) -> None:
    if not isinstance(value, str) or parse_iso(value) is None:
        raise ArchiveError(f"{label} 时间非法")


def _bool_int(value: Any, label: str) -> None:
    if value not in (0, 1, True, False):
        raise ArchiveError(f"{label} 非法")


def _list(payload: dict[str, Any], key: str) -> list[dict[str, Any]]:
    rows = payload.get(key)
    if not isinstance(rows, list) or len(rows) > MAX_RECORDS:
        raise ArchiveError(f"{key} 列表非法")
    for row in rows:
        if not isinstance(row, dict):
            raise ArchiveError(f"{key} 记录非法")
    return rows


def _unique(rows: list[dict[str, Any]], key: str, label: str) -> None:
    seen: set[Any] = set()
    for row in rows:
        value = row.get(key)
        if not isinstance(value, str) or not value or value in seen:
            raise ArchiveError(f"{label} 标识非法或重复")
        seen.add(value)


def _parse_materials(value: Any, label: str) -> list[Any]:
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except ValueError as exc:
            raise ArchiveError(f"{label} 不是有效 JSON") from exc
    if not isinstance(value, list):
        raise ArchiveError(f"{label} 必须是列表")
    return value


def _validate_materials(row: dict[str, Any], contents: dict[str, dict[str, Any]], posts: dict[str, Any], comments: dict[str, Any]) -> None:
    materials = _parse_materials(row.get("material_map"), "记忆材料引用")
    text = row["content"]
    previous = -1
    for item in materials:
        if not isinstance(item, dict):
            raise ArchiveError("记忆材料条目非法")
        for key in ("source_namespace", "source_record_id"):
            _text(item.get(key), "记忆材料来源")
        start, end, position = item.get("start"), item.get("end"), item.get("position")
        if (
            not all(type(v) is int for v in (start, end, position))
            or position <= previous or not (0 <= start < end <= len(text))
        ):
            raise ArchiveError("记忆材料范围非法")
        previous = position


def inspect_upstream_v2(path: Path) -> dict[str, Any]:
    """只读解析并校验原项目完整 v2 个人归档（仅 scope=all）。"""
    members, _kind = _read_members(path)
    if "manifest.json" not in members or "data.json" not in members:
        raise ArchiveError("归档缺少 manifest.json 或 data.json")
    manifest = _read_json(members["manifest.json"])
    if not isinstance(manifest, dict) or manifest.get("format") != UPSTREAM_FORMAT:
        raise ArchiveError("不是原项目 v2 归档（format 不匹配）")
    if type(manifest.get("version")) is not int or manifest.get("version") != UPSTREAM_VERSION:
        raise ArchiveError("只支持原项目第 2 版归档")
    if manifest.get("scope") != "all":
        raise ArchiveError("只接受范围 all 的原项目完整归档")
    checksums = manifest.get("files")
    if not isinstance(checksums, dict) or "data.json" not in checksums:
        raise ArchiveError("manifest 缺少文件校验清单")
    expected_names = set(members) - {"manifest.json"}
    if set(checksums) != expected_names:
        raise ArchiveError("manifest 与归档文件不一致")
    for name, checksum in checksums.items():
        _safe_name(name)
        if not isinstance(checksum, str) or not _SHA_RE.match(checksum):
            raise ArchiveError("manifest 校验值格式非法")
        if _sha256(members[name]) != checksum:
            raise ArchiveError(f"文件校验失败：{name}")
    warnings = manifest.get("warnings")
    if not isinstance(warnings, list) or not all(isinstance(item, str) for item in warnings):
        raise ArchiveError("manifest warnings 非法")
    data = _read_json(members["data.json"])
    if not isinstance(data, dict):
        raise ArchiveError("data.json 格式非法")
    if data.get("format") != UPSTREAM_FORMAT or type(data.get("version")) is not int or data.get("version") != UPSTREAM_VERSION:
        raise ArchiveError("data.json 格式或版本不符")
    if data.get("scope") != "all":
        raise ArchiveError("data.json 范围不是 all")
    if data.get("warnings") != warnings:
        raise ArchiveError("manifest 与 data.json 的 warnings 不一致")
    _fields(data, _TOP_FIELDS | set(_BUSINESS_LISTS), "data.json")
    if not (set(data) - (_TOP_FIELDS | set(_BUSINESS_LISTS) | _OPTIONAL_TOP_FIELDS)) == set():
        raise ArchiveError("归档包含未知的顶层字段")
    owner = _text(data.get("source_user_id"), "source_user_id")
    _time(data.get("exported_at"), "exported_at")
    profile_raw = data.get("profile")
    if not isinstance(profile_raw, dict):
        raise ArchiveError("profile 非法")
    _fields(profile_raw, ("description", "preferences"), "profile")
    description = profile_raw.get("description")
    if description is not None and not isinstance(description, str):
        raise ArchiveError("profile.description 非法")
    preferences = profile_raw.get("preferences")
    if isinstance(preferences, str):
        try:
            preferences = json.loads(preferences)
        except ValueError as exc:
            raise ArchiveError("profile.preferences 非法") from exc
    if not isinstance(preferences, dict):
        raise ArchiveError("profile.preferences 非法")

    rows = {key: _list(data, key) for key in ("conversations", "contexts", "media", "memories", "memory_objects", "memory_acceptances", *_BUSINESS_LISTS)}

    # ---------- 媒体 ----------
    media_ids: set[str] = set()
    media_paths: set[str] = set()
    for row in rows["media"]:
        _fields(row, ("id", "kind", "mime_type", "duration_ms", "path", "sha256"), "media")
        mid = _text(row.get("id"), "media.id")
        if mid in media_ids:
            raise ArchiveError("media 标识重复")
        media_ids.add(mid)
        if row.get("kind") not in {"image", "audio"}:
            raise ArchiveError("media kind 非法")
        _text(row.get("mime_type"), "media.mime_type")
        duration = row.get("duration_ms")
        if duration is not None and not (type(duration) is int and duration >= 0):
            raise ArchiveError("media.duration_ms 非法")
        if row.get("path") is None:
            if row.get("sha256") is not None or not warnings:
                raise ArchiveError("缺失媒体未在 warnings 中说明")
            continue
        media_path = _text(row.get("path"), "media.path")
        match = _MEDIA_PATH_RE.fullmatch(media_path)
        if match is None or match.group(1) != mid:
            raise ArchiveError("media 路径非法")
        if media_path in media_paths:
            raise ArchiveError("media 路径重复")
        media_paths.add(media_path)
        sha = row.get("sha256")
        if not isinstance(sha, str) or not _SHA_RE.fullmatch(sha):
            raise ArchiveError("media 校验值非法")
        if media_path not in members:
            raise ArchiveError("归档缺少声明的媒体文件")
        if _sha256(members[media_path]) != sha:
            raise ArchiveError("媒体文件校验失败")
    if set(members) != {"manifest.json", "data.json", *media_paths}:
        raise ArchiveError("归档包含未引用或缺失的文件")

    # ---------- 旧消息、上下文、画像 ----------
    seen_conv: set[str] = set()
    for row in rows["conversations"]:
        _fields(row, ("uuid", "user_id", "character_id", "timestamp", "source", "type", "content", "meta_data"), "conversation")
        uid = _text(row.get("uuid"), "conversation.uuid")
        if uid in seen_conv:
            raise ArchiveError("会话记录标识重复")
        seen_conv.add(uid)
        _text(row.get("user_id"), "conversation.user_id")
        _text(row.get("character_id"), "conversation.character_id")
        if row.get("user_id") != owner:
            raise ArchiveError("会话记录归属非法")
        if row.get("source") not in {"user", "agent"}:
            raise ArchiveError("会话记录身份非法")
        _text(row.get("type"), "conversation.type")
        _text(row.get("content", ""), "conversation.content", allow_empty=True)
        _time(row.get("timestamp"), "conversation.timestamp")
        meta = row.get("meta_data")
        if meta is not None:
            if isinstance(meta, str):
                try:
                    meta = json.loads(meta)
                except ValueError as exc:
                    raise ArchiveError("会话 meta_data 非法") from exc
            if not isinstance(meta, dict):
                raise ArchiveError("会话 meta_data 非法")
            media_id = meta.get("media_id")
            if media_id is not None and media_id not in media_ids:
                raise ArchiveError("会话引用了不存在的媒体")
        elif row.get("meta_data") is not None:
            raise ArchiveError("会话 meta_data 非法")
    seen_char: set[str] = set()
    for row in rows["contexts"]:
        _fields(row, ("character_id", "context_summary", "context_memory_count", "maintenance_entry_id", "updated_at"), "context")
        cid = _text(row.get("character_id"), "context.character_id")
        if cid in seen_char:
            raise ArchiveError("context.character_id 重复")
        seen_char.add(cid)
        _text(row.get("context_summary", ""), "context.context_summary", allow_empty=True)
        if type(row.get("context_memory_count")) is not int or row["context_memory_count"] < 0:
            raise ArchiveError("context.context_memory_count 非法")
        if row.get("maintenance_entry_id") is not None:
            _text(row.get("maintenance_entry_id"), "context.maintenance_entry_id")
        _time(row.get("updated_at"), "context.updated_at")

    # ---------- 业务表（轮次、通话、动态） ----------
    round_ids: set[str] = set()
    for row in rows["chat_rounds"]:
        _fields(row, _ROUND_FIELDS, "chat_rounds")
        rid = _text(row.get("round_id"), "chat_rounds.round_id")
        if rid in round_ids:
            raise ArchiveError("chat_rounds 标识重复")
        round_ids.add(rid)
        _text(row.get("character_id"), "chat_rounds.character_id")
        if row.get("user_id") != owner:
            raise ArchiveError("chat_rounds 归属非法")
        for key in ("kind", "status", "memory_write_state"):
            _text(row.get(key), f"chat_rounds.{key}")
        _time(row.get("occurred_at"), "chat_rounds.occurred_at")
        materials = _parse_materials(row.get("materials_json"), "chat_rounds.materials_json")
        for item in materials:
            if not isinstance(item, dict) or not isinstance(item.get("message_id"), str) or not item["message_id"]:
                raise ArchiveError("chat_rounds.materials_json 非法")
    call_ids: set[str] = set()
    for row in rows["call_sessions"]:
        _fields(row, _CALL_FIELDS, "call_sessions")
        cid = _text(row.get("call_id"), "call_sessions.call_id")
        if cid in call_ids:
            raise ArchiveError("call_sessions 标识重复")
        call_ids.add(cid)
        if row.get("user_id") != owner:
            raise ArchiveError("call_sessions 归属非法")
        _text(row.get("character_id"), "call_sessions.character_id")
        if row.get("state") not in {"ended", "failed", "declined"}:
            raise ArchiveError("call_sessions.state 非法")
        for key in ("outcome", "end_reason"):
            if row.get(key) is not None:
                _text(row.get(key), f"call_sessions.{key}")
        for key in ("requested_at", "connected_at", "disconnected_at", "ended_at", "created_at", "updated_at"):
            if row.get(key) is not None:
                _time(row.get(key), f"call_sessions.{key}")
        if row.get("ended_at") is None and row.get("disconnected_at") is None:
            raise ArchiveError("call_sessions 缺少结束时间")
        duration = row.get("active_duration_ms")
        if duration is not None and not (type(duration) is int and duration >= 0):
            raise ArchiveError("call_sessions.active_duration_ms 非法")
    for key, owner_field, identity in (
        ("chat_maintenance", "user_id", "maintenance_id"),
        ("call_maintenance", "user_id", "maintenance_id"),
        ("memory_maintenance", "subject_user_id", "identity"),
    ):
        seen: set[str] = set()
        for row in rows[key]:
            if row.get(owner_field) != owner:
                raise ArchiveError(f"{key} 归属非法")
            ident = _text(row.get(identity), f"{key}.{identity}")
            if ident in seen:
                raise ArchiveError(f"{key} 标识重复")
            seen.add(ident)
        if key == "call_maintenance":
            for row in rows[key]:
                if row.get("call_id") not in call_ids:
                    raise ArchiveError("call_maintenance 引用了不存在的通话")
    post_ids: set[str] = set()
    posts: dict[str, dict[str, Any]] = {}
    for row in rows["dynamic_posts"]:
        if "image_refs" not in row:
            row["image_refs"] = None
        _fields(row, _DYNAMIC_POST_FIELDS, "dynamic_posts")
        pid = _text(row.get("id"), "dynamic_posts.id")
        if pid in post_ids:
            raise ArchiveError("dynamic_posts 标识重复")
        post_ids.add(pid)
        posts[pid] = row
        if row.get("owner_user_id") != owner:
            raise ArchiveError("dynamic_posts 归属非法")
        if row.get("visibility") != "private":
            raise ArchiveError("归档动态必须为私密动态")
        if row.get("author_type") not in {"user", "agent", "system"}:
            raise ArchiveError("dynamic_posts.author_type 非法")
        for key in ("author_id", "content", "source_type", "memory_policy", "memory_status", "reply_status", "status"):
            _text(row.get(key, ""), f"dynamic_posts.{key}", allow_empty=(key in {"author_id", "content"}))
        if row.get("source_id") is not None:
            _text(row.get("source_id"), "dynamic_posts.source_id")
        _time(row.get("created_at"), "dynamic_posts.created_at")
        _time(row.get("updated_at"), "dynamic_posts.updated_at")
        refs = row.get("image_refs")
        if refs is not None:
            ref_ids = _parse_materials(refs, "dynamic_posts.image_refs")
            if not all(isinstance(mid, str) and mid in media_ids for mid in ref_ids):
                raise ArchiveError("dynamic_posts 引用了不存在的图片")
    comment_ids: dict[str, dict[str, Any]] = {}
    for row in rows["dynamic_comments"]:
        _fields(row, _DYNAMIC_COMMENT_FIELDS, "dynamic_comments")
        cid = _text(row.get("id"), "dynamic_comments.id")
        if cid in comment_ids:
            raise ArchiveError("dynamic_comments 标识重复")
        comment_ids[cid] = row
        if row.get("owner_user_id") != owner:
            raise ArchiveError("dynamic_comments 归属非法")
        if row.get("dynamic_id") not in post_ids:
            raise ArchiveError("dynamic_comments 引用了不存在的动态")
        if row.get("author_type") not in {"user", "agent", "system"}:
            raise ArchiveError("dynamic_comments.author_type 非法")
        for key in ("author_id", "content", "memory_policy", "memory_status", "reply_status", "status"):
            _text(row.get(key, ""), f"dynamic_comments.{key}", allow_empty=(key in {"author_id", "content"}))
        _time(row.get("created_at"), "dynamic_comments.created_at")
        _time(row.get("updated_at"), "dynamic_comments.updated_at")
        parent = row.get("parent_comment_id")
        if parent is not None and (parent not in comment_ids or comment_ids[parent].get("dynamic_id") != row.get("dynamic_id")):
            raise ArchiveError("评论父链引用了无效父评论")
    for row in rows["dynamic_comments"]:
        seen: set[str] = set()
        cursor: dict[str, Any] | None = row
        while cursor is not None:
            cid = str(cursor["id"])
            if cid in seen:
                raise ArchiveError("评论父链存在环")
            seen.add(cid)
            parent = cursor.get("parent_comment_id")
            cursor = comment_ids.get(parent) if parent else None
            if parent is not None and cursor is None:
                raise ArchiveError("评论父链引用了无效父评论")

    # ---------- 记忆图 ----------
    objects: dict[str, dict[str, Any]] = {}
    acceptances: dict[str, dict[str, Any]] = {}
    contents: dict[str, dict[str, Any]] = {}
    for label, key, store, required in (
        ("记忆对象", "memory_objects", objects, _OBJECT_FIELDS),
        ("记忆接纳记录", "memory_acceptances", acceptances, _ACCEPTANCE_FIELDS),
        ("记忆内容", "memories", contents, _CONTENT_FIELDS),
    ):
        for row in rows[key]:
            _fields(row, required, label)
            ident = _text(row.get("id"), f"{label}.id")
            if ident in store:
                raise ArchiveError(f"{label}标识重复")
            store[ident] = row
            _time(row.get("created_at"), f"{label}.created_at")
    for obj in objects.values():
        _text(obj.get("kind"), "memory_objects.kind")
        ns = _text(obj.get("source_namespace"), "memory_objects.source_namespace")
        _text(obj.get("source_record_id"), "memory_objects.source_record_id")
        _text(obj.get("owner_character_id"), "memory_objects.owner_character_id")
        _text(obj.get("subject_user_id"), "memory_objects.subject_user_id")
        if obj.get("subject_user_id") != owner:
            raise ArchiveError("记忆对象归属非法")
        if obj.get("visibility") not in _PERSONAL:
            raise ArchiveError("归档不能写入公开或角色私有记忆")
        if obj.get("kind") == "song" or ns in {"song", "song_knowledge"}:
            raise ArchiveError("归档不能写入公共歌曲资料")
        if obj.get("occurred_at") is not None:
            _time(obj.get("occurred_at"), "memory_objects.occurred_at")
    refs: set[tuple[Any, Any, Any]] = set()
    for obj in objects.values():
        ref = (obj.get("owner_character_id"), obj.get("source_namespace"), obj.get("source_record_id"))
        if ref in refs:
            raise ArchiveError("记忆对象来源重复")
        refs.add(ref)
    for acc in acceptances.values():
        _text(acc.get("owner_character_id"), "memory_acceptances.owner_character_id")
        ns = _text(acc.get("source_namespace"), "memory_acceptances.source_namespace")
        _text(acc.get("source_record_id"), "memory_acceptances.source_record_id")
        _text(acc.get("input_hash"), "memory_acceptances.input_hash")
        _text(acc.get("input_kind"), "memory_acceptances.input_kind")
        obj = objects.get(acc.get("object_id"))
        if obj is None or acc.get("owner_character_id") != obj.get("owner_character_id"):
            raise ArchiveError("记忆接纳记录引用或归属非法")
        if ns in {"song", "song_knowledge"} or acc.get("input_kind") == "song":
            raise ArchiveError("归档不能写入公共歌曲资料")
    refs = set()
    for acc in acceptances.values():
        ref = (acc.get("owner_character_id"), acc.get("source_namespace"), acc.get("source_record_id"))
        if ref in refs:
            raise ArchiveError("记忆接纳记录来源重复")
        refs.add(ref)
    positions: set[tuple[Any, Any]] = set()
    for row in contents.values():
        for key in ("object_id", "acceptance_id", "content_kind", "owner_character_id", "subject_user_id", "visibility"):
            _text(row.get(key), f"memories.{key}")
        _text(row.get("content"), "memories.content")
        obj, acc = objects.get(row.get("object_id")), acceptances.get(row.get("acceptance_id"))
        if obj is None or acc is None or acc.get("object_id") != obj.get("id"):
            raise ArchiveError("记忆内容引用了不存在的对象或接纳记录")
        for key in ("owner_character_id", "subject_user_id"):
            if row.get(key) != obj.get(key):
                raise ArchiveError("记忆内容归属与对象不一致")
        if row.get("visibility") not in _PERSONAL:
            raise ArchiveError("记忆内容可见性非法")
        comment_override = obj.get("kind") == "dynamic_thread" and row.get("content_kind") == "comment"
        if row.get("visibility") != obj.get("visibility") and not comment_override:
            raise ArchiveError("记忆内容可见性与对象不一致")
        if not (type(row.get("position")) is int and row["position"] >= 0):
            raise ArchiveError("记忆内容位置非法")
        pos = (row.get("acceptance_id"), row.get("position"))
        if pos in positions:
            raise ArchiveError("记忆内容位置重复")
        positions.add(pos)
        parent = row.get("reply_to_content_id")
        if (row.get("content_kind") == "comment") != (parent is not None):
            raise ArchiveError("记忆回复引用与类型不一致")
        if parent is not None and (parent == row.get("id") or parent not in contents or contents[parent].get("object_id") != obj.get("id")):
            raise ArchiveError("记忆回复引用无效")
        if row.get("occurred_at") is not None:
            _time(row.get("occurred_at"), "memories.occurred_at")
        _validate_materials(row, contents, posts, comment_ids)
        if obj.get("kind") == "dynamic_thread":
            root = obj.get("source_record_id")
            if obj.get("source_namespace") != "dynamic_post" or root not in posts:
                raise ArchiveError("记忆动态对象缺少对应的私密动态")
            materials = row["material_map"] if isinstance(row.get("material_map"), list) else _parse_materials(row.get("material_map"), "记忆材料引用")
            if row.get("content_kind") not in {"post", "comment"} or len(materials) != 1:
                raise ArchiveError("动态记忆材料非法")
            material = materials[0]
            namespace = {"post": "dynamic_post", "comment": "dynamic_comment"}[row["content_kind"]]
            if material.get("source_namespace") != namespace or material.get("source_record_id") != acc.get("source_record_id"):
                raise ArchiveError("动态记忆材料来源不一致")
            if row["content_kind"] == "post":
                if acc.get("source_record_id") != root:
                    raise ArchiveError("动态记忆帖子来源不一致")
            else:
                record = comment_ids.get(str(acc.get("source_record_id")))
                if record is None or record.get("dynamic_id") != root:
                    raise ArchiveError("动态记忆评论来源不一致")
                if parent is not None:
                    parent_row = contents.get(parent)
                    parent_materials = parent_row["material_map"] if isinstance(parent_row.get("material_map"), list) else _parse_materials(parent_row.get("material_map"), "记忆材料引用")
                    expected = record.get("parent_comment_id") or root
                    if not parent_materials or parent_materials[0].get("source_record_id") != expected:
                        raise ArchiveError("动态记忆评论父链不一致")

    counts = {
        "conversations": len(rows["conversations"]),
        "media": len(rows["media"]),
        "dynamic_posts": len(rows["dynamic_posts"]),
        "dynamic_comments": len(rows["dynamic_comments"]),
        "memories": len(rows["memories"]),
        "memory_objects": len(rows["memory_objects"]),
        "call_sessions": len(rows["call_sessions"]),
        "chat_rounds": len(rows["chat_rounds"]),
        "contexts": len(rows["contexts"]),
    }
    return {
        "kind": "upstream",
        "manifest": manifest,
        "data": data,
        "members": members,
        "warnings": warnings,
        "counts": counts,
        "media_missing": sum(1 for row in rows["media"] if row.get("path") is None),
    }


def _normalize_ts(value: Any) -> str:
    """原项目时间戳可能是无时区的本地时间（北京时间）；统一存成 UTC。"""
    if not value:
        return now_iso()
    text = str(value).strip()
    try:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return now_iso()
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=get_zone(BEIJING))
    return parsed.astimezone(timezone.utc).isoformat(timespec="seconds")


def _guess_ext(mime: str, default: str = "bin") -> str:
    return {
        "image/png": "png", "image/jpeg": "jpg", "image/webp": "webp", "image/gif": "gif",
        "audio/wav": "wav", "audio/x-wav": "wav", "audio/mpeg": "mp3", "audio/mp4": "m4a", "audio/aac": "aac", "audio/ogg": "ogg",
    }.get(str(mime).lower(), default)


def _load_meta(value: Any) -> dict[str, Any]:
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except ValueError:
            return {}
    return value if isinstance(value, dict) else {}


def _pref(prefs: dict[str, Any], *names: str) -> str:
    for name in names:
        value = prefs.get(name)
        if isinstance(value, str) and value.strip():
            return value.strip()[:400]
    return ""


def import_upstream_into_profile(archive: dict[str, Any], profile: ProfilePaths, *, base_settings: dict[str, Any]) -> dict[str, Any]:
    """把已校验的原项目 v2 归档写入一个新的空档案目录；不调用任何模型。"""
    data = archive["data"]
    members: dict[str, bytes] = archive["members"]
    chat = ChatDB(profile.chat_db)
    memory_db = MemoryDB(profile.memory_db)
    try:
        profile_meta = data.get("profile") or {}
        raw_prefs = profile_meta.get("preferences") or {}
        if isinstance(raw_prefs, str):
            raw_prefs = json.loads(raw_prefs)
        prefs = raw_prefs if isinstance(raw_prefs, dict) else {}
        settings = json.loads(json.dumps(base_settings, ensure_ascii=False))
        # 原项目有效偏好：称呼/表达习惯映射为本地字段；关系缺失留空
        imported_prefs = {
            "relationship": _pref(prefs, "relationship"),
            "address": _pref(prefs, "address", "nickname"),
            "expression": _pref(prefs, "expression", "speaking_style"),
            "personality": _pref(prefs, "personality"),
            "background": _pref(prefs, "background"),
        }
        settings["preferences"] = imported_prefs
        settings["memory"] = {"recall_enabled": False}
        settings["tts"] = {**settings.get("tts", {}), "consent": False}

        # 旧通话记录：概要保存在 type=call 的旧会话 meta_data 中
        call_summaries: dict[str, dict[str, Any]] = {}
        for row in data.get("conversations") or []:
            if row.get("type") != "call":
                continue
            meta = _load_meta(row.get("meta_data"))
            cid = meta.get("call_id")
            if isinstance(cid, str) and cid:
                call_summaries[cid] = {
                    "summary": str(meta.get("summary") or row.get("content") or ""),
                    "outcome": meta.get("outcome"),
                    "end_reason": meta.get("end_reason"),
                    "active_duration_ms": meta.get("active_duration_ms"),
                }

        with chat.transaction():
            # ---------- 媒体原件（保持原字节；缺失媒体保留占位） ----------
            media_id_map: dict[str, str] = {}
            for row in data.get("media") or []:
                mid = str(row["id"])
                media_id_map[mid] = mid
                if row.get("path") is None:
                    chat.insert(
                        "media",
                        {
                            "id": mid, "kind": row["kind"], "mime_type": row["mime_type"], "rel_path": "",
                            "sha256": "", "size_bytes": 0, "width": None, "height": None, "duration_ms": row.get("duration_ms"),
                            "original_name": None, "status": "missing", "created_at": now_iso(),
                        },
                    )
                    continue
                blob = members[row["path"]]
                ext = _guess_ext(row["mime_type"], "bin")
                rel_path = f"media/{mid}/content.{ext}"
                folder = profile.directory / "media" / mid
                folder.mkdir(parents=True, exist_ok=True)
                (folder / f"content.{ext}").write_bytes(blob)
                chat.insert(
                    "media",
                    {
                        "id": mid, "kind": row["kind"], "mime_type": row["mime_type"], "rel_path": rel_path,
                        "sha256": row["sha256"], "size_bytes": len(blob), "width": None, "height": None,
                        "duration_ms": row.get("duration_ms"), "original_name": None, "status": "available",
                        "created_at": now_iso(),
                    },
                )
            # ---------- 旧消息（只读；通话会话转入 call_records） ----------
            for row in data.get("conversations") or []:
                conv_type = str(row.get("type") or "text")
                if conv_type == "call":
                    continue
                meta = _load_meta(row.get("meta_data"))
                mid = meta.get("media_id") if isinstance(meta.get("media_id"), str) else None
                if mid and mid not in media_id_map:
                    mid = None
                kind = {"text": "text", "image": "image", "audio": "voice", "voice": "voice", "sing": "sing", "music": "sing"}.get(conv_type, "text")
                content = str(row.get("content") or "")
                if kind == "image" and not content.strip():
                    content = "[图片]"
                if kind == "voice" and not content.strip():
                    content = "[语音消息]"
                chat.insert(
                    "messages",
                    {
                        "id": str(row["uuid"]), "role": "user" if row["source"] == "user" else "assistant", "kind": kind,
                        "content": content, "model_content": content, "media_id": mid, "round_id": None,
                        "segment_index": None, "tone": meta.get("tone"), "expression": meta.get("expression"),
                        "status": "displayed", "read_only": 1, "history_only": 0,
                        "meta_json": json.dumps({**meta, "imported": True}, ensure_ascii=False),
                        "created_at": _normalize_ts(row["timestamp"]),
                    },
                )
            # ---------- 上下文摘要与画像 ----------
            contexts = data.get("contexts") or []
            summary = ""
            for ctx in contexts:
                if isinstance(ctx, dict) and ctx.get("character_id") == "luotianyi":
                    summary = str(ctx.get("context_summary") or "")
                    break
            if not summary and contexts:
                first = contexts[0]
                if isinstance(first, dict):
                    summary = str(first.get("context_summary") or "")
            if summary:
                chat.execute(
                    "UPDATE context_state SET summary=?, summary_version=1, summary_covered_seq=0, updated_at=? WHERE id=1",
                    (summary[:8000], now_iso()),
                )
            description = str(profile_meta.get("description") or "")
            if description:
                chat.execute(
                    "UPDATE user_profile SET description=?, version=1, updated_at=? WHERE id=1",
                    (description[:200], now_iso()),
                )
            # ---------- 旧动态与评论：只读、已读、不重新触发回复或记忆写入 ----------
            kept_posts: set[str] = set()
            for row in data.get("dynamic_posts") or []:
                if row.get("status") == "deleted":
                    continue
                kept_posts.add(str(row["id"]))
                image_refs = row.get("image_refs")
                parsed_refs = _parse_materials(image_refs, "动态图片") if image_refs is not None else []
                chat.insert(
                    "dynamic_posts",
                    {
                        "id": str(row["id"]), "author_type": str(row.get("author_type") or "user"), "author_id": str(row.get("author_id") or ""),
                        "visibility": "private", "content": str(row.get("content") or ""), "source_type": str(row.get("source_type") or "user_post"),
                        "image_refs": json.dumps([str(x) for x in parsed_refs], ensure_ascii=False),
                        "source_id": row.get("source_id"), "allow_comment": 1 if row.get("allow_comment", True) else 0,
                        "memory_status": "not_applicable", "reply_status": "ignored", "status": "published", "read_only": 1,
                        "created_at": _normalize_ts(row.get("created_at")), "updated_at": _normalize_ts(row.get("updated_at") or row.get("created_at")),
                    },
                )
            for row in data.get("dynamic_comments") or []:
                if row.get("status") == "deleted" or str(row.get("dynamic_id")) not in kept_posts:
                    continue
                chat.insert(
                    "dynamic_comments",
                    {
                        "id": str(row["id"]), "dynamic_id": str(row["dynamic_id"]), "author_type": str(row.get("author_type") or "user"),
                        "author_id": str(row.get("author_id") or ""), "parent_comment_id": row.get("parent_comment_id"),
                        "content": str(row.get("content") or ""), "source_id": None, "memory_status": "not_applicable",
                        "reply_status": "ignored", "status": "published", "read_only": 1,
                        "created_at": _normalize_ts(row.get("created_at")), "updated_at": _normalize_ts(row.get("updated_at") or row.get("created_at")),
                    },
                )
            chat.execute("UPDATE dynamic_read_state SET last_read_at=? WHERE id=1", (now_iso(),))
            # ---------- 已结束通话（只读概要，不创建任何实时通话入口） ----------
            inserted_calls: set[str] = set()
            for row in data.get("call_sessions") or []:
                cid = str(row["call_id"])
                info = call_summaries.get(cid, {})
                summary = str(info.get("summary") or "")
                if not summary and call_summaries.get(cid) is None:
                    summary = str(row.get("outcome") or "")
                started = row.get("connected_at") or row.get("requested_at") or row.get("created_at")
                ended = row.get("ended_at") or row.get("disconnected_at") or row.get("updated_at")
                chat.insert(
                    "call_records",
                    {
                        "id": cid, "started_at": _normalize_ts(started), "ended_at": _normalize_ts(ended),
                        "duration_ms": int(row.get("active_duration_ms") or 0), "summary": summary[:400],
                        "read_only": 1, "created_at": now_iso(),
                    },
                )
                inserted_calls.add(cid)
            for cid, info in call_summaries.items():
                if cid in inserted_calls:
                    continue
                chat.insert(
                    "call_records",
                    {
                        "id": cid, "started_at": "", "ended_at": "",
                        "duration_ms": int(info.get("active_duration_ms") or 0), "summary": str(info.get("summary") or "")[:400],
                        "read_only": 1, "created_at": now_iso(),
                    },
                )
            chat.close_import()
            chat.set_meta("imported_from_upstream", "1")
            chat.set_meta("imported_at", now_iso())

        # ---------- 记忆正本（不调用模型；不写向量） ----------
        imported_memories = 0
        objects = {str(r["id"]): r for r in (data.get("memory_objects") or [])}
        contents = [r for r in (data.get("memories") or [])]
        by_object: dict[str, list[dict[str, Any]]] = {}
        for row in contents:
            by_object.setdefault(str(row.get("object_id")), []).append(row)
        post_author = {str(r["id"]): str(r.get("author_type") or "user") for r in (data.get("dynamic_posts") or [])}
        comment_author = {str(r["id"]): str(r.get("author_type") or "user") for r in (data.get("dynamic_comments") or [])}

        def speaker_of(row: dict[str, Any]) -> str | None:
            kind = str(row.get("content_kind") or "")
            if kind in {"user_turn", "user_message"} or kind.startswith("user"):
                return "user"
            if kind in {"character_turn", "agent_turn"} or kind.startswith("character") or kind.startswith("agent"):
                return "character"
            return None

        def store_memory(kind: str, source_type: str, source_id: str, content: str, speaker: str | None, occurred: Any, meta: dict[str, Any]) -> None:
            nonlocal imported_memories
            if not content.strip():
                return
            try:
                _, created = memory_db.write_item(
                    {
                        "kind": kind, "source_type": source_type, "source_id": source_id, "content": content,
                        "speaker": speaker, "title": None, "occurred_at": _normalize_ts(occurred),
                        "history_only": False, "read_only": True, "meta": meta,
                    },
                    split_content(content),
                    _tokenize,
                )
                if created:
                    imported_memories += 1
            except Exception:  # noqa: BLE001
                # 同一来源冲突/无效条目不影响其余可迁移记忆；冲突项不写入
                return

        for obj_id, obj in objects.items():
            rows = sorted(by_object.get(obj_id, []), key=lambda r: (int(r.get("position") or 0), str(r.get("created_at") or "")))
            if not rows:
                continue
            kind_obj = str(obj.get("kind") or "")
            if obj.get("visibility") not in _PERSONAL or kind_obj in {"song", "song_knowledge"}:
                continue
            if kind_obj == "dynamic_thread":
                root = str(obj.get("source_record_id") or "")
                for row in rows:
                    materials = row["material_map"] if isinstance(row.get("material_map"), list) else _parse_materials(row.get("material_map"), "记忆材料引用")
                    material = materials[0]
                    namespace = str(material["source_namespace"])
                    source_id = str(material["source_record_id"])
                    speaker = post_author.get(source_id) if namespace == "dynamic_post" else comment_author.get(source_id)
                    kind = "dynamic_post" if namespace == "dynamic_post" else "dynamic_comment"
                    meta = {"imported": True, "upstream_object_id": obj_id, "dynamic_id": root}
                    store_memory(kind, namespace, source_id, str(row.get("content") or ""), speaker, obj.get("occurred_at") or row.get("occurred_at") or row.get("created_at"), meta)
                continue
            source_type = str(obj.get("source_namespace") or "imported")
            source_id = str(obj.get("source_record_id") or obj_id)
            if source_type in {"song", "song_knowledge"}:
                continue
            parts: list[str] = []
            for row in rows:
                text = str(row.get("content") or "").strip()
                if not text:
                    continue
                speaker = speaker_of(row)
                if speaker == "user":
                    text = f"用户：{text}"
                elif speaker == "character":
                    text = f"天依：{text}"
                parts.append(text)
            content = "\n".join(parts)
            if not content:
                continue
            if kind_obj in {"chat_round", "chat", "conversation"}:
                kind = "chat"
            elif kind_obj in {"call", "call_session", "call_summary"} or source_type in {"call", "call_summary"}:
                kind = "call"
            else:
                kind = kind_obj or "imported"
            speaker = speaker_of(rows[0])
            meta = {"imported": True, "upstream_object_id": obj_id, "upstream_kind": kind_obj}
            if source_type == "chat_round":
                meta["round_id"] = source_id
            store_memory(kind, source_type, source_id, content, speaker, obj.get("occurred_at") or rows[0].get("occurred_at") or obj.get("created_at"), meta)

        write_json_atomic(profile.settings_file, settings)
        return {"profile_version": profile.version, "settings": settings, "memories_imported": imported_memories, "counts": archive["counts"]}
    finally:
        chat.close()
        memory_db.close()


def split_content(text: str) -> list[str]:
    from ..memory import split_content as _split

    return _split(text)


def _tokenize(text: str) -> list[str]:
    from ..memory import tokenize

    return tokenize(text)


# ============================================================================
# Lite 整档备份 / 恢复
# ============================================================================


def _sqlite_snapshot(source: Path, dest: Path) -> None:
    src = sqlite3.connect(f"file:{source.as_posix()}?mode=ro", uri=True)
    try:
        dst = sqlite3.connect(str(dest))
        try:
            src.backup(dst)
        finally:
            dst.close()
    finally:
        src.close()


def snapshot_lite_backup(profile: ProfilePaths) -> dict[str, Any]:
    """快照阶段（暂停写入时调用）：一致性 SQLite 快照 + 固定媒体原件到临时目录。"""
    tmp_dir = Path(tempfile.mkdtemp(prefix="agentluo-backup-"))
    try:
        _sqlite_snapshot(profile.chat_db, tmp_dir / "chat.sqlite")
        _sqlite_snapshot(profile.memory_db, tmp_dir / "memory.sqlite")
        settings = profile.settings_file.read_bytes() if profile.settings_file.is_file() else b"{}"
        (tmp_dir / "settings.json").write_bytes(settings)
        media_files: list[tuple[str, Path]] = []
        missing_media_ids: list[str] = []
        seen_media_paths: set[str] = set()
        for row in _media_rows(profile):
            media_id = str(row.get("id") or "")
            status = str(row.get("status") or "")
            rel = str(row.get("rel_path") or "")
            if status == "missing" or not rel:
                missing_media_ids.append(media_id)
                continue
            if status != "available" or not _LITE_MEDIA_RE.fullmatch(rel) or ".." in rel.split("/"):
                raise ArchiveError("媒体相对路径非法")
            if rel in seen_media_paths:
                raise ArchiveError("媒体表存在重复的相对路径")
            seen_media_paths.add(rel)
            path = profile.directory / rel
            if path.is_file():
                if path.is_symlink():
                    raise ArchiveError("媒体原件不能是符号链接")
                fixed = tmp_dir / rel
                fixed.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(path, fixed)
                media_files.append((rel, path))
            else:
                missing_media_ids.append(media_id)
        if missing_media_ids:
            # 快照内把缺失原件如实标为 missing，保证备份内部一致且可恢复
            snap = sqlite3.connect(str(tmp_dir / "chat.sqlite"))
            try:
                snap.executemany(
                    "UPDATE media SET status='missing', rel_path='', sha256='', size_bytes=0 WHERE id=?",
                    [(mid,) for mid in missing_media_ids if mid],
                )
                snap.commit()
            finally:
                snap.close()
        checksums: dict[str, str] = {}
        sizes: dict[str, int] = {}
        for name in ("chat.sqlite", "memory.sqlite", "settings.json"):
            data = (tmp_dir / name).read_bytes()
            checksums[name] = _sha256(data)
            sizes[name] = len(data)
        for rel, path in media_files:
            data = (tmp_dir / rel).read_bytes()
            checksums[rel] = _sha256(data)
            sizes[rel] = len(data)
        manifest = {
            "format": LITE_BACKUP_FORMAT, "version": LITE_BACKUP_VERSION, "created_at": now_iso(),
            "profile_version": profile.version, "chat_schema": CHAT_SCHEMA_VERSION, "memory_schema": MEMORY_SCHEMA_VERSION,
            "files": checksums,
            "sizes": sizes,
        }
        return {"tmp_dir": tmp_dir, "manifest": manifest, "media_files": media_files}
    except Exception:
        shutil.rmtree(tmp_dir, ignore_errors=True)
        raise


def package_lite_backup(snapshot: dict[str, Any], target: Path) -> Path:
    """封装备份阶段（已解除暂停后调用）：只读临时快照，不触碰活动档案。"""
    target = Path(target)
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp_dir: Path = snapshot["tmp_dir"]
    manifest = snapshot["manifest"]
    try:
        tmp_target = target.with_name(target.name + ".tmp")
        with zipfile.ZipFile(tmp_target, "w", compression=zipfile.ZIP_DEFLATED) as archive:
            archive.writestr("manifest.json", json.dumps(manifest, ensure_ascii=False, indent=2))
            for name in ("chat.sqlite", "memory.sqlite", "settings.json"):
                archive.write(tmp_dir / name, name)
            for rel, _path in snapshot["media_files"]:
                archive.write(tmp_dir / rel, rel)
        os.replace(tmp_target, target)
        return target
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)


def create_lite_backup(profile: ProfilePaths, target: Path) -> Path:
    """便捷封装：快照 + 封装（无并发写入的离线场景）。"""
    snapshot = snapshot_lite_backup(profile)
    return package_lite_backup(snapshot, target)


def _media_rows(profile: ProfilePaths) -> list[dict[str, Any]]:
    con = sqlite3.connect(f"file:{profile.chat_db.as_posix()}?mode=ro", uri=True)
    con.row_factory = sqlite3.Row
    try:
        return [dict(r) for r in con.execute("SELECT id, rel_path, status FROM media").fetchall()]
    finally:
        con.close()


_LITE_MEDIA_RE = re.compile(r"^media/(?:avatars/)?[A-Za-z0-9._-]{1,80}(?:/[A-Za-z0-9._-]{1,80})?$")
_REFERENCE_SAFE_RE = re.compile(r"^[^/\\:\x00]{1,100}$")
_PURPOSE_KEYS = {"chat", "function", "image", "tts", "embedding", "rerank"}
_MODEL_CFG_KEYS = {"base_url", "model", "api_style", "dimensions", "format", "sample_rate", "channels", "rate"}
_SECRET_KEY_NAMES = {"api_key", "apikey", "secret", "token", "password", "authorization", "access_token", "refresh_token"}


def _reject_secret_fields(value: Any, path: str = "settings") -> None:
    if isinstance(value, dict):
        for key, item in value.items():
            name = str(key).lower()
            if name in _SECRET_KEY_NAMES and item not in (None, ""):
                raise ArchiveError(f"Lite 备份 settings.json 包含禁止的密钥字段：{path}.{key}")
            _reject_secret_fields(item, f"{path}.{key}")
    elif isinstance(value, list):
        for index, item in enumerate(value):
            _reject_secret_fields(item, f"{path}[{index}]")


def _reference_audio_whitelist() -> set[str]:
    here = Path(__file__).resolve()
    candidates = [
        here.parents[3] / "resources" / "tts" / "reference_audio" if len(here.parents) > 3 else here.parent,
        here.parents[2] / "resources" / "tts" / "reference_audio" if len(here.parents) > 2 else here.parent,
        Path(getattr(sys, "_MEIPASS", "")) / "resources" / "tts" / "reference_audio",
    ]
    for directory in candidates:
        try:
            if directory.is_dir():
                return {path.stem for path in directory.glob("*.wav") if path.is_file()}
        except OSError:
            continue
    return set()


def _validate_reference_name(name: Any, label: str, allowed: set[str]) -> None:
    if not isinstance(name, str) or not _REFERENCE_SAFE_RE.fullmatch(name) or name not in allowed:
        raise ArchiveError(f"Lite 备份 {label} 不在随包参考音频白名单内")


def _validate_lite_settings(settings: Any) -> dict[str, Any]:
    if not isinstance(settings, dict):
        raise ArchiveError("Lite 备份 settings.json 非法")
    _reject_secret_fields(settings)
    allowed_top = {"schema_version", "models", "one_key", "verification", "tts", "ui", "preferences", "memory", "voice"}
    if set(settings) - allowed_top:
        raise ArchiveError("Lite 备份 settings.json 包含未知字段")
    if "schema_version" in settings and settings["schema_version"] != 1:
        raise ArchiveError("Lite 备份 settings.json 版本不受支持")
    models = settings.get("models", {})
    if not isinstance(models, dict) or set(models) - _PURPOSE_KEYS:
        raise ArchiveError("Lite 备份模型配置非法")
    for purpose, cfg in models.items():
        if not isinstance(cfg, dict) or set(cfg) - _MODEL_CFG_KEYS:
            raise ArchiveError(f"Lite 备份模型配置字段非法：{purpose}")
        if "base_url" in cfg and (not isinstance(cfg["base_url"], str) or len(cfg["base_url"]) > 500):
            raise ArchiveError(f"Lite 备份服务地址非法：{purpose}")
        if "model" in cfg and (not isinstance(cfg["model"], str) or len(cfg["model"]) > 200):
            raise ArchiveError(f"Lite 备份模型名非法：{purpose}")
        if "api_style" in cfg and cfg["api_style"] not in {"openai", "dashscope_rerank", "bailian_audio"}:
            raise ArchiveError(f"Lite 备份接口类型非法：{purpose}")
        if "dimensions" in cfg and not (type(cfg["dimensions"]) is int and 1 <= cfg["dimensions"] <= 16384):
            raise ArchiveError("Lite 备份向量维度非法")
        if "format" in cfg and cfg["format"] not in {"wav", "mp3", "pcm"}:
            raise ArchiveError("Lite 备份音频格式非法")
        if "sample_rate" in cfg and not (type(cfg["sample_rate"]) is int and 8000 <= cfg["sample_rate"] <= 192000):
            raise ArchiveError("Lite 备份采样率非法")
        if "channels" in cfg and not (type(cfg["channels"]) is int and 1 <= cfg["channels"] <= 2):
            raise ArchiveError("Lite 备份声道数非法")
        if "rate" in cfg and not (isinstance(cfg["rate"], (int, float)) and not isinstance(cfg["rate"], bool) and 0.25 <= float(cfg["rate"]) <= 4.0):
            raise ArchiveError("Lite 备份语速非法")
    one_key = settings.get("one_key", {})
    if not isinstance(one_key, dict) or set(one_key) - {"workspace_id"}:
        raise ArchiveError("Lite 备份一键配置字段非法")
    ws = one_key.get("workspace_id", "")
    if not isinstance(ws, str) or len(ws) > 64 or (ws and not re.fullmatch(r"[A-Za-z0-9_-]+", ws)):
        raise ArchiveError("Lite 备份业务空间编号非法")
    verification = settings.get("verification", {})
    if not isinstance(verification, dict) or set(verification) - _PURPOSE_KEYS:
        raise ArchiveError("Lite 备份验证状态非法")
    for purpose, item in verification.items():
        if not isinstance(item, dict) or set(item) - {"ok", "message", "at"}:
            raise ArchiveError("Lite 备份验证状态字段非法")
        if not isinstance(item.get("ok"), bool):
            raise ArchiveError("Lite 备份验证结果非法")
        if not isinstance(item.get("message", ""), str) or len(item.get("message", "")) > 400:
            raise ArchiveError("Lite 备份验证消息非法")
        if not isinstance(item.get("at", ""), str) or len(item.get("at", "")) > 64:
            raise ArchiveError("Lite 备份验证时间非法")
    tts = settings.get("tts", {})
    if not isinstance(tts, dict) or set(tts) - {"provider", "auto_read", "consent"}:
        raise ArchiveError("Lite 备份朗读设置非法")
    if tts.get("provider", "bailian_audio") != "bailian_audio":
        raise ArchiveError("Lite 备份 TTS 服务类型不受支持")
    for key in ("auto_read", "consent"):
        if key in tts and not isinstance(tts[key], bool):
            raise ArchiveError("Lite 备份朗读开关非法")
    ui = settings.get("ui", {})
    if not isinstance(ui, dict) or set(ui) - {"volume", "proactive_enabled", "tray_hint_shown", "live2d_scale", "avatar_media_id"}:
        raise ArchiveError("Lite 备份界面设置字段非法")
    if "volume" in ui:
        if isinstance(ui["volume"], bool) or not isinstance(ui["volume"], (int, float)) or not (0.0 <= float(ui["volume"]) <= 1.0):
            raise ArchiveError("Lite 备份音量非法")
    for key in ("proactive_enabled", "tray_hint_shown"):
        if key in ui and not isinstance(ui[key], bool):
            raise ArchiveError("Lite 备份界面开关非法")
    if "live2d_scale" in ui:
        if isinstance(ui["live2d_scale"], bool) or not isinstance(ui["live2d_scale"], (int, float)) or not (0.5 <= float(ui["live2d_scale"]) <= 3.0):
            raise ArchiveError("Lite 备份模型缩放非法")
    if "avatar_media_id" in ui and (not isinstance(ui["avatar_media_id"], str) or len(ui["avatar_media_id"]) > 64):
        raise ArchiveError("Lite 备份头像编号非法")
    preferences = settings.get("preferences", {})
    if not isinstance(preferences, dict) or set(preferences) - {"relationship", "address", "expression", "personality", "background"}:
        raise ArchiveError("Lite 备份偏好字段非法")
    for key, value in preferences.items():
        if not isinstance(value, str) or len(value) > 400:
            raise ArchiveError("Lite 备份偏好文本非法")
    memory = settings.get("memory", {})
    if not isinstance(memory, dict) or set(memory) - {"recall_enabled"} or ("recall_enabled" in memory and not isinstance(memory["recall_enabled"], bool)):
        raise ArchiveError("Lite 备份记忆设置非法")
    voice = settings.get("voice", {})
    if not isinstance(voice, dict) or set(voice) - {"default_reference", "tone_references"}:
        raise ArchiveError("Lite 备份声音参考设置非法")
    allowed_refs = _reference_audio_whitelist()
    if "default_reference" in voice:
        _validate_reference_name(voice["default_reference"], "默认参考音频", allowed_refs)
    tone = voice.get("tone_references", {})
    if not isinstance(tone, dict) or len(tone) > 32:
        raise ArchiveError("Lite 备份语气参考映射非法")
    for key, value in tone.items():
        if not isinstance(key, str) or len(key) > 64 or not key.strip():
            raise ArchiveError("Lite 备份语气参考键非法")
        _validate_reference_name(value, "语气参考音频", allowed_refs)
    return settings


_CHAT_REQUIRED_TABLES: dict[str, set[str]] = {
    "meta": {"key", "value"},
    "messages": {"seq", "id", "role", "kind", "content", "model_content", "media_id", "round_id", "segment_index", "tone", "expression", "status", "read_only", "history_only", "meta_json", "created_at"},
    "rounds": {"id", "status", "memory_state", "created_at", "finalized_at", "meta_json"},
    "context_state": {"id", "summary", "summary_covered_seq", "summary_version", "updated_at"},
    "user_profile": {"id", "description", "version", "profile_covered_seq", "updated_at"},
    "dynamic_posts": {"id", "author_type", "author_id", "visibility", "content", "image_refs", "source_type", "source_id", "allow_comment", "memory_status", "reply_status", "status", "read_only", "created_at", "updated_at"},
    "dynamic_comments": {"id", "dynamic_id", "author_type", "author_id", "parent_comment_id", "content", "source_id", "memory_status", "reply_status", "status", "read_only", "created_at", "updated_at"},
    "dynamic_read_state": {"id", "last_read_at"},
    "diary_state": {"target_date", "status", "night_attempted", "next_day_attempted", "post_id", "error", "updated_at"},
    "media": {"id", "kind", "mime_type", "rel_path", "sha256", "size_bytes", "width", "height", "duration_ms", "original_name", "status", "created_at"},
    "call_records": {"id", "started_at", "ended_at", "duration_ms", "summary", "read_only", "created_at"},
    "proactive_state": {"id", "updated_at"},
    "task_state": {"key", "value"},
    "kv": {"key", "value"},
}
_MEMORY_REQUIRED_TABLES: dict[str, set[str]] = {
    "meta": {"key", "value"},
    "memory_items": {"id", "kind", "source_type", "source_id", "object_id", "content", "content_hash", "speaker", "title", "occurred_at", "created_at", "history_only", "read_only", "meta_json"},
    "memory_chunks": {"id", "memory_id", "position", "chunk_text", "token_count", "created_at"},
}


def _validate_sqlite_member(blob: bytes, *, kind: str) -> list[dict[str, Any]]:
    if len(blob) < 512 or not blob.startswith(b"SQLite format 3\x00"):
        raise ArchiveError(f"Lite 备份的 {kind}.sqlite 不是已初始化的 SQLite 数据库")
    required = _CHAT_REQUIRED_TABLES if kind == "chat" else _MEMORY_REQUIRED_TABLES
    expected_schema = CHAT_SCHEMA_VERSION if kind == "chat" else MEMORY_SCHEMA_VERSION
    media_rows: list[dict[str, Any]] = []
    with tempfile.TemporaryDirectory(prefix="agentluo-lite-verify-") as td:
        path = Path(td) / f"{kind}.sqlite"
        path.write_bytes(blob)
        con = None
        try:
            con = sqlite3.connect(f"file:{path.as_posix()}?mode=ro&immutable=1", uri=True)
            con.row_factory = sqlite3.Row
            con.execute("PRAGMA trusted_schema=OFF")
            con.execute("PRAGMA query_only=ON")
            integrity = [tuple(r) for r in con.execute("PRAGMA integrity_check").fetchall()]
            if integrity != [("ok",)]:
                raise ArchiveError(f"Lite 备份的 {kind}.sqlite 完整性校验失败")
            for table, columns in required.items():
                actual = {str(r[1]) for r in con.execute(f'PRAGMA table_info("{table}")').fetchall()}
                if not actual or not columns <= actual:
                    raise ArchiveError(f"Lite 备份的 {kind}.sqlite 缺少必要表或列：{table}")
            row = con.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()
            if row is None:
                raise ArchiveError(f"Lite 备份的 {kind}.sqlite 缺少数据库版本")
            try:
                db_schema = int(str(row[0]))
            except ValueError as exc:
                raise ArchiveError(f"Lite 备份的 {kind}.sqlite 版本值非法") from exc
            if db_schema != expected_schema:
                raise ArchiveError(f"Lite 备份的 {kind}.sqlite 数据库版本与当前程序不一致")
            if con.execute("PRAGMA foreign_key_check").fetchall():
                raise ArchiveError(f"Lite 备份的 {kind}.sqlite 外键引用不完整")
            if kind == "chat":
                media_rows = [dict(r) for r in con.execute("SELECT id, rel_path, status FROM media").fetchall()]
        except ArchiveError:
            raise
        except Exception as exc:  # noqa: BLE001
            raise ArchiveError(f"Lite 备份的 {kind}.sqlite 无法通过只读校验") from exc
        finally:
            if con is not None:
                con.close()
    return media_rows


def _validate_lite_members(members: dict[str, bytes], manifest: dict[str, Any]) -> dict[str, Any]:
    checksums = manifest.get("files")
    sizes = manifest.get("sizes")
    if not isinstance(checksums, dict) or not isinstance(sizes, dict):
        raise ArchiveError("Lite 备份缺少文件校验清单")
    expected = set(members) - {"manifest.json"}
    if set(checksums) != expected or set(sizes) != expected:
        raise ArchiveError("Lite 备份文件与清单不一致")
    for name in expected:
        if name not in {"chat.sqlite", "memory.sqlite", "settings.json"} and not name.startswith("media/"):
            raise ArchiveError("Lite 备份包含不允许的文件类型")
        _safe_name(name)
        if name.startswith("media/") and (not _LITE_MEDIA_RE.fullmatch(name) or ".." in name.split("/")):
            raise ArchiveError("Lite 备份媒体路径非法")
        checksum = checksums[name]
        if not isinstance(checksum, str) or not _SHA_RE.fullmatch(checksum) or _sha256(members[name]) != checksum:
            raise ArchiveError(f"Lite 备份文件校验失败：{name}")
        if type(sizes[name]) is not int or sizes[name] != len(members[name]):
            raise ArchiveError(f"Lite 备份文件大小不符：{name}")
    if not all(name in members for name in ("chat.sqlite", "memory.sqlite", "settings.json")):
        raise ArchiveError("Lite 备份缺少必要文件")
    if manifest.get("chat_schema") != CHAT_SCHEMA_VERSION or manifest.get("memory_schema") != MEMORY_SCHEMA_VERSION:
        raise ArchiveError("Lite 备份的数据库版本与当前程序不一致")
    try:
        settings = json.loads(members["settings.json"].decode("utf-8"))
    except Exception as exc:  # noqa: BLE001
        raise ArchiveError("Lite 备份 settings.json 非法") from exc
    _validate_lite_settings(settings)
    _validate_sqlite_member(members["memory.sqlite"], kind="memory")
    media_rows = _validate_sqlite_member(members["chat.sqlite"], kind="chat")
    referenced: set[str] = set()
    for row in media_rows:
        status = str(row.get("status") or "")
        rel = str(row.get("rel_path") or "")
        if status == "available":
            if not _LITE_MEDIA_RE.fullmatch(rel) or ".." in rel.split("/") or rel not in members:
                raise ArchiveError("Lite 备份媒体记录与其原件不一致")
            if rel in referenced:
                raise ArchiveError("Lite 备份媒体记录与相对路径不是一一对应")
            referenced.add(rel)
        elif status == "missing":
            if rel != "":
                raise ArchiveError("Lite 备份缺失媒体记录格式非法")
        else:
            raise ArchiveError("Lite 备份媒体状态非法")
    archived_media = {name for name in members if name.startswith("media/")}
    if archived_media != referenced:
        raise ArchiveError("Lite 备份包含未引用媒体或缺少已声明媒体")
    return settings


def inspect_lite_backup(path: Path) -> dict[str, Any]:
    members, _kind = _read_members(path)
    if "manifest.json" not in members:
        raise ArchiveError("不是有效的 Lite 备份：缺少 manifest.json")
    manifest = _read_json(members["manifest.json"])
    if not isinstance(manifest, dict) or manifest.get("format") != LITE_BACKUP_FORMAT:
        raise ArchiveError("不是 AgentluoChat-Lite 整档备份")
    if type(manifest.get("version")) is not int or manifest.get("version") != LITE_BACKUP_VERSION:
        raise ArchiveError("不支持的 Lite 备份版本")
    settings = _validate_lite_members(members, manifest)
    return {
        "kind": "lite", "manifest": manifest, "members": members, "warnings": [], "settings": settings,
        "counts": {"files": len(members) - 1, "media": sum(1 for name in members if name.startswith("media/"))},
    }


def restore_lite_backup_into_profile(archive: dict[str, Any], profile: ProfilePaths) -> None:
    """把已校验的 Lite 备份解到一个新的档案目录（调用方随后原子切换 current）。"""
    members: dict[str, bytes] = archive["members"]
    manifest = archive.get("manifest")
    if not isinstance(manifest, dict):
        raise ArchiveError("Lite 备份缺少清单信息")
    _validate_lite_members(members, manifest)
    profile.directory.mkdir(parents=True, exist_ok=True)
    root = profile.directory.resolve()
    for name in ("chat.sqlite", "memory.sqlite", "settings.json"):
        target = (profile.directory / name).resolve()
        if target.parent != root:
            raise ArchiveError("Lite 备份路径非法")
        target.write_bytes(members[name])
    for name, blob in members.items():
        if name.startswith("media/"):
            _safe_name(name)
            target = (profile.directory / name).resolve()
            if root not in target.parents:
                raise ArchiveError("Lite 备份包含越界媒体路径")
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(blob)
    # 两库已通过只读完整性/版本校验；这里再以程序自身打开并关闭原项目导入入口
    try:
        chat = ChatDB(profile.chat_db)
        mem = MemoryDB(profile.memory_db)
    except Exception as exc:  # noqa: BLE001
        raise ArchiveError("Lite 备份数据库无法打开或版本不兼容") from exc
    try:
        chat.close_import()
        chat.set_meta("restored_from_backup", "1")
        chat.set_meta("imported_from_upstream", "0")
    finally:
        chat.close()
        mem.close()
