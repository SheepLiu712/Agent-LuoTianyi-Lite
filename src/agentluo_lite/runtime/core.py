from __future__ import annotations

import asyncio
import copy
import inspect
import json
import logging
import os
import shutil
import time
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx

from agentluo_lite.application.profile.avatar_crop import read_bounded, render_avatar_crop, validate_crop_shape
from agentluo_lite.interaction.chat.service import ChatService
from agentluo_lite.infrastructure.events import EventBus
from agentluo_lite.infrastructure.lifecycle import (
    CoreError,
    WorkPermit,
    WriteGate,
    run_settled,
    settle_awaitable,
    settle_future_ignoring_cancel,
    wait_future_settled,
)
from agentluo_lite.character.memory.maintenance import MaintenanceService
from agentluo_lite.character.memory.service import MemoryService
from agentluo_lite.infrastructure.models.client import ModelClient, ModelError, ModelNotReady
from agentluo_lite.interaction.social.moments import MomentError, MomentsService
from agentluo_lite.infrastructure.platform.paths import InstallPaths, ProfilePaths
from agentluo_lite.runtime.profile_services import ProfileServices
from agentluo_lite.infrastructure.platform.secrets import SecretStore
from agentluo_lite.infrastructure.models.config import PURPOSES, ModelConfigService, SettingsStore
from agentluo_lite.character.skills.singing import SingingService
from agentluo_lite.infrastructure.storage.archive import (
    ArchiveError,
    import_upstream_into_profile,
    inspect_lite_backup,
    inspect_upstream_v2,
    package_lite_backup,
    restore_lite_backup_into_profile,
    snapshot_lite_backup,
)
from agentluo_lite.infrastructure.storage.chat_db import ChatDB
from agentluo_lite.infrastructure.storage.media import MediaError, MediaStore
from agentluo_lite.infrastructure.storage.memory_db import MemoryDB
from agentluo_lite.character.life.tasks import DiaryService, DynamicInteractionRunner
from agentluo_lite.infrastructure.timeutil import beijing_date_str, now_iso
from agentluo_lite.interaction.touch import TouchService

log = logging.getLogger(__name__)


@dataclass
class _IndexBuild:
    token: int
    cancel: asyncio.Event
    profile_version: str
    generation: int
    memory: Any
    task: asyncio.Task | None = None
    active: bool = True


