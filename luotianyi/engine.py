from __future__ import annotations

import asyncio
import base64
import json
import logging
import logging.handlers
import time
from pathlib import Path
from typing import Any

from .app_paths import AppPaths
from .chat import ChatService
from .config import Config, ConfigError, ConfigStore
from .core.activity import EventStore
from .core.db import Database
from .core.events import EventBus
from .core.llm import LLMError, LLMService
from .core.timeutil import local_now, now_iso, to_local_iso
from .features.call import CallService
from .features.media import MediaStore, MediaUnderstandingService
from .features.singing import SingingService
from .features.transfer import TransferError, TransferService
from .maintenance import MaintenanceService, ensure_singletons
from .memory import MemoryService, MemoryStore
from .moments import MomentsService
from .preferences import PreferencesService
from .proactive import ProactiveService, TouchService
from .prompts import PromptLibrary
from .tts import TTSError, TTSService
from .world.scheduler import WorldScheduler
from .world.tasks_core import (
    BiliDynamicFetcherTask,
    DiaryTask,
    DynamicInteractionTask,
    ExpiredEventCleanupTask,
)
from .world.tasks_more import (
    AutoSongLearnerTask,
    CitywalkTask,
    QQMusicCredentialRefreshTask,
    SongKnowledgeTask,
)

log = logging.getLogger(__name__)


def setup_logging(paths: AppPaths, level: str = "INFO") -> None:
    paths.logs_dir.mkdir(parents=True, exist_ok=True)
    root = logging.getLogger()
    root.setLevel(getattr(logging, str(level).upper(), logging.INFO))
    if not any(isinstance(h, logging.handlers.RotatingFileHandler) for h in root.handlers):
        handler = logging.handlers.RotatingFileHandler(
            paths.logs_dir / "agentluo-lite.log", maxBytes=2 * 1024 * 1024, backupCount=3, encoding="utf-8"
        )
        handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
        root.addHandler(handler)


