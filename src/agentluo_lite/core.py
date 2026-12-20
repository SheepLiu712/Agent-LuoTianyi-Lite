from __future__ import annotations

import asyncio
import json
import logging
import shutil
import time
from pathlib import Path
from typing import Any

import httpx

from .chat import ChatService
from .events import EventBus
from .maintenance import MaintenanceService
from .memory import MemoryService
from .model_client import ModelClient, ModelError, ModelNotReady
from .moments import MomentsService, MomentError
from .paths import InstallPaths, ProfilePaths
from .secrets import SecretStore
from .settings import ModelConfigService, PURPOSES, SettingsStore
from .singing import SingingService
from .storage.archive import (
    ArchiveError,
    import_upstream_into_profile,
    inspect_lite_backup,
    inspect_upstream_v2,
    package_lite_backup,
    restore_lite_backup_into_profile,
    snapshot_lite_backup,
)
from .storage.chat_db import ChatDB
from .storage.media import MediaError, MediaStore
from .storage.memory_db import MemoryDB
from .tasks import DiaryService, DynamicInteractionRunner
from .timeutil import beijing_date_str, now_iso
from .touch import TouchService

log = logging.getLogger(__name__)


class CoreError(RuntimeError):
    pass


class Core:
    """进程内应用入口：装配本地档案服务、定时任务与对外命令。"""

    def __init__(
        self,
        paths: InstallPaths,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
        http_client: httpx.AsyncClient | None = None,
        dynamic_interval: float = 240.0,
        diary_interval: float = 20.0,
        clock=None,
    ) -> None:
        self.paths = paths.ensure()
        self.profile = self.paths.ensure_active_profile()
        self._transport = transport
        self._http_client = http_client
        self._dynamic_interval = float(dynamic_interval)
        self._diary_interval = float(diary_interval)
        self._clock = clock
        self.secrets = SecretStore(self.paths.secrets_dir)
        self.events = EventBus()
        self._loops: list[asyncio.Task] = []
        self._index_task: asyncio.Task | None = None
        self._index_cancel: asyncio.Event | None = None
        self._diary_wake = asyncio.Event()
        self._paused = False
        self._archive_lock = asyncio.Lock()
        self._exiting = False
        self._started = False
        self._previews: dict[str, dict[str, Any]] = {}
        self._last_date = beijing_date_str()
        self._ref_cache: dict[str, tuple[bytes, str, str]] = {}
        self._build_services(self.profile)
        self.events.subscribe(self._on_event)

    # ------------------------------------------------------------------ 装配
    def _build_services(self, profile: ProfilePaths) -> None:
        self.profile = profile
        self.settings_store = SettingsStore(profile.settings_file)
        self.config = ModelConfigService(self.settings_store, self.secrets)
        self.chat_db = ChatDB(profile.chat_db)
        self.memory_db = MemoryDB(profile.memory_db)
        self.client = ModelClient(
            self.config,
            client=self._http_client,
            transport=self._transport if self._http_client is None else None,
            reference_loader=self._load_reference,
        )
        self.memory = MemoryService(profile, self.chat_db, self.memory_db, self.config, self.client, self.paths.index_dir(profile.version))
        self.maintenance = MaintenanceService(self.chat_db, self.memory, self.config, self.client, self._prompts())
        self.media = MediaStore(profile, self.chat_db)
        self.singing = SingingService(self.paths.resources, self.chat_db, self.config, self.client, self._prompts())
        touch_service = TouchService(self.paths.resources)
        self.moments = MomentsService(self.chat_db, self.memory, self.events)
        self.chat = ChatService(
            profile=profile,
            cache_dir=self.paths.cache_dir(profile.version, ""),
            db=self.chat_db,
            memory=self.memory,
            maintenance=self.maintenance,
            config=self.config,
            client=self.client,
            prompts=self._prompts(),
            media=self.media,
            singing=self.singing,
            touch=touch_service,
            events=self.events,
            tts_reference_loader=self._load_reference,
            pause_guard=lambda: self._paused,
        )
        self.dynamic = DynamicInteractionRunner(self.chat_db, self.moments, self.config, self.client, self._prompts(), self.events)
        self.diary = DiaryService(
            profile, self.chat_db, self.moments, self.memory, self.config, self.client, self._prompts(),
            self.events, clock=self._clock,
        )

    def _prompts(self):
        from .prompts import PromptLibrary

        if not hasattr(self, "_prompt_library") or self._prompt_library.assets_dir != self.paths.resources:
            self._prompt_library = PromptLibrary(self.paths.resources)
        return self._prompt_library

    def _load_reference(self, tone: str) -> tuple[bytes, str, str]:
        """按语气加载参考音频（每次 TTS 请求随请求上传）。"""
        key = str(tone or "normal")
        if key in self._ref_cache:
            return self._ref_cache[key]
        ref_dir = self.paths.resources / "tts" / "reference_audio"
        try:
            projection = json.loads((self.paths.resources / "tts" / "tts_interface_config.json").read_text(encoding="utf-8")).get("tone_ref_audio_projection", {})
        except (OSError, ValueError):
            projection = {}
        mapping = {"normal": "叙述的参考音频", "happy": "可爱的参考音频2", "tender": "深情的参考音频", "sad": "难过的参考音频", "angry": "活力的参考音频"}
        overrides = self.settings_store.get("voice.tone_references", {}) or {}
        default_name = str(self.settings_store.get("voice.default_reference", "") or "叙述的参考音频")
        name = overrides.get(key) or projection.get(key) or (default_name if key == "normal" else mapping.get(key)) or default_name
        path = ref_dir / f"{name}.wav"
        if not path.is_file():
            path = ref_dir / f"{default_name}.wav"
        if not path.is_file():
            candidates = sorted(ref_dir.glob("*.wav"))
            if not candidates:
                raise ModelError("缺少可用的参考音频")
            path = candidates[0]
        try:
            lyrics = json.loads((ref_dir / "lrc.json").read_text(encoding="utf-8"))
            prompt_text = str(lyrics.get(path.stem) or "")
        except (OSError, ValueError):
            prompt_text = ""
        result = (path.read_bytes(), "audio/wav", prompt_text)
        self._ref_cache[key] = result
        return result

    # ------------------------------------------------------------------ 生命周期
    async def start(self) -> None:
        if self._started:
            return
        self._started = True
        await self.chat.start()
        self._loops = [
            asyncio.create_task(self._dynamic_loop(), name="core-dynamic"),
            asyncio.create_task(self._diary_loop(), name="core-diary"),
        ]
        try:
            await self.diary.on_startup()
        except Exception as exc:  # noqa: BLE001
            log.warning("启动时日记补试失败：%s", type(exc).__name__)
        await self.events.emit("app.ready", at=now_iso())

    async def shutdown(self) -> None:
        if self._exiting:
            return
        self._exiting = True
        for task in self._loops:
            task.cancel()
        if self._loops:
            await asyncio.gather(*self._loops, return_exceptions=True)
        self._loops = []
        if self._index_task is not None and not self._index_task.done():
            if self._index_cancel is not None:
                self._index_cancel.set()
            self._index_task.cancel()
            try:
                await self._index_task
            except (asyncio.CancelledError, Exception):  # noqa: BLE001
                pass
        self._index_task = None
        try:
            await self.chat.shutdown()
        except Exception:  # noqa: BLE001
            pass
        await self._close_profile_resources()
        log.info("核心已停止")

    async def _close_profile_resources(self) -> None:
        for closer in (getattr(self, "client", None),):
            if closer is not None:
                try:
                    await closer.close()
                except Exception:  # noqa: BLE001
                    pass
        for db in (getattr(self, "chat_db", None), getattr(self, "memory_db", None)):
            if db is not None:
                try:
                    db.close()
                except Exception:  # noqa: BLE001
                    pass

    async def _dynamic_loop(self) -> None:
        while not self._exiting:
            try:
                await asyncio.sleep(self._dynamic_interval)
                if self._paused or self._exiting:
                    continue
                await self.dynamic.run_once()
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001
                log.warning("动态检查循环异常：%s", type(exc).__name__)

    async def _diary_loop(self) -> None:
        while not self._exiting:
            try:
                try:
                    await asyncio.wait_for(self._diary_wake.wait(), timeout=self._diary_interval)
                except asyncio.TimeoutError:
                    pass
                self._diary_wake.clear()
                if self._paused or self._exiting:
                    continue
                today = beijing_date_str()
                crossed = today != self._last_date
                self._last_date = today
                if crossed:
                    await self.diary.on_midnight_crossed()
                else:
                    await self.diary.on_messages_changed()
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001
                log.warning("日记检查循环异常：%s", type(exc).__name__)

    async def _on_event(self, event: dict[str, Any]) -> None:
        if event.get("type") == "round_finished":
            self._diary_wake.set()

    # ------------------------------------------------------------------ 状态
    async def bootstrap(self) -> dict[str, Any]:
        profile = self.chat_db.get_profile()
        context = self.chat_db.get_context()
        return {
            "version": "0.1.0",
            "profile": {"version": self.profile.version, "import_available": self.chat_db.import_available() and not self.chat_db.has_personal_data()},
            "paths": {"root": str(self.paths.root), "data": str(self.paths.data), "profile": str(self.profile.directory), "logs": str(self.paths.logs)},
            "history": self.chat.history_page(limit=60),
            "models": self.config.status(),
            "preferences": self.config.preferences(),
            "settings": {
                "proactive_enabled": self.config.proactive_enabled(),
                "auto_read": self.config.auto_read(),
                "tts_consent": self.config.tts_consent(),
                "volume": self.config.volume(),
            },
            "memory": self.memory.stats(),
            "moments_unread": self.moments.unread_count(),
            "avatar": self.avatar_info(),
            "singing": self.singing.catalog_view(),
            "summary": {"summary": context.get("summary") or "", "profile": profile.get("description") or ""},
            "diary": self.diary_state(),
            "tts": self.tts_status(),
        }

    def tts_status(self) -> dict[str, Any]:
        ep = self.config.endpoint("tts")
        return {"ready": ep.ready, "reason": ep.reason, "consent": self.config.tts_consent(), "auto_read": self.config.auto_read(), "provider": "bailian_audio"}

    def diary_state(self) -> dict[str, Any]:
        rows = self.chat_db.query("SELECT * FROM diary_state ORDER BY target_date DESC LIMIT 5")
        return {"recent": rows}

    def avatar_info(self) -> dict[str, Any]:
        media_id = self.settings_store.get("ui.avatar_media_id", "") or ""
        record = self.media.view(media_id) if media_id else None
        return {"configured": bool(record and record.get("available")), "url": (record or {}).get("url", ""), "path": (record or {}).get("path", "")}

    # ------------------------------------------------------------------ 聊天命令
    async def send_text(self, text: str) -> dict[str, Any]:
        self._require_not_paused()
        return await self.chat.send_text(text)

    async def send_image(self, path: str) -> dict[str, Any]:
        self._require_not_paused()
        return await self.chat.send_image(path)

    async def input_state(self, state: str) -> dict[str, Any]:
        return await self.chat.input_state(state)

    async def stop_playback(self) -> dict[str, Any]:
        return await self.chat.stop_playback()

    async def playback_ended(self, play_id: str, status: str) -> dict[str, Any]:
        await self.chat.playback_ended(play_id, status)
        return {"ok": True}

    async def set_window_state(self, state: str) -> dict[str, Any]:
        await self.chat.set_window_state(state)
        return {"ok": True}

    async def touch(self, area: str) -> dict[str, Any]:
        self._require_not_paused()
        return await self.chat.touch(area)

    async def history_page(self, before_seq: int | None = None, limit: int = 60) -> dict[str, Any]:
        return self.chat.history_page(before_seq=before_seq, limit=limit)

    def _require_not_paused(self) -> None:
        if self._paused:
            raise CoreError("正在备份或恢复档案，请稍候再试")
        if self._exiting:
            raise CoreError("程序正在退出")

    # ------------------------------------------------------------------ 偏好 / 开关 / 头像
    async def save_preferences(self, patch: dict[str, Any]) -> dict[str, Any]:
        self._require_not_paused()
        prefs = self.config.save_preferences(patch)
        await self.events.emit("settings.updated", settings=self._settings_view())
        return prefs

    def _settings_view(self) -> dict[str, Any]:
        return {
            "proactive_enabled": self.config.proactive_enabled(),
            "auto_read": self.config.auto_read(),
            "tts_consent": self.config.tts_consent(),
            "volume": self.config.volume(),
        }

    async def set_proactive(self, enabled: bool) -> dict[str, Any]:
        self._require_not_paused()
        self.config.set_proactive_enabled(bool(enabled))
        self.chat.set_proactive_enabled(bool(enabled))
        await self.events.emit("settings.updated", settings=self._settings_view())
        return self._settings_view()

    async def set_auto_read(self, enabled: bool) -> dict[str, Any]:
        self._require_not_paused()
        self.config.set_auto_read(bool(enabled))
        await self.events.emit("settings.updated", settings=self._settings_view())
        return self._settings_view()

    async def set_tts_consent(self, consent: bool) -> dict[str, Any]:
        self._require_not_paused()
        self.config.set_tts_consent(bool(consent))
        await self.events.emit("settings.updated", settings=self._settings_view())
        return self._settings_view()

    async def set_volume(self, volume: float) -> dict[str, Any]:
        self._require_not_paused()
        self.config.set_volume(volume)
        await self.events.emit("settings.updated", settings=self._settings_view())
        return self._settings_view()

    async def set_avatar(self, path: str) -> dict[str, Any]:
        self._require_not_paused()
        source = Path(path)
        if not source.is_file():
            raise MediaError("头像文件不存在")
        data = await asyncio.to_thread(source.read_bytes)
        self._require_not_paused()
        record = await asyncio.to_thread(self.media.save_image_original, data, source.name, kind="avatar")
        if self._paused:
            self.media.delete(record["id"])
            raise CoreError("正在备份或恢复档案，请稍候再试")
        old = str(self.settings_store.get("ui.avatar_media_id", "") or "")
        self.settings_store.update({"ui": {"avatar_media_id": record["id"]}})
        if old and old != record["id"]:
            self.media.delete(old)
        info = self.avatar_info()
        await self.events.emit("avatar.updated", avatar=info)
        return info

    async def reset_avatar(self) -> dict[str, Any]:
        self._require_not_paused()
        old = str(self.settings_store.get("ui.avatar_media_id", "") or "")
        self.settings_store.update({"ui": {"avatar_media_id": ""}})
        if old:
            self.media.delete(old)
        info = self.avatar_info()
        await self.events.emit("avatar.updated", avatar=info)
        return info

    # ------------------------------------------------------------------ 模型配置
    def models_status(self) -> dict[str, Any]:
        return self.config.status()

    async def _emit_models(self) -> None:
        await self.events.emit("models.updated", models=self.config.status())

    async def save_one_key(self, api_key: str, workspace_id: str | None = None) -> dict[str, Any]:
        self._require_not_paused()
        self.config.save_one_key(api_key, workspace_id)
        await self._emit_models()
        return self.config.status()

    async def save_manual_model(self, purpose: str, **fields: Any) -> dict[str, Any]:
        self._require_not_paused()
        self.config.save_manual(purpose, **fields)
        await self._emit_models()
        return self.config.status()

    async def clear_model_key(self, purpose: str) -> dict[str, Any]:
        self._require_not_paused()
        self.config.clear_key(purpose)
        await self._emit_models()
        return self.config.status()

    async def verify_model(self, purpose: str) -> dict[str, Any]:
        self._require_not_paused()
        if purpose not in PURPOSES:
            raise ValueError("未知模型用途")
        ok, message = await self.client.verify(purpose)
        if self._paused:
            raise CoreError("正在备份或恢复档案，验证结果未保存")
        self.config.set_verification(purpose, ok, message)
        result = {"purpose": purpose, "ok": ok, "message": message}
        await self.events.emit("model.verification", **result)
        await self._emit_models()
        return result

    # ------------------------------------------------------------------ 长期回忆
    async def memory_status(self) -> dict[str, Any]:
        status = self.memory.recall_status()
        status["progress"] = self.memory.build_progress()
        status["counts"] = self.memory.db.counts()
        return status

    async def set_recall_enabled(self, enabled: bool) -> dict[str, Any]:
        self._require_not_paused()
        self.settings_store.update({"memory": {"recall_enabled": bool(enabled)}})
        await self.events.emit("memory.index_updated", **await self.memory_status())
        return await self.memory_status()

    async def start_build_index(self) -> dict[str, Any]:
        self._require_not_paused()
        if self._index_task is not None and not self._index_task.done():
            return {"started": False, "message": "索引正在建立中"}
        if not self.config.endpoint("embedding").ready:
            raise ModelNotReady(f"文本向量化未就绪：{self.config.endpoint('embedding').reason}")
        self._index_cancel = asyncio.Event()

        def progress(payload: dict[str, Any]) -> None:
            try:
                asyncio.get_running_loop().create_task(self.events.emit("memory.index_progress", **payload))
            except RuntimeError:
                pass

        async def run() -> None:
            try:
                await self.memory.build_index(progress=progress, cancel_event=self._index_cancel)
                await self.events.emit("memory.index_updated", **await self.memory_status())
            except asyncio.CancelledError:
                await self.events.emit("memory.index_updated", **await self.memory_status())
                raise
            except Exception as exc:  # noqa: BLE001
                await self.events.emit("memory.index_error", error=str(exc)[:200], **await self.memory_status())

        self._index_task = asyncio.create_task(run(), name="memory-index-build")
        return {"started": True}

    async def cancel_build_index(self) -> dict[str, Any]:
        if self._index_task is not None and not self._index_task.done():
            if self._index_cancel is not None:
                self._index_cancel.set()
            self._index_task.cancel()
        return {"cancelled": True}

    async def memory_list(self, limit: int = 200) -> dict[str, Any]:
        items = self.memory.list_items(limit=limit)
        return {"items": [self._memory_view(item) for item in items], "status": await self.memory_status()}

    def _memory_view(self, row: dict[str, Any]) -> dict[str, Any]:
        return {
            "id": row["id"], "kind": row["kind"], "source_type": row["source_type"], "source_id": row["source_id"],
            "speaker": row.get("speaker"), "title": row.get("title"), "content": row["content"],
            "occurred_at": row.get("occurred_at"), "local_time": local_time(row.get("occurred_at")),
        }

    async def delete_memory(self, item_id: str) -> dict[str, Any]:
        self._require_not_paused()
        deleted = self.memory.delete_item(item_id)
        return {"deleted": deleted}

    # ------------------------------------------------------------------ 动态
    async def moments_list(self, limit: int = 50, before: str | None = None) -> dict[str, Any]:
        return self.moments.list_posts(limit=limit, before=before)

    async def moment_detail(self, post_id: str) -> dict[str, Any]:
        post = self.moments.get_post(post_id)
        if post is None:
            raise MomentError("动态不存在")
        return post

    def media_view(self, media_id: str) -> dict[str, Any]:
        record = self.media.view(media_id)
        if record is None:
            raise MediaError("媒体不存在")
        return record

    async def publish_post(self, content: str) -> dict[str, Any]:
        self._require_not_paused()
        return await self.moments.publish_user_post(content)

    async def comment(self, post_id: str, content: str, parent_comment_id: str | None = None) -> dict[str, Any]:
        self._require_not_paused()
        return await self.moments.publish_user_comment(post_id, content, parent_comment_id)

    async def mark_read(self) -> dict[str, Any]:
        self._require_not_paused()
        return await self.moments.mark_read()

    # ------------------------------------------------------------------ 缓存
    def cache_size(self) -> int:
        root = self.paths.cache / self.profile.version
        if not root.is_dir():
            return 0
        return sum(p.stat().st_size for p in root.rglob("*") if p.is_file())

    async def clear_cache(self) -> dict[str, Any]:
        self._require_not_paused()
        root = self.paths.cache / self.profile.version
        freed = self.cache_size()
        if root.is_dir():
            for child in root.iterdir():
                if child.is_dir():
                    shutil.rmtree(child, ignore_errors=True)
                else:
                    try:
                        child.unlink()
                    except OSError:
                        pass
        await self.events.emit("cache.cleared", freed=freed)
        return {"freed": freed}

    def cached_tts_path(self, message_id: str) -> str:
        for fmt in ("wav", "mp3", "pcm"):
            path = self.paths.cache_dir(self.profile.version, "tts") / f"{message_id}.{fmt}"
            if path.is_file() and path.stat().st_size > 0:
                return str(path)
        return ""

    # ------------------------------------------------------------------ 归档
    async def preview_archive(self, kind: str, path: str) -> dict[str, Any]:
        self._require_not_paused()
        if kind == "upstream":
            if not self.chat_db.import_available() or self.chat_db.has_personal_data():
                raise ArchiveError("当前档案已有个人交互或已导入/恢复过档案，不能再次导入原项目数据")
            loaded = await asyncio.to_thread(inspect_upstream_v2, Path(path))
        elif kind == "lite":
            loaded = await asyncio.to_thread(inspect_lite_backup, Path(path))
        else:
            raise ArchiveError("未知的导入类型")
        preview_id = "pv-" + now_iso().replace(":", "").replace("-", "").replace("+", "") + "-" + str(len(self._previews) + 1)
        self._previews[preview_id] = {"kind": kind, "path": str(path), "loaded": loaded, "created": time.time()}
        return {
            "preview_id": preview_id, "kind": kind, "path": str(path),
            "counts": loaded.get("counts", {}), "warnings": loaded.get("warnings", []),
            "media_missing": loaded.get("media_missing", 0),
            "exported_at": (loaded.get("data") or {}).get("exported_at") or (loaded.get("manifest") or {}).get("created_at"),
            "scope": (loaded.get("data") or {}).get("scope") or (loaded.get("manifest") or {}).get("scope"),
        }

    async def commit_archive(self, preview_id: str, *, mode: str = "merge", confirm_replace: bool = False) -> dict[str, Any]:
        preview = self._previews.get(preview_id)
        if preview is None:
            raise ArchiveError("预览已失效，请重新选择归档并预览")
        self._require_not_paused()
        async with self._archive_lock:
            if self._paused:
                raise CoreError("正在执行另一个档案操作")
            if preview["kind"] == "upstream":
                # 确认时复核：空档案、导入机会仍可用、来源内容未变
                if not self.chat_db.import_available() or self.chat_db.has_personal_data():
                    raise ArchiveError("当前档案已有个人交互或已导入/恢复过档案，不能再次导入原项目数据")
                loaded = await asyncio.to_thread(inspect_upstream_v2, Path(preview["path"]))
                if loaded["counts"] != preview["loaded"]["counts"] or loaded["manifest"] != preview["loaded"]["manifest"]:
                    raise ArchiveError("归档内容在预览后发生变化，请重新预览")
                return await self._do_import_upstream(loaded)
            if preview["kind"] == "lite":
                if not confirm_replace:
                    raise ArchiveError("恢复 Lite 备份会替换当前整档，需要明确确认")
                loaded = await asyncio.to_thread(inspect_lite_backup, Path(preview["path"]))
                if loaded["manifest"] != preview["loaded"]["manifest"]:
                    raise ArchiveError("备份内容在预览后发生变化，请重新预览")
                return await self._do_restore_lite(loaded)
            raise ArchiveError("未知的归档类型")

    async def _do_import_upstream(self, loaded: dict[str, Any]) -> dict[str, Any]:
        self._paused = True
        try:
            if self.chat._current is not None or self.chat._pending or self.chat._image_tasks:
                raise CoreError("当前有未完成的聊天处理，请稍后再导入")
            await self.chat.cancel_background_maintenance()
            new_version = self.paths.new_version()
            new_profile = self.paths.profile(new_version)
            base_settings = self.settings_store.data
            try:
                await asyncio.to_thread(import_upstream_into_profile, loaded, new_profile, base_settings=base_settings)
            except Exception:
                shutil.rmtree(new_profile.directory, ignore_errors=True)
                raise
            await self._switch_profile(new_version)
            return {"committed": True, "kind": "upstream", "profile_version": new_version, "counts": loaded["counts"], "warnings": loaded.get("warnings", [])}
        finally:
            self._paused = False
            self.chat.wake()

    async def _do_restore_lite(self, loaded: dict[str, Any]) -> dict[str, Any]:
        self._paused = True
        try:
            if self.chat._current is not None or self.chat._pending or self.chat._image_tasks:
                raise CoreError("当前有未完成的聊天处理，请稍后再恢复")
            await self.chat.cancel_background_maintenance()
            new_version = self.paths.new_version()
            new_profile = self.paths.profile(new_version)
            try:
                await asyncio.to_thread(restore_lite_backup_into_profile, loaded, new_profile)
            except Exception:
                shutil.rmtree(new_profile.directory, ignore_errors=True)
                raise
            await self._switch_profile(new_version)
            return {"committed": True, "kind": "lite", "profile_version": new_version, "counts": loaded["counts"]}
        finally:
            self._paused = False
            self.chat.wake()

    async def _switch_profile(self, new_version: str) -> None:
        await self.chat.shutdown()
        if self._index_task is not None and not self._index_task.done():
            self._index_task.cancel()
        await self._close_profile_resources()
        self.paths.switch_current(new_version)
        new_profile = self.paths.profile(new_version)
        self._build_services(new_profile)
        self._last_date = beijing_date_str()
        await self.chat.start()
        await self.events.emit("profile.changed", version=new_version)
        await self.events.emit("moments.updated", reason="profile_changed")

    async def backup(self, target_path: str) -> dict[str, Any]:
        self._require_not_paused()
        async with self._archive_lock:
            if self._paused:
                raise CoreError("正在执行另一个档案操作")
            self._paused = True
            try:
                if self.chat._current is not None or self.chat._pending or self.chat._image_tasks:
                    raise CoreError("当前有未完成的聊天处理，请稍后再备份")
                await self.chat.cancel_background_maintenance()
                snapshot = await asyncio.to_thread(snapshot_lite_backup, self.profile)
            finally:
                self._paused = False
                self.chat.wake()
            path = await asyncio.to_thread(package_lite_backup, snapshot, Path(target_path))
            return {"path": str(path)}

    def close_previews(self) -> None:
        self._previews.clear()


def local_time(value: Any) -> str:
    from .timeutil import local_iso

    return local_iso(value)