class Core:
    """进程内应用入口：装配本地档案服务、定时任务与对外命令。"""

    PREVIEW_LIMIT = 16
    PREVIEW_TTL_SECONDS = 1800.0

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
        initial_profile = self.paths.ensure_active_profile()
        self._transport = transport
        self._http_client = http_client
        self._dynamic_interval = float(dynamic_interval)
        self._diary_interval = float(diary_interval)
        self._clock = clock
        self._window_state = "foreground"
        self.secrets = SecretStore(self.paths.secrets_dir)
        self.events = EventBus()
        self._loops: list[asyncio.Task] = []
        self._index_task: asyncio.Task | None = None
        self._index_cancel: asyncio.Event | None = None
        self._index_reserved = False
        self._index_build: _IndexBuild | None = None
        self._next_index_token = 0
        self._diary_wake = asyncio.Event()
        self._lifecycle = WriteGate()
        self._profile_generation = 0
        self._services: ProfileServices | None = None
        self._exiting = False
        self._started = False
        self._shutdown_task: asyncio.Task | None = None
        self._post_commit_tasks: set[asyncio.Task] = set()
        self._backup_targets: set[str] = set()
        self._packaging_tasks: dict[asyncio.Task, dict[str, Any]] = {}
        self._preview_generation = 0
        self._previews: dict[str, dict[str, Any]] = {}
        self._last_date = beijing_date_str()
        self._ref_cache: dict[str, tuple[bytes, str, str]] = {}
        services = self._build_services(initial_profile)
        self._install_services(services)
        self.events.subscribe(self._on_event)

    @property
    def _paused(self) -> bool:
        """兼容旧测试/调用方的暂停只读视图；写入等价于手动暂停开关。"""
        return self._lifecycle.paused

    @_paused.setter
    def _paused(self, value: bool) -> None:
        self._lifecycle.set_manual_pause(bool(value))

    # ------------------------------------------------------------------ 装配
    def _build_services(self, profile: ProfilePaths) -> ProfileServices:
        """独立装配候选服务图，不修改当前 Core 状态；失败时关闭已建候选资源。"""
        chat_db: ChatDB | None = None
        memory_db: MemoryDB | None = None
        try:
            settings_store = SettingsStore(profile.settings_file)
            config = ModelConfigService(settings_store, self.secrets)
            chat_db = ChatDB(profile.chat_db)
            memory_db = MemoryDB(profile.memory_db)
            client = ModelClient(
                config,
                client=self._http_client,
                transport=self._transport if self._http_client is None else None,
                reference_loader=self._load_reference,
            )
            memory = MemoryService(
                profile, chat_db, memory_db, config, client, self.paths.index_dir(profile.version)
            )
            maintenance = MaintenanceService(chat_db, memory, config, client, self._prompts())
            media = MediaStore(profile, chat_db)
            singing = SingingService(self.paths.resources, chat_db, config, client, self._prompts())
            touch_service = TouchService(self.paths.resources)
            moments = MomentsService(chat_db, memory, self.events)
            chat = ChatService(
                profile=profile,
                cache_dir=self.paths.cache_dir(profile.version, ""),
                db=chat_db,
                memory=memory,
                maintenance=maintenance,
                config=config,
                client=client,
                prompts=self._prompts(),
                media=media,
                singing=singing,
                touch=touch_service,
                events=self.events,
                tts_reference_loader=self._load_reference,
                pause_guard=lambda: self._paused,
            )
            dynamic = DynamicInteractionRunner(
                chat_db, moments, config, client, self._prompts(), self.events
            )
            diary = DiaryService(
                profile, chat_db, moments, memory, config, client, self._prompts(),
                self.events, clock=self._clock,
            )
            return ProfileServices(
                profile=profile,
                settings_store=settings_store,
                config=config,
                chat_db=chat_db,
                memory_db=memory_db,
                client=client,
                memory=memory,
                maintenance=maintenance,
                media=media,
                singing=singing,
                moments=moments,
                chat=chat,
                dynamic=dynamic,
                diary=diary,
            )
        except BaseException:
            # ModelClient 的资源按需创建，同步装配阶段失败时尚无自有连接需要关闭。
            for db in (chat_db, memory_db):
                if db is not None:
                    try:
                        db.close()
                    except Exception:  # noqa: BLE001
                        pass
            raise

    def _install_services(self, services: ProfileServices) -> None:
        self._profile_generation += 1
        self._services = services
        self.profile = services.profile
        self.settings_store = services.settings_store
        self.config = services.config
        self.chat_db = services.chat_db
        self.memory_db = services.memory_db
        self.client = services.client
        self.memory = services.memory
        self.maintenance = services.maintenance
        self.media = services.media
        self.singing = services.singing
        self.moments = services.moments
        self.chat = services.chat
        self.dynamic = services.dynamic
        self.diary = services.diary

    def _prompts(self):
        from agentluo_lite.character.cognition.prompts import PromptLibrary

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
            projection = json.loads(
                (self.paths.resources / "tts" / "tts_interface_config.json").read_text(encoding="utf-8")
            ).get("tone_ref_audio_projection", {})
        except (OSError, ValueError):
            projection = {}
        mapping = {
            "normal": "叙述的参考音频",
            "happy": "可爱的参考音频2",
            "tender": "深情的参考音频",
            "sad": "难过的参考音频",
            "angry": "活力的参考音频",
        }
        overrides = self.settings_store.get("voice.tone_references", {}) or {}
        default_name = str(self.settings_store.get("voice.default_reference", "") or "叙述的参考音频")
        name = overrides.get(key) or projection.get(key) or (
            default_name if key == "normal" else mapping.get(key)
        ) or default_name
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
        await self._apply_chat_window_state(self.chat, self._window_state)
        await self.chat.start()
        self._loops = [
            asyncio.create_task(self._dynamic_loop(), name="core-dynamic"),
            asyncio.create_task(self._diary_loop(), name="core-diary"),
        ]
        permit = self._lifecycle.admit()
        if permit is not None:
            try:
                diary = self.diary
                await diary.on_startup()
            except Exception as exc:  # noqa: BLE001
                log.warning("启动时日记补试失败：%s", type(exc).__name__)
            finally:
                permit.release()
        await self.events.emit("app.ready", at=now_iso())

    async def shutdown(self) -> None:
        task = self._begin_shutdown_sync()
        cancelled = False
        while not task.done():
            try:
                await asyncio.shield(task)
            except asyncio.CancelledError:
                cancelled = True
                continue
            except BaseException:  # noqa: BLE001
                if task.done():
                    break
        exc: BaseException | None = None
        if task.done() and not task.cancelled():
            try:
                exc = task.exception()
            except BaseException as err:  # noqa: BLE001
                exc = err
        if cancelled:
            raise asyncio.CancelledError
        if exc is not None:
            raise exc

    def _begin_shutdown_sync(self) -> asyncio.Task:
        if self._shutdown_task is not None:
            return self._shutdown_task
        self._exiting = True
        self._invalidate_previews()
        self._lifecycle.begin_shutdown()
        chat = self.chat
        chat.begin_shutdown()
        for task in list(self._loops):
            task.cancel()
        build = self._index_build
        if build is not None and build.task is not None and not build.task.done():
            build.cancel.set()
            build.task.cancel()
        self._shutdown_task = asyncio.create_task(self._shutdown_owned(), name="core-shutdown")
        return self._shutdown_task

    async def _shutdown_owned(self) -> None:
        try:
            if self._loops:
                await asyncio.gather(*self._loops, return_exceptions=True)
            self._loops = []
            await self._lifecycle.close_archive_sessions()
            await self._cancel_packaging_tasks()
            await self._drain_post_commit_tasks()
            await self._lifecycle.drain()
            await self._cancel_live_index()
            await self._await_task_settled(self.chat.shutdown())
            await self._await_task_settled(self.chat.settle_background_writes())
        finally:
            await self._close_profile_resources()
        log.info("核心已停止")

    @staticmethod
    async def _await_task_settled(awaitable: Any) -> Any:
        """等待协作任务结束；外部取消在任务结算后继续抛出。"""
        task = asyncio.ensure_future(awaitable)
        try:
            return await asyncio.shield(task)
        except asyncio.CancelledError:
            await wait_future_settled(task)
            raise

    async def _cancel_packaging_tasks(self) -> None:
        items = list(self._packaging_tasks.items())
        for task, _snapshot in items:
            if not task.done():
                task.cancel()
        for task, snapshot in items:
            await settle_future_ignoring_cancel(task)
            self._discard_snapshot(snapshot)
            self._packaging_tasks.pop(task, None)
            if not task.cancelled():
                try:
                    task.exception()
                except Exception:  # noqa: BLE001
                    pass

    async def _drain_post_commit_tasks(self) -> None:
        while True:
            pending = [task for task in list(self._post_commit_tasks) if not task.done()]
            if not pending:
                return
            for task in pending:
                await settle_future_ignoring_cancel(task)
                if task.done() and not task.cancelled():
                    try:
                        task.exception()
                    except Exception:  # noqa: BLE001
                        pass

    async def _close_services(self, services: ProfileServices | None) -> None:
        if services is None:
            return
        interrupted = False
        memory = getattr(services, "memory", None)
        if memory is not None:
            try:
                was_cancelled, exc = await settle_awaitable(memory.settle_workers())
                interrupted = interrupted or was_cancelled
                if exc is not None and not isinstance(exc, asyncio.CancelledError):
                    log.warning("结算记忆工作线程时出错：%s", type(exc).__name__)
            except BaseException as exc:  # noqa: BLE001
                log.warning("结算记忆工作线程异常：%s", type(exc).__name__)
        client = getattr(services, "client", None)
        if client is not None:
            try:
                was_cancelled, exc = await settle_awaitable(client.close())
                interrupted = interrupted or was_cancelled
                if exc is not None and not isinstance(exc, asyncio.CancelledError):
                    log.warning("关闭模型客户端时出错：%s", type(exc).__name__)
            except BaseException as exc:  # noqa: BLE001
                log.warning("关闭模型客户端异常：%s", type(exc).__name__)
        for db in (getattr(services, "chat_db", None), getattr(services, "memory_db", None)):
            if db is not None:
                try:
                    db.close()
                except Exception:  # noqa: BLE001
                    pass
        if interrupted:
            raise asyncio.CancelledError

    async def _close_profile_resources(self) -> None:
        services = self._services
        if services is not None:
            await self._close_services(services)
            return
        client = getattr(self, "client", None)
        if client is not None:
            try:
                await settle_awaitable(client.close())
            except BaseException:  # noqa: BLE001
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
                if self._exiting:
                    break
                permit = self._lifecycle.admit()
                if permit is None:
                    continue
                try:
                    await self.dynamic.run_once()
                finally:
                    permit.release()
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
                if self._exiting:
                    break
                permit = self._lifecycle.admit()
                if permit is None:
                    continue
                try:
                    diary = self.diary
                    today = beijing_date_str()
                    crossed = today != self._last_date
                    self._last_date = today
                    if crossed:
                        await diary.on_midnight_crossed()
                    else:
                        await diary.on_messages_changed()
                finally:
                    permit.release()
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
            "profile": {
                "version": self.profile.version,
                "import_available": self.chat_db.import_available() and not self.chat_db.has_personal_data(),
            },
            "paths": {
                "root": str(self.paths.root),
                "data": str(self.paths.data),
                "profile": str(self.profile.directory),
                "logs": str(self.paths.logs),
            },
            "history": self.chat.history_page(limit=60),
            "models": self.config.status(),
            "preferences": self.config.preferences(),
            "settings": self._settings_view(),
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
        return {
            "ready": ep.ready,
            "reason": ep.reason,
            "consent": self.config.tts_consent(),
            "auto_read": self.config.auto_read(),
            "provider": "bailian_audio",
        }

    def diary_state(self) -> dict[str, Any]:
        rows = self.chat_db.query("SELECT * FROM diary_state ORDER BY target_date DESC LIMIT 5")
        return {"recent": rows}

    def avatar_info(self) -> dict[str, Any]:
        media_id = self.settings_store.get("ui.avatar_media_id", "") or ""
        record = self.media.view(media_id) if media_id else None
        return {
            "configured": bool(record and record.get("available")),
            "url": (record or {}).get("url", ""),
            "path": (record or {}).get("path", ""),
        }

    # ------------------------------------------------------------------ 聊天命令
    async def send_text(self, text: str) -> dict[str, Any]:
        permit = self._admit_operation()
        try:
            return await self.chat.send_text(text)
        finally:
            permit.release()

    async def send_image(self, path: str) -> dict[str, Any]:
        permit = self._admit_operation()
        try:
            return await self.chat.send_image(path)
        finally:
            permit.release()

    async def input_state(self, state: str) -> dict[str, Any]:
        return await self.chat.input_state(state)

    async def stop_playback(self) -> dict[str, Any]:
        return await self.chat.stop_playback()

    async def playback_ended(self, play_id: str, status: str) -> dict[str, Any]:
        await self.chat.playback_ended(play_id, status)
        return {"ok": True}

    async def set_window_state(self, state: str) -> dict[str, Any]:
        self._window_state = "tray" if state == "tray" else "foreground"
        await self._apply_chat_window_state(self.chat, self._window_state)
        return {"ok": True}

    @staticmethod
    async def _apply_chat_window_state(chat: ChatService, state: str) -> None:
        result = chat.set_window_state(state)
        if inspect.isawaitable(result):
            await result

    async def touch(self, area: str) -> dict[str, Any]:
        self._require_not_paused()
        return await self.chat.touch(area)

    async def history_page(self, before_seq: int | None = None, limit: int = 60) -> dict[str, Any]:
        return self.chat.history_page(before_seq=before_seq, limit=limit)

    def _require_not_paused(self) -> None:
        if self._lifecycle.sealed:
            raise CoreError(self._lifecycle.sealed_message)
        if self._exiting:
            raise CoreError("程序正在退出")
        if self._paused:
            raise CoreError("正在备份或恢复档案，请稍候再试")

    def _admit_operation(self) -> WorkPermit:
        self._require_not_paused()
        permit = self._lifecycle.admit()
        if permit is None:
            self._require_not_paused()
            raise CoreError("正在备份或恢复档案，请稍候再试")
        return permit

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

    async def set_avatar(self, path: str, crop: dict[str, int] | None = None) -> dict[str, Any]:
        self._require_not_paused()
        source = Path(path)
        if not source.is_file():
            raise MediaError("头像文件不存在")
        crop_spec = validate_crop_shape(crop) if crop is not None else None
        permit = self._admit_operation()
        new_media_id: str | None = None
        try:
            data = await run_settled(read_bounded, source)
            self._require_not_paused()
            media = self.media
            if crop_spec is not None:
                processed, _width, _height = await run_settled(render_avatar_crop, data, crop_spec)
                self._require_not_paused()
                record = await run_settled(
                    media.save_image_original,
                    processed,
                    source.name,
                    kind="avatar",
                    on_cancel_result=lambda saved: media.delete(saved["id"]),
                )
            else:
                record = await run_settled(
                    media.save_image_original,
                    data,
                    source.name,
                    kind="avatar",
                    on_cancel_result=lambda saved: media.delete(saved["id"]),
                )
            new_media_id = str(record["id"])
            self._require_not_paused()
            old_media_id = str(self.settings_store.get("ui.avatar_media_id", "") or "")
            try:
                self.settings_store.update({"ui": {"avatar_media_id": new_media_id}})
            except BaseException:
                try:
                    self.settings_store.update({"ui": {"avatar_media_id": old_media_id}})
                except Exception:  # noqa: BLE001
                    pass
                raise
            committed_id = new_media_id
            new_media_id = None
            if old_media_id and old_media_id != committed_id:
                media.delete(old_media_id)
            info = self.avatar_info()
            await self.events.emit("avatar.updated", avatar=info)
            return info
        except BaseException:
            if new_media_id is not None:
                self.media.delete(new_media_id)
            raise
        finally:
            permit.release()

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
        config = self.config
        client = self.client
        profile_version = self.profile.version
        generation = self._profile_generation
        pause_epoch = self._lifecycle.pause_epoch
        endpoint = config.endpoint(purpose)
        if purpose == "tts" and not config.tts_consent():
            raise CoreError("请先在模型设置中允许上传台词和参考音频，再验证语音合成。")
        ticket = config.verification_ticket(purpose)
        try:
            ok, message = await client.verify(purpose, endpoint=endpoint)
            if (
                self._exiting
                or self._paused
                or self._lifecycle.pause_epoch != pause_epoch
                or self.config is not config
                or self.client is not client
                or self.profile.version != profile_version
                or self._profile_generation != generation
            ):
                raise CoreError("配置或档案已发生变化，验证结果未保存")
            if not config.commit_verification(ticket, ok, message):
                raise CoreError("配置已变更，验证结果已丢弃，请重新验证")
            result = {"purpose": purpose, "ok": bool(ok), "message": message}
            await self.events.emit("model.verification", **result)
            await self._emit_models()
            return result
        finally:
            config.discard_verification(ticket)

    # ------------------------------------------------------------------ 长期回忆
    def _index_is_live(self) -> bool:
        build = self._index_build
        return bool(
            build is not None
            and build.active
            and build.task is not None
            and not build.task.done()
            and build.generation == self._profile_generation
            and build.profile_version == self.profile.version
            and build.memory is self.memory
        )

    def _memory_status_for(self, memory: MemoryService | None = None, *, build_active: bool | None = None) -> dict[str, Any]:
        target = self.memory if memory is None else memory
        if build_active is None:
            active = self._index_is_live() if target is self.memory else False
        else:
            active = bool(build_active)
        status = target.recall_status(build_active=active)
        status["profile_version"] = target.profile.version
        status["build_active"] = active
        status["progress"] = target.build_progress()
        status["counts"] = target.db.counts()
        return status

    async def memory_status(self) -> dict[str, Any]:
        return self._memory_status_for()

    async def set_recall_enabled(self, enabled: bool) -> dict[str, Any]:
        permit = self._admit_operation()
        try:
            self.settings_store.update({"memory": {"recall_enabled": bool(enabled)}})
            await self.events.emit("memory.index_updated", **await self.memory_status())
            return await self.memory_status()
        finally:
            permit.release()

    async def _cancel_live_index(self) -> None:
        build = self._index_build
        if build is None:
            return
        task = build.task
        try:
            if task is not None and not task.done():
                build.cancel.set()
                task.cancel()
                await wait_future_settled(task)
        finally:
            if self._index_build is build:
                build.active = False
                self._index_reserved = False
                self._index_cancel = None

    async def start_build_index(self, *, expected_profile_version: str | None = None) -> dict[str, Any]:
        self._require_not_paused()
        current_version = self.profile.version
        if expected_profile_version is not None and expected_profile_version != current_version:
            raise CoreError(
                f"索引建立请求对应的档案版本 {expected_profile_version} 与当前档案 {current_version} 不一致，"
                "档案已切换，请重新确认后建立索引"
            )
        if self._index_is_live():
            return {"started": False, "message": "索引正在建立中"}
        endpoint = self.config.endpoint("embedding")
        if not endpoint.ready:
            raise ModelNotReady(f"文本向量化未就绪：{endpoint.reason}")
        memory = self.memory
        profile_version = self.profile.version
        generation = self._profile_generation
        events = self.events
        cancel_event = asyncio.Event()
        self._next_index_token += 1
        build = _IndexBuild(
            token=self._next_index_token,
            cancel=cancel_event,
            profile_version=profile_version,
            generation=generation,
            memory=memory,
        )
        self._index_build = build
        self._index_cancel = cancel_event
        self._index_reserved = True

        def is_current_build() -> bool:
            return (
                self._index_build is build
                and self._profile_generation == generation
                and self.profile.version == profile_version
                and self.memory is memory
            )

        def progress(payload: dict[str, Any]) -> None:
            if not is_current_build():
                return
            try:
                loop = asyncio.get_running_loop()
            except RuntimeError:
                return

            async def send() -> None:
                if is_current_build():
                    await events.emit(
                        "memory.index_progress", profile_version=profile_version, **payload
                    )

            loop.create_task(send())

        async def run() -> None:
            cancelled = False
            failure: Exception | None = None
            try:
                await memory.build_index(progress=progress, cancel_event=cancel_event)
            except asyncio.CancelledError:
                cancelled = True
            except Exception as exc:  # noqa: BLE001
                failure = exc
            finally:
                if self._index_build is build:
                    build.active = False
                    self._index_reserved = False
            if not is_current_build():
                if cancelled:
                    raise asyncio.CancelledError
                return
            if cancelled:
                await events.emit(
                    "memory.index_updated", **self._memory_status_for(memory, build_active=False)
                )
                raise asyncio.CancelledError
            if failure is not None:
                await events.emit(
                    "memory.index_error",
                    error=str(failure)[:200],
                    **self._memory_status_for(memory, build_active=False),
                )
                return
            await events.emit("memory.index_updated", **self._memory_status_for(memory, build_active=False))

        task = asyncio.create_task(run(), name=f"memory-index-build-{build.token}")
        build.task = task
        self._index_task = task
        return {"started": True}

    async def cancel_build_index(self) -> dict[str, Any]:
        permit = self._lifecycle.track()
        if permit is None:
            self._require_not_paused()
            raise CoreError("程序正在退出")
        try:
            build_before = self._index_build
            memory = self.memory
            profile_version = self.profile.version
            generation = self._profile_generation
            await self._cancel_live_index()
            if self._index_build is build_before and not self._index_is_live():
                reset = memory.reset_orphaned_build()
                if (
                    reset
                    and self._profile_generation == generation
                    and self.profile.version == profile_version
                    and self.memory is memory
                ):
                    await self.events.emit(
                        "memory.index_updated", **self._memory_status_for(memory, build_active=False)
                    )
            return {"cancelled": True}
        finally:
            permit.release()

    async def memory_list(self, limit: int = 200) -> dict[str, Any]:
        items = self.memory.list_items(limit=limit)
        return {"items": [self._memory_view(item) for item in items], "status": await self.memory_status()}

    def _memory_view(self, row: dict[str, Any]) -> dict[str, Any]:
        return {
            "id": row["id"],
            "kind": row["kind"],
            "source_type": row["source_type"],
            "source_id": row["source_id"],
            "speaker": row.get("speaker"),
            "title": row.get("title"),
            "content": row["content"],
            "occurred_at": row.get("occurred_at"),
            "local_time": local_time(row.get("occurred_at")),
        }

    async def delete_memory(self, item_id: str) -> dict[str, Any]:
        self._require_not_paused()
        deleted = self.memory.delete_item(item_id)
        return {"deleted": deleted}

    # ------------------------------------------------------------------ 动态
    async def moments_list(self, limit: int = 50, before: str | tuple[str, str] | None = None) -> dict[str, Any]:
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
        permit = self._admit_operation()
        try:
            return await self.moments.publish_user_post(content)
        finally:
            permit.release()

    async def comment(self, post_id: str, content: str, parent_comment_id: str | None = None) -> dict[str, Any]:
        permit = self._admit_operation()
        try:
            return await self.moments.publish_user_comment(post_id, content, parent_comment_id)
        finally:
            permit.release()

    async def mark_read(self) -> dict[str, Any]:
        permit = self._admit_operation()
        try:
            return await self.moments.mark_read()
        finally:
            permit.release()

    async def call_records(self, *, offset: int = 0, limit: int = 100) -> dict[str, Any]:
        page = self.chat_db.call_records_page(offset=offset, limit=limit)
        return {
            "items": list(page.get("records") or []),
            "total": int(page.get("total") or 0),
            "has_more": bool(page.get("has_more")),
            "read_only": True,
        }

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
        return self.chat.cached_tts_path(message_id)

    # ------------------------------------------------------------------ 归档
    def _invalidate_previews(self) -> None:
        self._preview_generation += 1
        self._previews.clear()

    def _prune_previews(self, now_monotonic: float | None = None) -> None:
        now = time.monotonic() if now_monotonic is None else now_monotonic
        expired = [
            preview_id
            for preview_id, entry in self._previews.items()
            if now - float(entry.get("created_monotonic", now)) > self.PREVIEW_TTL_SECONDS
        ]
        for preview_id in expired:
            self._previews.pop(preview_id, None)
        while len(self._previews) > self.PREVIEW_LIMIT:
            oldest = min(
                self._previews.items(),
                key=lambda pair: float(pair[1].get("created_monotonic", 0.0)),
            )
            self._previews.pop(oldest[0], None)

    def _get_preview(self, preview_id: str) -> dict[str, Any] | None:
        self._prune_previews()
        entry = self._previews.get(preview_id)
        if entry is None:
            return None
        if (
            entry.get("generation") != self._preview_generation
            or entry.get("profile_version") != self.profile.version
        ):
            self._previews.pop(preview_id, None)
            return None
        return entry

    async def preview_archive(self, kind: str, path: str) -> dict[str, Any]:
        permit = self._admit_operation()
        try:
            preview_generation = self._preview_generation
            profile_version = self.profile.version
            if kind == "upstream":
                if not self.chat_db.import_available() or self.chat_db.has_personal_data():
                    raise ArchiveError("当前档案已有个人交互或已导入/恢复过档案，不能再次导入原项目数据")
                loaded = await run_settled(inspect_upstream_v2, Path(path))
            elif kind == "lite":
                loaded = await run_settled(inspect_lite_backup, Path(path))
            else:
                raise ArchiveError("未知的导入类型")
            if (
                preview_generation != self._preview_generation
                or profile_version != self.profile.version
                or self._shutdown_task is not None
                or self._lifecycle.sealed
            ):
                raise ArchiveError("预览已失效，请重新选择归档并预览")
            preview_id = f"pv-{uuid.uuid4().hex}"
            created_monotonic = time.monotonic()
            self._previews[preview_id] = {
                "kind": kind,
                "path": str(path),
                "manifest": copy.deepcopy(loaded.get("manifest") or {}),
                "counts": dict(loaded.get("counts") or {}),
                "profile_version": profile_version,
                "generation": preview_generation,
                "created": time.time(),
                "created_monotonic": created_monotonic,
            }
            self._prune_previews(created_monotonic)
            return {
                "preview_id": preview_id,
                "kind": kind,
                "path": str(path),
                "counts": dict(loaded.get("counts") or {}),
                "warnings": list(loaded.get("warnings") or []),
                "media_missing": loaded.get("media_missing", 0),
                "exported_at": (loaded.get("data") or {}).get("exported_at")
                or (loaded.get("manifest") or {}).get("created_at"),
                "scope": (loaded.get("data") or {}).get("scope") or (loaded.get("manifest") or {}).get("scope"),
            }
        finally:
            permit.release()

    async def _prepare_archive_work(self, action: str) -> None:
        chat = self.chat
        await self._await_task_settled(chat.settle_background_writes())
        if chat.has_unfinished_work():
            raise CoreError(f"当前有未完成的聊天处理，请稍后再{action}")
        await self._lifecycle.drain()
        await self._await_task_settled(chat.cancel_background_maintenance())
        await self._await_task_settled(chat.settle_background_writes())
        if chat.has_unfinished_work():
            raise CoreError(f"当前有未完成的聊天处理，请稍后再{action}")

    @staticmethod
    def _discard_snapshot(snapshot: dict[str, Any] | None) -> None:
        if not snapshot:
            return
        tmp_dir = snapshot.get("tmp_dir")
        if tmp_dir:
            shutil.rmtree(tmp_dir, ignore_errors=True)

    def _seal_gate(self, reason: str) -> None:
        message = (
            f"{reason}；当前进程已锁定写入，请重启程序或手动恢复档案标记：{self.paths.current_file}"
        )
        self._lifecycle.seal(message)
        log.error("核心进入密封状态：%s", message)

    async def _discard_candidate(self, candidate: ProfileServices | None) -> None:
        if candidate is None:
            return
        try:
            await settle_future_ignoring_cancel(
                asyncio.ensure_future(candidate.chat.shutdown())
            )
        except BaseException:  # noqa: BLE001
            pass
        try:
            await self._close_services(candidate)
        except asyncio.CancelledError:
            pass
        except Exception as exc:  # noqa: BLE001
            log.warning("清理候选档案服务失败：%s", type(exc).__name__)

    async def _recover_old_profile(
        self, old_profile: ProfilePaths, old_services: ProfileServices | None
    ) -> None:
        if old_services is not None:
            try:
                await self._close_services(old_services)
            except asyncio.CancelledError:
                pass
            except Exception:  # noqa: BLE001
                pass
        try:
            fresh = self._build_services(old_profile)
        except BaseException as exc:
            self._seal_gate(f"回滚旧档案服务装配失败（{type(exc).__name__}）")
            raise CoreError(self._lifecycle.sealed_message) from exc
        self._install_services(fresh)
        self._last_date = beijing_date_str()
        try:
            await self._apply_chat_window_state(fresh.chat, self._window_state)
            await fresh.chat.start()
        except BaseException as exc:
            self._seal_gate(f"回滚旧档案聊天启动失败（{type(exc).__name__}）")
            raise CoreError(self._lifecycle.sealed_message) from exc

    async def _post_commit_finish(
        self, old_services: ProfileServices | None, new_services: ProfileServices, new_version: str
    ) -> None:
        if old_services is not None and old_services is not new_services:
            try:
                await self._close_services(old_services)
            except asyncio.CancelledError:
                pass
            except BaseException as exc:  # noqa: BLE001
                log.warning("关闭旧档案资源失败：%s", type(exc).__name__)
        try:
            await self._apply_chat_window_state(new_services.chat, self._window_state)
            await new_services.chat.start()
        except BaseException as exc:  # noqa: BLE001
            log.warning("启动新档案聊天失败：%s", type(exc).__name__)
        for event_type, payload in (
            ("profile.changed", {"version": new_version}),
            ("moments.updated", {"reason": "profile_changed"}),
        ):
            try:
                await self.events.emit(event_type, **payload)
            except BaseException as exc:  # noqa: BLE001
                log.warning("档案切换通知失败（%s）：%s", event_type, type(exc).__name__)

    async def _switch_profile(self, new_version: str) -> None:
        if self._lifecycle.sealed:
            raise CoreError(self._lifecycle.sealed_message)
        old_services = self._services
        old_profile = self.profile
        old_version = old_profile.version
        old_chat = old_services.chat if old_services is not None else self.chat
        # 1) 先独立装配候选；失败时旧图原样保留
        try:
            candidate = self._build_services(self.paths.profile(new_version))
        except BaseException:
            raise
        old_stopped = False
        try:
            # 2) 排空旧工作，不关闭旧资源以便标记失败时恢复
            await self._cancel_live_index()
            old_stopped = True
            await self._await_task_settled(old_chat.shutdown())
            await self._await_task_settled(old_chat.settle_background_writes())
            if old_services is not None:
                await self._await_task_settled(old_services.memory.settle_workers())
        except BaseException:
            await self._discard_candidate(candidate)
            if old_stopped:
                await self._recover_old_profile(old_profile, old_services)
            raise
        # 3) 短非等待提交：标记 + 安装候选图
        try:
            self.paths.switch_current(new_version)
        except BaseException as switch_exc:
            marker_new = self.paths.active_version() == new_version
            if marker_new:
                try:
                    self.paths.switch_current(old_version)
                except BaseException as restore_exc:
                    await self._discard_candidate(candidate)
                    self._seal_gate(
                        f"档案标记已切到新版本但恢复旧标记失败（{type(restore_exc).__name__}）"
                    )
                    raise CoreError(self._lifecycle.sealed_message) from switch_exc
            await self._discard_candidate(candidate)
            if old_stopped:
                await self._recover_old_profile(old_profile, old_services)
            raise
        self._install_services(candidate)
        self._invalidate_previews()
        self._last_date = beijing_date_str()
        # 4) 提交后清理与通知独立结算，取消/异常都不回滚已提交身份
        post_task = asyncio.create_task(
            self._post_commit_finish(old_services, candidate, new_version),
            name="core-profile-post-commit",
        )
        self._post_commit_tasks.add(post_task)
        post_task.add_done_callback(self._post_commit_tasks.discard)
        try:
            await asyncio.shield(post_task)
        except BaseException:  # noqa: BLE001
            pass

    async def _commit_archive_profile(self, *, kind: str, loaded: dict[str, Any], writer) -> dict[str, Any]:
        new_version = self.paths.new_version()
        new_profile = self.paths.profile(new_version)
        try:
            writer_result = await run_settled(writer, new_profile)
            result: dict[str, Any] = {
                "committed": True,
                "kind": kind,
                "profile_version": new_version,
                "counts": loaded["counts"],
            }
            if isinstance(writer_result, dict):
                writer_counts = writer_result.get("counts")
                if isinstance(writer_counts, dict):
                    result["counts"] = writer_counts
                for key, value in writer_result.items():
                    if key in {"settings", "counts", "profile_version", "kind", "committed"}:
                        continue
                    result[key] = value
                # 写入器返回的 profile_version 与实际安装的目录版本必须一致
                reported_version = writer_result.get("profile_version")
                if reported_version is not None and reported_version != new_version:
                    raise ArchiveError("归档写入结果与目标档案版本不一致")
            await self._switch_profile(new_version)
            return result
        except BaseException:
            if self.paths.active_version() != new_version:
                shutil.rmtree(new_profile.directory, ignore_errors=True)
            raise

    async def commit_archive(
        self, preview_id: str, *, mode: str = "merge", confirm_replace: bool = False
    ) -> dict[str, Any]:
        preview = self._get_preview(preview_id)
        if preview is None:
            raise ArchiveError("预览已失效，请重新选择归档并预览")
        self._require_not_paused()
        async with self._lifecycle.archive_session():
            preview = self._get_preview(preview_id)
            if preview is None:
                raise ArchiveError("预览已失效，请重新选择归档并预览")
            kind = preview["kind"]
            action = {"upstream": "导入", "lite": "恢复"}.get(kind, "操作")
            await self._prepare_archive_work(action)
            if self._get_preview(preview_id) is not preview:
                raise ArchiveError("预览已失效，请重新选择归档并预览")
            if kind == "upstream":
                if not self.chat_db.import_available() or self.chat_db.has_personal_data():
                    raise ArchiveError("当前档案已有个人交互或已导入/恢复过档案，不能再次导入原项目数据")
                loaded = await run_settled(inspect_upstream_v2, Path(preview["path"]))
                if loaded["counts"] != preview["counts"] or loaded["manifest"] != preview["manifest"]:
                    raise ArchiveError("归档内容在预览后发生变化，请重新预览")
                if self._get_preview(preview_id) is not preview:
                    raise ArchiveError("预览已失效，请重新选择归档并预览")
                base_settings = self.settings_store.data
                result = await self._commit_archive_profile(
                    kind="upstream",
                    loaded=loaded,
                    writer=lambda profile: import_upstream_into_profile(
                        loaded, profile, base_settings=base_settings
                    ),
                )
                return {**result, "warnings": loaded.get("warnings", [])}
            if kind == "lite":
                if not confirm_replace:
                    raise ArchiveError("恢复 Lite 备份会替换当前整档，需要明确确认")
                loaded = await run_settled(inspect_lite_backup, Path(preview["path"]))
                if loaded["manifest"] != preview["manifest"] or loaded.get("counts") != preview["counts"]:
                    raise ArchiveError("备份内容在预览后发生变化，请重新预览")
                if self._get_preview(preview_id) is not preview:
                    raise ArchiveError("预览已失效，请重新选择归档并预览")
                return await self._commit_archive_profile(
                    kind="lite",
                    loaded=loaded,
                    writer=lambda profile: restore_lite_backup_into_profile(loaded, profile),
                )
            raise ArchiveError("未知的归档类型")

    @staticmethod
    def _canonical_target(target: Path) -> str:
        try:
            resolved = target.expanduser().resolve(strict=False)
        except OSError:
            resolved = target.expanduser().absolute()
        return os.path.normcase(str(resolved))

    async def _package_backup(self, snapshot: dict[str, Any], target: Path) -> Path:
        return await run_settled(package_lite_backup, snapshot, target)

    async def backup(self, target_path: str) -> dict[str, Any]:
        self._require_not_paused()
        target = Path(target_path)
        key = self._canonical_target(target)
        if key in self._backup_targets:
            raise CoreError("该目标正在执行备份，请稍后再试")
        self._backup_targets.add(key)
        snapshot: dict[str, Any] | None = None
        package_task: asyncio.Task | None = None
        try:
            async with self._lifecycle.archive_session():
                await self._prepare_archive_work("备份")
                snapshot = await run_settled(
                    snapshot_lite_backup, self.profile, on_cancel_result=self._discard_snapshot
                )
            package_task = asyncio.create_task(
                self._package_backup(snapshot, target), name="core-backup-package"
            )
            self._packaging_tasks[package_task] = snapshot

            def _pack_done(task: asyncio.Task, snap: dict[str, Any] = snapshot) -> None:
                self._packaging_tasks.pop(task, None)
                self._discard_snapshot(snap)
                if not task.cancelled():
                    try:
                        task.exception()
                    except Exception:  # noqa: BLE001
                        pass

            package_task.add_done_callback(_pack_done)
            try:
                path = await asyncio.shield(package_task)
            except asyncio.CancelledError:
                package_task.cancel()
                await settle_future_ignoring_cancel(package_task)
                raise
            return {"path": str(path)}
        finally:
            if snapshot is not None and (package_task is None or package_task.done()):
                self._discard_snapshot(snapshot)
            self._backup_targets.discard(key)

    def close_previews(self) -> None:
        self._invalidate_previews()


def local_time(value: Any) -> str:
    from agentluo_lite.infrastructure.timeutil import local_iso

    return local_iso(value)