class Engine:
    """本地引擎：装配全部单人服务，并暴露供桌面 Bridge 调用的 dispatch(method, params)。"""

    def __init__(
        self,
        paths: AppPaths,
        *,
        llm: Any | None = None,
        tts: Any | None = None,
        speech_audio_io: Any | None = None,
        http_transport: Any | None = None,
    ) -> None:
        self.paths = paths
        self.store = ConfigStore(paths.config_file)
        self.config: Config = self.store.load() if paths.config_file.exists() else self.store.save(Config().data)
        setup_logging(paths, str(self.config.get("ui.log_level") or "INFO"))
        self.db = Database(paths.db_path)
        ensure_singletons(self.db)
        self.events = EventBus()
        self.prompts = PromptLibrary(paths.assets_dir)
        self.llm = llm or LLMService(self.config, transport=http_transport)
        self.tts = tts or TTSService(self.config, paths.audio_dir, transport=http_transport)
        self.memory = MemoryService(MemoryStore(self.db, self.config), self.llm, self.config, self.events)
        self.maintenance = MaintenanceService(self.db, self.llm, self.memory, self.config, self.prompts, self.events)
        self.preferences = PreferencesService(self.db, self.llm, self.config, self.events)
        self.moments = MomentsService(self.db, self.events, self.memory)
        self.event_store = EventStore(self.db)
        self.media = MediaStore(self.db, paths.media_dir, self.config)
        self.media_understanding = MediaUnderstandingService(self.db, self.media, self.llm, self.prompts, self.config)
        self.singing = SingingService(self.db, self.config, self.prompts, self.llm, paths.singing_dir)
        self.chat = ChatService(
            self.db, self.llm, self.tts, self.memory, self.maintenance, self.preferences, self.prompts, self.config, self.events, singing=self.singing
        )
        self.touch = TouchService(self.config, self.prompts, paths.assets_dir)
        self.transfer = TransferService(self.db, self.media, paths.backups_dir, events=self.events, memory=self.memory)
        self.call = CallService(
            self.db, self.config, self.llm, self.tts, self.chat, self.memory, self.maintenance, self.preferences,
            self.prompts, self.events, audio_io=speech_audio_io,
        )
        self.proactive = ProactiveService(self.db, self.config, self.chat, self.events, self.event_store)
        default_credential = paths.home / "qq_music_credential.json"
        self.credential_file = default_credential
        self.tasks = [
            ExpiredEventCleanupTask(self.config, self.event_store),
            BiliDynamicFetcherTask(self.config, self.db, self.event_store, self.llm, self.prompts, home_dir=paths.home),
            DiaryTask(self.config, self.db, self.llm, self.moments, self.prompts, self.preferences),
            DynamicInteractionTask(self.config, self.moments, self.llm, self.prompts, self.preferences),
            CitywalkTask(self.config, self.db, self.event_store, self.memory, self.moments, self.llm, self.prompts, paths.citywalk_reports_dir),
            SongKnowledgeTask(self.config, self.db, self.memory, self.llm, self.prompts),
            AutoSongLearnerTask(self.config, self.db, self.event_store, self.memory, self.moments, self.llm, self.prompts, paths.singing_dir, default_credential),
            QQMusicCredentialRefreshTask(self.config, default_credential),
        ]
        self.scheduler = WorldScheduler(self.db, self.tasks, events=self.events, timezone=str(self.config.get("world.timezone") or "Asia/Shanghai"))
        self._loops: list[asyncio.Task] = []
        self._startup_world_task: asyncio.Task | None = None
        self._running = False
        self._started_at = now_iso()

    # ------------------------------------------------------------------ 生命周期
    async def start(self) -> None:
        if self._running:
            return
        self._running = True
        self._started_at = now_iso()
        try:
            await self.chat.ensure_welcome()
        except Exception as exc:  # noqa: BLE001
            log.warning("欢迎语发送失败：%s", exc)
        self._loops = [
            asyncio.create_task(self._embedding_loop(), name="engine-embeddings"),
            asyncio.create_task(self._proactive_loop(), name="engine-proactive"),
        ]
        # 严格在每次进程启动时检查一次；运行期间不设任何世界任务定时器
        self._startup_world_task = asyncio.create_task(self._startup_world(), name="engine-world-first-launch")
        await self.events.emit("app.ready", started_at=self._started_at)

    async def _startup_world(self) -> None:
        try:
            await self.scheduler.check_on_startup()
        except Exception as exc:  # noqa: BLE001
            log.exception("世界任务首次启动检查失败：%s", exc)

    async def _embedding_loop(self) -> None:
        while self._running:
            try:
                await self.memory.wait_for_work(timeout=3.0)
                if not self._running:
                    break
                await self.memory.process_pending_embeddings()
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001
                log.warning("嵌入后台循环异常：%s", exc)
                await asyncio.sleep(5)

    async def _proactive_loop(self) -> None:
        while self._running:
            try:
                await asyncio.sleep(15)
                if not self._running:
                    break
                await self.proactive.maybe_trigger()
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001
                log.info("主动发言循环异常：%s", exc)

    async def stop(self) -> None:
        if not self._running:
            await self._close_resources()
            return
        self._running = False
        for task in self._loops:
            task.cancel()
        if self._loops:
            await asyncio.gather(*self._loops, return_exceptions=True)
        self._loops = []
        try:
            await self.chat.shutdown()
        except Exception:  # noqa: BLE001
            pass
        try:
            await self.call.shutdown()
        except Exception:  # noqa: BLE001
            pass
        try:
            await self.scheduler.shutdown()
        except Exception:  # noqa: BLE001
            pass
        await self._close_resources()
        log.info("引擎已停止")

    async def _close_resources(self) -> None:
        for component in (self.tts, self.llm):
            try:
                await component.close()
            except Exception:  # noqa: BLE001
                pass
        try:
            self.db.close()
        except Exception:  # noqa: BLE001
            pass

    # ------------------------------------------------------------------ 查询
    async def bootstrap(self) -> dict[str, Any]:
        history = self.chat.list_messages(limit=80)
        return {
            "version": "0.1.0",
            "paths": {"home": str(self.paths.home), "data": str(self.paths.data_dir), "logs": str(self.paths.logs_dir)},
            "character": self.prompts.manifest(),
            "config": self.config.masked_snapshot(),
            "history": history,
            "state": self.chat.state,
            "moments_unread": self.moments.unread_count(),
            "memory": self.memory.stats(),
            "profile": self.maintenance.profile_snapshot(),
            "preferences": self.preferences.get(),
            "world": self.scheduler.status(),
            "singing": self.singing.catalog_view(),
            "call": self.call.capability(),
            "avatar": self.avatar_info(),
            "tts": {
                "provider": getattr(self.tts, "provider_name", lambda: "custom")(),
                "configured": bool(self.tts.is_configured()),
            },
        }

    def avatar_info(self) -> dict[str, Any]:
        media_id = self.db.scalar("SELECT value FROM kv WHERE key='avatar_media_id'", default="")
        record = self.media.get(media_id) if media_id else None
        return {"configured": bool(record), "url": record["url"] if record else ""}

    def memory_snapshot(self, limit: int = 100) -> dict[str, Any]:
        items = self.memory.store.list_items(limit=limit)
        view = []
        tz = self.config.get("world.timezone")
        for row in items:
            view.append(
                {
                    "id": row["id"],
                    "kind": row["kind"],
                    "speaker": row.get("speaker"),
                    "title": row.get("title"),
                    "content": row["content"],
                    "occurred_at": row["occurred_at"],
                    "local_time": to_local_iso(row["occurred_at"], tz),
                }
            )
        return {"items": view, "stats": self.memory.stats(), "profile": self.maintenance.profile_snapshot()}

    def logs_tail(self, limit: int = 200) -> list[str]:
        path = self.paths.logs_dir / "agentluo-lite.log"
        if not path.is_file():
            return []
        try:
            lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
            return lines[-max(1, min(int(limit), 1000)) :]
        except OSError:
            return []

    # ------------------------------------------------------------------ 配置重载
    def reload_config(self, config: Config) -> None:
        self.config = config
        for obj in (self.memory, self.maintenance, self.preferences, self.moments, self.media, self.media_understanding, self.singing, self.chat, self.touch, self.transfer, self.call, self.proactive, self.scheduler):
            if hasattr(obj, "config"):
                obj.config = config
        if hasattr(self.memory, "store"):
            self.memory.store.config = config
        if hasattr(self.tts, "_config"):
            self.tts._config = config
        if hasattr(self.llm, "_config"):
            self.llm._config = config
        if hasattr(self.moments, "db"):
            pass
        for task in self.tasks:
            task.config = config
        self.scheduler.timezone = str(config.get("world.timezone") or "Asia/Shanghai")
        self.touch.probability = float(config.get("ui.touch_probability", 1.0) or 1.0)
        if hasattr(self.singing, "singing_dir"):
            configured = str(config.get("singing.resource_path") or "").strip()
            if configured:
                self.singing.singing_dir = Path(configured)
        if hasattr(self.call, "config"):
            self.call.config = config

    # ------------------------------------------------------------------ 图片 / 语音消息
    async def send_image(self, data: bytes, filename: str | None = None) -> dict[str, Any]:
        record = await asyncio.to_thread(self.media.save_image_bytes, data, original_name=filename)
        description = await self.media_understanding.describe_image(record["id"])
        display = "[图片]"
        if description:
            model_content = f"[一张图片]:{description}"
        elif not self.llm.is_configured("vision"):
            model_content = "[一张图片]（当前未配置视觉模型，无法识别图片内容）"
        else:
            model_content = "[一张图片]（图片识别失败）"
        result = await self.chat.send_media_message(
            content=display, model_content=model_content, kind="image", media_id=record["id"], meta={"description": description}
        )
        return {**result, "media": record, "description": description}

    async def send_voice(self, data: bytes, mime: str | None = None, duration_ms: int | None = None) -> dict[str, Any]:
        record = await asyncio.to_thread(self.media.save_audio_bytes, data, mime=mime, duration_ms=duration_ms)
        understanding = await self.media_understanding.understand_audio(record["id"])
        if understanding["status"] == "understood":
            parts = [f"[语音消息]"]
            if understanding.get("transcript"):
                parts.append(f"转写：{understanding['transcript']}")
            if understanding.get("emotion"):
                parts.append(f"情绪：{understanding['emotion']}")
            if understanding.get("sound_description"):
                parts.append(f"声音描述：{understanding['sound_description']}")
            model_content = "；".join(parts)
            display = f"[语音消息] {understanding.get('transcript') or understanding.get('sound_description') or ''}".strip()
        else:
            model_content = "[语音消息]（未能识别语音内容）" if self.llm.is_configured("audio") else "[语音消息]（当前未配置语音理解模型）"
            display = "[语音消息]"
        result = await self.chat.send_media_message(
            content=display, model_content=model_content, kind="voice", media_id=record["id"], meta={"understanding": understanding}
        )
        return {**result, "media": record, "understanding": understanding}

    # ------------------------------------------------------------------ 分发
    async def dispatch(self, method: str, params: dict[str, Any] | None = None) -> Any:
        params = params or {}
        handler = getattr(self, f"_m_{method.replace('.', '_')}", None)
        if handler is None:
            raise ValueError(f"未知方法：{method}")
        return await handler(params)

    async def _m_app_bootstrap(self, p: dict[str, Any]) -> Any:
        return await self.bootstrap()

    async def _m_app_ping(self, p: dict[str, Any]) -> Any:
        return {"pong": True, "at": now_iso()}

    async def _m_chat_send_text(self, p: dict[str, Any]) -> Any:
        return await self.chat.send_text(str(p.get("text") or ""))

    async def _m_chat_cancel(self, p: dict[str, Any]) -> Any:
        return {"cancelled": await self.chat.cancel()}

    async def _m_chat_history(self, p: dict[str, Any]) -> Any:
        return self.chat.list_messages(limit=int(p.get("limit") or 80), before_seq=p.get("before_seq"))

    async def _m_chat_retry_tts(self, p: dict[str, Any]) -> Any:
        return {"queued": await self.chat.retry_tts(str(p.get("message_id") or ""))}

    async def _m_chat_touch(self, p: dict[str, Any]) -> Any:
        reaction = self.touch.react(str(p.get("area") or "default"))
        await self.events.emit("avatar.react", **reaction)
        return reaction

    async def _m_chat_send_image(self, p: dict[str, Any]) -> Any:
        path = str(p.get("path") or "").strip()
        if path:
            data = await asyncio.to_thread(Path(path).read_bytes)
            filename = Path(path).name
        else:
            raw = str(p.get("data_base64") or "")
            if not raw:
                raise ValueError("缺少图片数据")
            data = base64.b64decode(raw.split(",")[-1] if raw.startswith("data:") else raw, validate=True)
            filename = p.get("filename")
        return await self.send_image(data, filename)

    async def _m_chat_send_voice(self, p: dict[str, Any]) -> Any:
        raw = str(p.get("data_base64") or "")
        if not raw:
            raise ValueError("缺少语音数据")
        data = base64.b64decode(raw.split(",")[-1] if raw.startswith("data:") else raw, validate=True)
        return await self.send_voice(data, p.get("mime_type"), p.get("duration_ms"))

    async def _m_media_info(self, p: dict[str, Any]) -> Any:
        record = self.media.get(str(p.get("media_id") or ""))
        if record is None:
            raise ValueError("媒体不存在")
        return record

    async def _m_moments_list(self, p: dict[str, Any]) -> Any:
        return self.moments.list_posts(limit=int(p.get("limit") or 50), before=p.get("before"))

    async def _m_moments_get(self, p: dict[str, Any]) -> Any:
        post = self.moments.get_post(str(p.get("post_id") or ""))
        if post is None:
            raise ValueError("动态不存在")
        return post

    async def _m_moments_publish(self, p: dict[str, Any]) -> Any:
        post = await self.moments.publish_user_post(str(p.get("content") or ""), p.get("image_refs") or [])
        return post

    async def _m_moments_comment(self, p: dict[str, Any]) -> Any:
        return await self.moments.publish_user_comment(
            str(p.get("post_id") or ""), str(p.get("content") or ""), p.get("parent_comment_id")
        )

    async def _m_moments_mark_read(self, p: dict[str, Any]) -> Any:
        return await self.moments.mark_read()

    async def _m_memory_list(self, p: dict[str, Any]) -> Any:
        return self.memory_snapshot(int(p.get("limit") or 100))

    async def _m_memory_delete(self, p: dict[str, Any]) -> Any:
        deleted = self.memory.store.delete_item(str(p.get("id") or ""))
        return {"deleted": deleted, "stats": self.memory.stats()}

    async def _m_memory_update_profile(self, p: dict[str, Any]) -> Any:
        text = str(p.get("description") or "").strip()
        if len(text) > int(self.config.get("memory.profile_limit", 200)):
            raise ValueError("画像超过长度上限")
        row = self.maintenance.profile_row()
        self.db.execute(
            "UPDATE user_profile SET description=?, version=version+1, updated_at=? WHERE id=1",
            (text, now_iso()),
        )
        await self.events.emit("memory.profile_updated", profile=text, manual=True)
        return self.maintenance.profile_snapshot()

    async def _m_memory_rebuild_index(self, p: dict[str, Any]) -> Any:
        model = self.memory.embedding_model()
        dim = self.memory.embedding_dim()
        self.memory.store.requeue_all(model, dim)
        self.db.execute("UPDATE memory_chunks SET index_state='pending', embedding=NULL, embedding_model=NULL, embedding_dim=NULL, retry_count=0, next_retry_at=NULL")
        self.memory.notify()
        return {"requeued": True}

    async def _m_memory_maintain_now(self, p: dict[str, Any]) -> Any:
        result = await self.maintenance.run_cycle(force_profile=True)
        await self.events.emit("memory.updated", **{k: v for k, v in result.items() if k != "profile"})
        return result

    async def _m_preferences_get(self, p: dict[str, Any]) -> Any:
        return self.preferences.get()

    async def _m_preferences_submit(self, p: dict[str, Any]) -> Any:
        return await self.preferences.submit(p.get("patch") or p)

    async def _m_preferences_clear(self, p: dict[str, Any]) -> Any:
        return self.preferences.clear(p.get("fields"))

    async def _m_world_status(self, p: dict[str, Any]) -> Any:
        return self.scheduler.status()

    async def _m_world_run(self, p: dict[str, Any]) -> Any:
        key = str(p.get("task_key") or "")
        row = await self.scheduler.manual_run(key)
        return {"task": row, "status": self.scheduler.status()}

    async def _m_singing_catalog(self, p: dict[str, Any]) -> Any:
        return self.singing.catalog_view()

    async def _m_singing_play(self, p: dict[str, Any]) -> Any:
        song_id = str(p.get("song_id") or "")
        song = next((s for s in self.singing.catalog() if s["song_id"] == song_id), None)
        if song is None:
            raise ValueError("曲库里没有这首歌")
        segment = self.singing._pick_segment(song)
        verified = self.singing._segment_to_singing(song, segment)
        self.singing.record_played(verified)
        await self.events.emit(
            "sing.requested",
            song_id=verified.song_id,
            title=verified.title,
            segment_name=verified.segment_name,
            audio_path=verified.audio_path,
            start_ms=verified.start_ms,
            end_ms=verified.end_ms,
        )
        return {"song_id": verified.song_id, "title": verified.title, "segment_name": verified.segment_name, "start_ms": verified.start_ms, "end_ms": verified.end_ms}

    async def _m_singing_stop(self, p: dict[str, Any]) -> Any:
        await self.events.emit("sing.stop", reason="user")
        return {"stopped": True}

    async def _m_call_capability(self, p: dict[str, Any]) -> Any:
        return self.call.capability()

    async def _m_call_start(self, p: dict[str, Any]) -> Any:
        return await self.call.start()

    async def _m_call_hangup(self, p: dict[str, Any]) -> Any:
        return await self.call.hangup(str(p.get("reason") or "user_hangup"))

    async def _m_call_set_muted(self, p: dict[str, Any]) -> Any:
        self.call.set_muted(bool(p.get("muted")))
        return {"muted": bool(p.get("muted"))}

    async def _m_avatar_pick(self, p: dict[str, Any]) -> Any:
        raw = str(p.get("data_base64") or "")
        if not raw:
            raise ValueError("缺少头像数据")
        data = base64.b64decode(raw.split(",")[-1] if raw.startswith("data:") else raw, validate=True)
        record = await asyncio.to_thread(self.media.save_image_bytes, data, kind="avatar", original_name=p.get("filename"))
        old = self.db.scalar("SELECT value FROM kv WHERE key='avatar_media_id'", default="")
        self.db.execute("INSERT INTO kv(key, value) VALUES('avatar_media_id', ?) ON CONFLICT(key) DO UPDATE SET value=excluded.value", (record["id"],))
        if old and old != record["id"]:
            self.media.delete(old)
        await self.events.emit("avatar.updated", avatar=self.avatar_info())
        return self.avatar_info()

    async def _m_avatar_reset(self, p: dict[str, Any]) -> Any:
        old = self.db.scalar("SELECT value FROM kv WHERE key='avatar_media_id'", default="")
        self.db.execute("DELETE FROM kv WHERE key='avatar_media_id'")
        if old:
            self.media.delete(old)
        await self.events.emit("avatar.updated", avatar=self.avatar_info())
        return self.avatar_info()

    async def _m_settings_get(self, p: dict[str, Any]) -> Any:
        return {"config": self.config.masked_snapshot(), "paths": {"home": str(self.paths.home), "data": str(self.paths.data_dir), "backups": str(self.paths.backups_dir), "logs": str(self.paths.logs_dir), "singing": str(self.singing.singing_dir), "media": str(self.paths.media_dir)}}

    async def _m_settings_save(self, p: dict[str, Any]) -> Any:
        patch = p.get("patch") if isinstance(p.get("patch"), dict) else {}
        clear = p.get("clear_secrets") if isinstance(p.get("clear_secrets"), list) else []
        try:
            new_config = self.store.update_from_ui(patch, clear_secrets=clear)
        except ConfigError:
            raise
        self.reload_config(new_config)
        await self.events.emit("settings.updated", config=new_config.masked_snapshot())
        return {"config": new_config.masked_snapshot()}

    async def _m_settings_test_model(self, p: dict[str, Any]) -> Any:
        purpose = str(p.get("purpose") or "chat")
        try:
            if purpose == "embedding":
                vectors = await self.llm.embed(["测试"])
                return {"ok": True, "message": f"Embedding 正常（维度 {len(vectors[0])}）"}
            if purpose in {"chat", "assist"}:
                text = await self.llm.chat([{"role": "user", "content": "请只回复：OK"}], provider=purpose, max_tokens=20, temperature=0)
                return {"ok": True, "message": f"连接正常：{text.strip()[:40]}"}
            if purpose == "vision":
                if not self.llm.is_configured("vision"):
                    return {"ok": False, "message": "视觉模型缺少配置（base_url/model/api_key）"}
                return {"ok": True, "message": "视觉模型配置完整（真实识图将在发送图片时调用）"}
            if purpose == "audio":
                if not self.llm.is_configured("audio"):
                    return {"ok": False, "message": "音频模型缺少配置（base_url/model/api_key）"}
                return {"ok": True, "message": "音频模型配置完整（真实语音将在发送语音时调用）"}
            if purpose == "realtime":
                rt = self.call._realtime_config()
                ok = bool(str(rt.get("api_key") or "").strip()) and "realtime" in str(rt.get("model") or "").lower()
                return {"ok": ok, "message": "实时通话配置完整" if ok else "实时通话配置不完整（需要 API Key 与含 realtime 的模型名）"}
            return {"ok": False, "message": f"未知用途：{purpose}"}
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "message": f"测试失败：{type(exc).__name__}: {exc}"[:300]}

    async def _m_settings_test_tts(self, p: dict[str, Any]) -> Any:
        try:
            if not self.tts.is_configured():
                return {"ok": False, "message": "TTS 未配置或缺少必填项"}
            text = str(p.get("text") or "你好呀，我是洛天依，很高兴见到你。")
            result = await self.tts.synthesize(text, "normal")
            await self.events.emit(
                "tts.preview",
                path=str(result.cache_path),
                fmt=result.audio.fmt,
                mime=result.audio.mime,
            )
            return {"ok": True, "message": "试听音频已生成", "path": str(result.cache_path), "fmt": result.audio.fmt}
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "message": f"TTS 测试失败：{type(exc).__name__}: {exc}"[:300]}

    async def _m_data_export(self, p: dict[str, Any]) -> Any:
        target = str(p.get("target_path") or "").strip()
        if not target:
            raise ValueError("缺少导出路径")
        scope = str(p.get("scope") or "all")
        fmt = str(p.get("format") or "zip").lower()
        if fmt in {"markdown", "md", "txt"}:
            path = await asyncio.to_thread(self.transfer.export_readable, Path(target), scope=scope, fmt="markdown" if fmt == "md" else fmt)
        else:
            path = await asyncio.to_thread(self.transfer.export_zip, Path(target), scope=scope)
        return {"path": str(path)}

    async def _m_data_preview_import(self, p: dict[str, Any]) -> Any:
        path = str(p.get("path") or "").strip()
        if not path:
            raise ValueError("缺少备份文件路径")
        return await asyncio.to_thread(self.transfer.preview_import, Path(path), scope=p.get("scope"))

    async def _m_data_commit_import(self, p: dict[str, Any]) -> Any:
        return await self.transfer.commit_import(
            str(p.get("preview_id") or ""), mode=str(p.get("mode") or "merge"), confirm_replace=bool(p.get("confirm_replace"))
        )

    async def _m_data_restore_backup(self, p: dict[str, Any]) -> Any:
        path = str(p.get("path") or "").strip()
        if not path:
            raise ValueError("缺少备份路径")
        return await self.transfer.restore_backup(Path(path))

    async def _m_data_reset(self, p: dict[str, Any]) -> Any:
        if not p.get("confirm"):
            raise ValueError("重置需要确认")
        await self.chat.cancel()
        return await self.transfer.reset_all()

    async def _m_logs_list(self, p: dict[str, Any]) -> Any:
        return {"lines": self.logs_tail(int(p.get("limit") or 200))}

    async def _m_diagnostics(self, p: dict[str, Any]) -> Any:
        return {
            "python": __import__("sys").version,
            "home": str(self.paths.home),
            "db": str(self.paths.db_path),
            "chat_state": self.chat.state,
            "memory": self.memory.stats(),
            "tts_configured": self.tts.is_configured(),
            "call": self.call.capability(),
            "world": self.scheduler.status(),
            "started_at": self._started_at,
        }
