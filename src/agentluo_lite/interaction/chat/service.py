"""本地单会话聊天协调器：同批等待、逐段交付、真实播放终态放行、可打断边界与退出规则。"""

from __future__ import annotations

import asyncio
import json
import logging
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

from agentluo_lite.infrastructure.events import EventBus
from agentluo_lite.infrastructure.lifecycle import run_settled
from agentluo_lite.character.memory.maintenance import MaintenanceService
from agentluo_lite.character.memory.service import MemoryService
from agentluo_lite.infrastructure.models.client import ModelClient, ModelError, ModelNotReady
from agentluo_lite.infrastructure.platform.paths import ProfilePaths
from agentluo_lite.character.cognition.prompts import PromptLibrary, ReplyDraft
from agentluo_lite.character.cognition.reply_text import SingingCue, SingingSegment, StreamingReplyParser, ToneMapper, build_sound_content
from agentluo_lite.infrastructure.models.config import ModelConfigService, build_preference_context
from agentluo_lite.character.skills.singing import SingingSelection, SingingService
from agentluo_lite.infrastructure.storage.chat_db import ChatDB
from agentluo_lite.infrastructure.storage.media import MediaError, MediaStore
from agentluo_lite.infrastructure.textutil import row_meta
from agentluo_lite.infrastructure.timeutil import beijing_now, local_iso, now_iso
from agentluo_lite.interaction.touch import TouchService

log = logging.getLogger(__name__)

WAIT_AFTER_INPUT = 1.0
WAIT_AFTER_TYPING = 10.0
MAX_PICKER_WAIT = 60.0
PROACTIVE_IDLE = 30.0
PROACTIVE_HALF_LIFE = 60.0
PROACTIVE_THRESHOLD = 0.5


@dataclass
class ActiveRound:
    round_id: str
    inputs: list[dict[str, Any]]
    proactive: bool = False
    queue: asyncio.Queue = field(default_factory=lambda: asyncio.Queue(maxsize=32))
    generation_task: asyncio.Task | None = None
    delivery_task: asyncio.Task | None = None
    first_delivered: bool = False
    cancelled: bool = False
    sound_stopped: bool = False
    generation_error: str | None = None
    selection: SingingSelection | None = None
    singing_segment: SingingSegment | None = None
    segment_index: int = 0
    synth_task: asyncio.Task | None = None
    play_future: asyncio.Future | None = None
    current_play_id: str | None = None
    finished: bool = False
    settlement_task: asyncio.Task | None = None


class ChatService:
    def __init__(
        self,
        *,
        profile: ProfilePaths,
        cache_dir: Path,
        db: ChatDB,
        memory: MemoryService,
        maintenance: MaintenanceService,
        config: ModelConfigService,
        client: ModelClient,
        prompts: PromptLibrary,
        media: MediaStore,
        singing: SingingService,
        touch: TouchService,
        events: EventBus,
        tts_reference_loader: Callable[[str], tuple[bytes, str, str]] | None = None,
        clock: Callable[[], float] | None = None,
        pause_guard: Callable[[], bool] | None = None,
    ) -> None:
        self.profile = profile
        self.db = db
        self.memory = memory
        self.maintenance = maintenance
        self.config = config
        self.client = client
        self.prompts = prompts
        self.media = media
        self.singing = singing
        self.touch_service = touch
        self.events = events
        self.tts_reference_loader = tts_reference_loader
        self._pause_guard = pause_guard or (lambda: False)
        self.tts_cache_dir = Path(cache_dir) / "tts"
        self.tts_cache_dir.mkdir(parents=True, exist_ok=True)
        self._clock = clock or time.monotonic
        self.tone_mapper = ToneMapper(prompts.tone_mapping)
        self._expression_map = self._load_expression_map()
        self._wake = asyncio.Event()
        self._driver_task: asyncio.Task | None = None
        self._maintenance_tasks: set[asyncio.Task] = set()
        self._finalizer_tasks: set[asyncio.Task] = set()
        self._retired_tasks: set[asyncio.Task] = set()
        self._cancelled_tasks: set[asyncio.Task] = set()
        self._admission_lock = asyncio.Lock()
        self._shutdown_task: asyncio.Task | None = None
        self._shutdown_complete = False
        self._pending: list[dict[str, Any]] = []
        self._image_tasks: dict[str, asyncio.Task] = {}
        self._current: ActiveRound | None = None
        self._last_input_at: float | None = None
        self._last_typing_at: float | None = None
        self._typing_active = False
        self._picker_open = False
        self._picker_opened_at: float | None = None
        self._tray = False
        self._exiting = False
        # proactive
        self._proactive_opportunity = False
        self._proactive_idle_since: float | None = None
        self._started = False

    def _load_expression_map(self) -> dict[str, str]:
        path = self.prompts.assets_dir / "live2d" / "interface_config.json"
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            return dict(data.get("expression_projection") or {})
        except (OSError, ValueError):
            return {"微笑脸": "normal", "生气脸": "angry", "呆呆脸": "dumb", "害怕脸": "fear", "难过脸": "sad", "温柔脸": "ease", "喜欢脸": "like", "卖萌": "moemoe", "唱歌": "sing"}

    # ------------------------------------------------------------------ 生命周期
    async def start(self) -> None:
        if self._started:
            return
        self._started = True
        self._driver_task = asyncio.create_task(self._driver(), name="chat-driver")

    def _cancel_once(self, task: asyncio.Task | None) -> None:
        """同一 owned 任务只发起一次取消，避免多次取消打断其 finally 清理。"""
        if task is None or task.done() or task in self._cancelled_tasks:
            return
        self._cancelled_tasks.add(task)
        task.add_done_callback(self._cancelled_tasks.discard)
        task.cancel()

    async def _cancel_and_await(self, tasks: list[asyncio.Task | None]) -> None:
        """取消（若尚未取消）并等待本服务拥有的任务；跳过当前任务避免自等待。"""
        current = asyncio.current_task()
        owned = [task for task in tasks if task is not None and task is not current and not task.done()]
        for task in owned:
            self._cancel_once(task)
        if owned:
            await asyncio.gather(*owned, return_exceptions=True)

    @staticmethod
    async def _wait_task(task: asyncio.Task, *, propagate_error: bool = False) -> None:
        """等待任务真正结束；外部取消不取消该任务，结算后再抛出。"""
        interrupted = False
        failure: BaseException | None = None
        while not task.done():
            try:
                await asyncio.shield(task)
            except asyncio.CancelledError:
                if task.done():
                    break
                interrupted = True
            except BaseException as exc:  # noqa: BLE001
                failure = exc
                if task.done():
                    break
        if task.done() and not task.cancelled():
            try:
                exc = task.exception()
            except BaseException as err:  # noqa: BLE001
                exc = err
            if exc is not None:
                failure = exc
        if interrupted:
            raise asyncio.CancelledError
        if propagate_error and failure is not None:
            raise failure

    def _is_owned_task(self, task: asyncio.Task | None) -> bool:
        if task is None:
            return False
        if task is self._driver_task:
            return True
        if task in self._finalizer_tasks or task in self._retired_tasks or task in self._maintenance_tasks:
            return True
        if task in self._image_tasks.values():
            return True
        rt = self._current
        return rt is not None and task in {
            rt.generation_task,
            rt.delivery_task,
            rt.synth_task,
            rt.settlement_task,
        }

    def begin_shutdown(self) -> None:
        """同步静默：立即阻断新请求/交付/生成，只取消远端任务，不取消本地收尾写入。"""
        if self._exiting:
            return
        self._exiting = True
        self._wake.set()
        for task in list(self._maintenance_tasks):
            self._cancel_once(task)
        for task in list(self._image_tasks.values()):
            self._cancel_once(task)
        rt = self._current
        if rt is not None:
            rt.cancelled = True
            self._stop_sound(rt)
            for task in (rt.generation_task, rt.synth_task, rt.delivery_task):
                self._cancel_once(task)
                # 结算收尾可能先清空 _current；这些已取消的远端任务仍归 shutdown 等待
                self._track_retired_task(task)

    def has_unfinished_work(self) -> bool:
        """当前轮次、待处理输入、图片理解、本地收尾写入或退役任务尚未结算。"""
        if self._current is not None or self._pending:
            return True
        if any(not task.done() for task in self._image_tasks.values()):
            return True
        if any(not task.done() for task in self._finalizer_tasks):
            return True
        return any(not task.done() for task in self._retired_tasks)

    async def settle_background_writes(self) -> None:
        """只等待本地收尾写入完成，不等待仍活动的生成或播放。"""
        current = asyncio.current_task()
        interrupted = False
        while True:
            pending = [task for task in self._finalizer_tasks if task is not current and not task.done()]
            if not pending:
                break
            for task in pending:
                try:
                    await self._wait_task(task)
                except asyncio.CancelledError:
                    interrupted = True
        if interrupted:
            raise asyncio.CancelledError

    def _schedule_settlement(self, rt: ActiveRound, *, cancelled: bool) -> asyncio.Task | None:
        if rt.settlement_task is not None:
            return rt.settlement_task
        if rt.finished:
            return None
        coro = self._finalize_cancelled(rt) if cancelled else self._finalize_round(rt)
        task = asyncio.create_task(coro, name=f"chat-settle-{rt.round_id[:8]}")
        rt.settlement_task = task
        self._finalizer_tasks.add(task)

        def _done(finished: asyncio.Task) -> None:
            self._finalizer_tasks.discard(finished)
            if not finished.cancelled():
                finished.exception()

        task.add_done_callback(_done)
        return task

    def _track_retired_task(self, task: asyncio.Task | None) -> None:
        if task is None or task.done() or task in self._retired_tasks:
            return
        self._retired_tasks.add(task)

        def _done(finished: asyncio.Task) -> None:
            self._retired_tasks.discard(finished)
            if not finished.cancelled():
                finished.exception()

        task.add_done_callback(_done)

    async def _shutdown_impl(self) -> None:
        try:
            self.begin_shutdown()
            await self._cancel_and_await(list(self._maintenance_tasks))
            rt = self._current
            if rt is not None:
                # 只取消生成/播放任务；已开始的本地收尾由独立任务完整执行。
                await self._cancel_and_await([rt.generation_task, rt.delivery_task, rt.synth_task])
                settlement = rt.settlement_task
                if settlement is None and not rt.finished:
                    await self._finalize_exit_round(rt)
                elif settlement is not None:
                    await self._wait_task(settlement)
                if self._current is rt and rt.finished:
                    self._current = None
            # 待处理但未消费的用户消息：标记未答复
            for item in list(self._pending):
                self._mark_unanswered(item["id"])
            self._pending.clear()
            await self._cancel_and_await(list(self._image_tasks.values()))
            self._image_tasks.clear()
            driver = self._driver_task
            await self._cancel_and_await([driver])
            self._driver_task = None
            for task in list(self._retired_tasks):
                await self._wait_task(task)
            await self.settle_background_writes()
        finally:
            self._shutdown_complete = True

    async def shutdown(self) -> None:
        current = asyncio.current_task()
        if current is self._shutdown_task:
            return
        if current is not None and self._is_owned_task(current):
            self.begin_shutdown()
            return
        if self._shutdown_complete:
            return
        task = self._shutdown_task
        if task is None:
            self.begin_shutdown()
            task = asyncio.create_task(self._shutdown_impl(), name="chat-shutdown")
            self._shutdown_task = task
        await self._wait_task(task, propagate_error=True)

    # ------------------------------------------------------------------ 对外命令
    async def send_text(self, text: str) -> dict[str, Any]:
        if self._exiting:
            raise RuntimeError("程序正在退出")
        content = (text or "").strip()
        if not content:
            raise ValueError("消息内容不能为空")
        if len(content) > 8000:
            raise ValueError("消息过长")
        async with self._admission_lock:
            if self._exiting:
                raise RuntimeError("程序正在退出")
            message_id = str(uuid.uuid4())
            ts = now_iso()
            row = self.db.add_message(
                id=message_id, role="user", kind="text", content=content, model_content=content,
                status="displayed", created_at=ts,
            )
            await self._accept_input(row)
            return {"message_id": message_id, "seq": row["seq"]}

    async def send_image(self, path: str, original_name: str | None = None) -> dict[str, Any]:
        if self._exiting:
            raise RuntimeError("程序正在退出")
        source = Path(path)
        if not source.is_file():
            raise MediaError("选择的图片文件不存在")
        media = self.media
        display_name = original_name or source.name
        async with self._admission_lock:
            if self._exiting:
                raise RuntimeError("程序正在退出")
            data = await run_settled(source.read_bytes)
            if self._exiting:
                raise RuntimeError("程序正在退出")
            if self._pause_guard():
                raise RuntimeError("正在备份或恢复档案，请稍候再试")
            record = await run_settled(
                media.save_image_original,
                data,
                display_name,
                on_cancel_result=lambda saved: media.delete(saved["id"]),
            )
            record_id = str(record["id"])
            accepted = False
            try:
                if self._exiting:
                    raise RuntimeError("程序正在退出")
                if self._pause_guard():
                    raise RuntimeError("正在备份或恢复档案，请稍候再试")
                message_id = str(uuid.uuid4())
                ts = now_iso()
                row = self.db.add_message(
                    id=message_id, role="user", kind="image", content="[图片]", model_content="",
                    media_id=record_id, status="displayed", created_at=ts,
                    meta_json=json.dumps({"image_status": "pending"}, ensure_ascii=False),
                )
                accepted = True
                await self._accept_input(row, start_image=True)
                return {"message_id": message_id, "seq": row["seq"], "media_id": record_id}
            finally:
                if not accepted:
                    media.delete(record_id)

    async def _accept_input(self, row: dict[str, Any], *, start_image: bool = False) -> None:
        now = self._clock()
        self._last_input_at = now
        self._typing_active = False
        self._picker_open = False
        self._picker_opened_at = None
        self._proactive_opportunity = True
        self._proactive_idle_since = None
        self._pending.append(row)
        if start_image:
            task = asyncio.create_task(self._describe_image(row["id"], str(row["media_id"])))
            self._image_tasks[row["id"]] = task
            task.add_done_callback(lambda _t, mid=row["id"]: self._image_task_done(mid))
        try:
            await self._emit("message.accepted", message=self.message_view(row))
        finally:
            if self._current is not None and not self._current.first_delivered:
                self._interrupt_pre_delivery(self._current)
            self._wake.set()

    def _image_task_done(self, message_id: str) -> None:
        self._image_tasks.pop(message_id, None)
        self._wake.set()

    async def _describe_image(self, message_id: str, media_id: str) -> None:
        if self._exiting:
            return
        row = self.db.get_message(message_id)
        if row is None or self._exiting:
            return
        media = self.media
        if not self.config.endpoint("image").ready:
            self._set_image_result(message_id, None, "未配置图片理解模型")
            return
        try:
            data_url = await run_settled(media.image_data_url_for_model, media_id)
            if self._exiting:
                return
            prompt = self.prompts.template_text("vision_interaction_prompt")
            description = (await self.client.describe_image(prompt, data_url, timeout=120.0)).strip()
            if self._exiting:
                return
            if not description:
                raise ModelError("图片理解返回空内容")
            self._set_image_result(message_id, description[:4000], None)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001
            if self._exiting:
                return
            log.info("图片理解失败：%s", type(exc).__name__)
            self._set_image_result(message_id, None, "图片理解失败")

    def _set_image_result(self, message_id: str, description: str | None, error: str | None) -> None:
        row = self.db.get_message(message_id)
        if row is None:
            return
        meta = dict(row_meta(row))
        meta["image_status"] = "described" if description else "failed"
        if description:
            meta["image_description"] = description
        if error:
            meta["image_error"] = error
        model_content = f"[一张图片]:{description}" if description else ""
        self.db.update_message(message_id, model_content=model_content, meta_json=json.dumps(meta, ensure_ascii=False))
        updated = self.db.get_message(message_id)
        if updated is not None:
            self._emit_nowait("message.updated", message=self.message_view(updated))
        self._wake.set()

    async def input_state(self, state: str) -> dict[str, Any]:
        now = self._clock()
        if state == "typing":
            self._typing_active = True
            self._last_typing_at = now
            if self._current is not None and not self._current.first_delivered:
                self._interrupt_pre_delivery(self._current)
        elif state == "picker_open":
            self._picker_open = True
            self._picker_opened_at = now
            self._typing_active = False
            if self._current is not None and not self._current.first_delivered:
                self._interrupt_pre_delivery(self._current)
        elif state == "picker_cancel":
            self._picker_open = False
            self._picker_opened_at = None
        self._wake.set()
        return {"ok": True}

    async def stop_playback(self) -> dict[str, Any]:
        if self._current is not None:
            self._stop_sound(self._current)
        return {"ok": True}

    async def playback_ended(self, play_id: str, status: str) -> None:
        rt = self._current
        if rt is None or rt.current_play_id != play_id or rt.play_future is None or rt.play_future.done():
            return
        rt.play_future.set_result(status if status in {"completed", "stopped", "failed"} else "failed")

    async def set_window_state(self, state: str) -> None:
        self._tray = state == "tray"
        if self._tray and self._current is not None:
            self._stop_sound(self._current)
        self._wake.set()

    async def touch(self, area: str) -> dict[str, Any]:
        reaction = self.touch_service.react(area)
        await self._emit("avatar.expression", expression=reaction["expression"], expression_id=reaction["expression"])
        audio_busy = self._current is not None and self._current.current_play_id is not None
        sound = not self._tray and not audio_busy and not self._exiting and bool(reaction["audio_path"])
        if sound:
            play_id = str(uuid.uuid4())
            await self._emit(
                "play", play_id=play_id, message_id=None, kind="touch", audio_path=reaction["audio_path"],
                duration_ms=0, lines=[], expression=reaction["expression"],
            )
        return {"ok": True, "area": area, "expression": reaction["expression"], "sound": sound}

    def set_proactive_enabled(self, enabled: bool) -> None:
        if not enabled:
            self._proactive_opportunity = False
            self._proactive_idle_since = None
        self._wake.set()

    # ------------------------------------------------------------------ 视图
    def cached_tts_path(self, message_id: str) -> str:
        # 归档中的消息编号来自外部，不能解释为相对路径。
        if not message_id or Path(message_id).name != message_id or ":" in message_id:
            return ""
        for fmt in ("wav", "mp3", "pcm"):
            path = self.tts_cache_dir / f"{message_id}.{fmt}"
            if path.is_file() and path.stat().st_size:
                return str(path)
        return ""

    def message_view(self, row: dict[str, Any]) -> dict[str, Any]:
        meta = row_meta(row)
        media = self.media.view(row["media_id"]) if row.get("media_id") else None
        return {
            "id": row["id"],
            "seq": row["seq"],
            "role": row["role"],
            "kind": row["kind"],
            "content": row["content"],
            "media": media,
            "replay_path": self.cached_tts_path(row["id"]) if row["role"] == "assistant" and row["kind"] == "text" else "",
            "media_id": row.get("media_id"),
            "round_id": row.get("round_id"),
            "segment_index": row.get("segment_index"),
            "tone": row.get("tone"),
            "expression": row.get("expression"),
            "expression_id": self._expression_map.get(str(row.get("expression") or ""), "normal") if row.get("role") == "assistant" else None,
            "status": row.get("status"),
            "read_only": bool(row.get("read_only")),
            "meta": meta,
            "created_at": row["created_at"],
            "local_time": local_iso(row["created_at"]),
        }

    def history_page(self, *, before_seq: int | None = None, limit: int = 60) -> dict[str, Any]:
        limit = max(1, min(int(limit), 200))
        rows = self.db.list_messages(limit=limit + 1, before_seq=before_seq)
        has_more = len(rows) > limit
        rows = rows[-limit:]
        return {"messages": [self.message_view(r) for r in rows], "has_more": has_more}

    # ------------------------------------------------------------------ 驱动循环
    def _deadline(self) -> float | None:
        if not self._pending:
            return None
        candidates: list[float] = []
        if self._last_input_at is not None:
            candidates.append(self._last_input_at + WAIT_AFTER_INPUT)
        if self._typing_active and self._last_typing_at is not None:
            candidates.append(self._last_typing_at + WAIT_AFTER_TYPING)
        if self._picker_open and self._picker_opened_at is not None:
            candidates.append(self._picker_opened_at + MAX_PICKER_WAIT)
        return max(candidates) if candidates else None

    def _next_timeout(self) -> float:
        now = self._clock()
        if self._pause_guard():
            return 0.2
        timeouts: list[float] = []
        deadline = self._deadline()
        if deadline is not None:
            timeouts.append(max(0.0, deadline - now))
        if self._can_proactive():
            if self._proactive_idle_since is not None:
                elapsed = now - self._proactive_idle_since
                if elapsed < PROACTIVE_IDLE:
                    timeouts.append(PROACTIVE_IDLE - elapsed)
                else:
                    heat = 0.5 ** ((elapsed - PROACTIVE_IDLE) / PROACTIVE_HALF_LIFE)
                    if heat > PROACTIVE_THRESHOLD:
                        # 何时衰减到阈值
                        remain = PROACTIVE_HALF_LIFE * (math_log2(heat / PROACTIVE_THRESHOLD))
                        timeouts.append(max(0.05, remain))
                    else:
                        timeouts.append(0.0)
        return min(timeouts) if timeouts else 1.0

    def _can_proactive(self) -> bool:
        return (
            not self._exiting
            and self._current is None
            and not self._pending
            and self._proactive_opportunity
            and self.config.proactive_enabled()
        )

    async def _driver(self) -> None:
        while not self._exiting:
            try:
                self._tick()
                timeout = min(max(self._next_timeout(), 0.02), 1.0)
                try:
                    await asyncio.wait_for(self._wake.wait(), timeout=timeout)
                except asyncio.TimeoutError:
                    pass
                self._wake.clear()
            except asyncio.CancelledError:
                break
            except Exception:  # noqa: BLE001
                log.exception("聊天驱动循环异常")
                await asyncio.sleep(0.2)

    def _tick(self) -> None:
        if self._exiting or self._pause_guard():
            return
        now = self._clock()
        if self._current is not None and self._current.finished:
            self._current = None
        if self._current is None and self._pending:
            deadline = self._deadline()
            ready = deadline is None or now >= deadline
            pending_ids = {item["id"] for item in self._pending}
            if ready and not any(mid in self._image_tasks for mid in pending_ids):
                self._start_round()
                return
        if self._current is None and not self._pending:
            if self._can_proactive():
                if self._proactive_idle_since is None:
                    self._proactive_idle_since = now
                elapsed = now - self._proactive_idle_since
                if elapsed >= PROACTIVE_IDLE:
                    heat = 0.5 ** ((elapsed - PROACTIVE_IDLE) / PROACTIVE_HALF_LIFE)
                    if heat <= PROACTIVE_THRESHOLD:
                        self._proactive_opportunity = False
                        self._proactive_idle_since = None
                        self._start_round(proactive=True)
            else:
                self._proactive_idle_since = None

    # ------------------------------------------------------------------ 轮次启动
    def _start_round(self, *, proactive: bool = False) -> None:
        if self._current is not None:
            return
        inputs: list[dict[str, Any]] = []
        if not proactive:
            # 取数据库最新行：图片理解任务会更新模型描述与失败状态，不能用接纳时的旧快照
            raw_inputs = list(self._pending)
            self._pending.clear()
            for item in raw_inputs:
                fresh = self.db.get_message(item["id"])
                inputs.append(fresh if fresh is not None else item)
        if not proactive:
            valid = False
            for item in inputs:
                if item["kind"] == "text" and str(item.get("content") or "").strip():
                    valid = True
                elif item["kind"] == "image":
                    meta = row_meta(item)
                    if meta.get("image_status") == "described":
                        valid = True
            if not valid:
                # 只有失败图片 / 无有效内容：结束本批，不生成虚构回复
                for item in inputs:
                    self._mark_batch_no_reply(item["id"])
                self._last_input_at = None
                self._wake.set()
                return
        round_id = str(uuid.uuid4())
        self.db.create_round(round_id, {"proactive": proactive})
        if not proactive:
            for item in inputs:
                self.db.update_message(item["id"], round_id=round_id)
                item["round_id"] = round_id
        rt = ActiveRound(round_id=round_id, inputs=inputs, proactive=proactive)
        self._current = rt
        self._emit_nowait("chat.state", state="thinking", round_id=round_id)
        rt.generation_task = asyncio.create_task(self._generate_round(rt), name=f"chat-gen-{round_id[:8]}")
        rt.delivery_task = asyncio.create_task(self._deliver_round(rt), name=f"chat-deliver-{round_id[:8]}")
        self._last_input_at = None
        self._typing_active = False

    def _interrupt_pre_delivery(self, rt: ActiveRound) -> None:
        if rt.first_delivered or rt.cancelled or rt.finished:
            return
        rt.cancelled = True
        for task in (rt.generation_task, rt.delivery_task, rt.synth_task):
            self._cancel_once(task)
            self._track_retired_task(task)
        if rt.inputs:
            returned = []
            for item in rt.inputs:
                self.db.update_message(item["id"], round_id=None)
                item = dict(item)
                item["round_id"] = None
                returned.append(item)
            existing_ids = {p["id"] for p in self._pending}
            self._pending = [r for r in returned if r["id"] not in existing_ids] + self._pending
        self._current = None
        self._emit_nowait("chat.state", state="idle", round_id=rt.round_id)
        self._schedule_settlement(rt, cancelled=True)
        self._wake.set()

    async def _finalize_cancelled(self, rt: ActiveRound) -> None:
        if rt.finished:
            return
        try:
            try:
                self.db.finalize_round(rt.round_id, "cancelled")
                self.db.execute("UPDATE rounds SET memory_state='none' WHERE id=?", (rt.round_id,))
                if self._exiting and not rt.first_delivered:
                    for row in self.db.messages_for_round(rt.round_id):
                        if row["role"] == "user":
                            self._mark_unanswered(row["id"])
            except Exception:  # noqa: BLE001
                pass
            await self._emit("round_finished", round_id=rt.round_id, status="cancelled")
        finally:
            rt.finished = True
            if self._current is rt:
                self._current = None
            self._wake.set()

    # ------------------------------------------------------------------ 生成
    def _preference_context(self) -> tuple[str, str]:
        return build_preference_context(self.config.preferences())

    async def _build_messages(self, rt: ActiveRound) -> list[dict[str, str]]:
        if rt.cancelled or self._exiting:
            raise asyncio.CancelledError
        address_instruction, preference_context = self._preference_context()
        if rt.proactive:
            query = "主动发起或延续一次交谈"
            reply_topic = "（现在没有新的用户消息。你可以主动发起或延续一次交谈；如果实在没有想说的，可以保持沉默。）"
        else:
            parts: list[str] = []
            raw_parts: list[str] = []
            valid_index = 0
            for item in rt.inputs:
                if item["kind"] == "image":
                    meta = row_meta(item)
                    if meta.get("image_status") == "described" and meta.get("image_description"):
                        valid_index += 1
                        parts.append(f"{valid_index}. [一张图片]：{meta['image_description']}")
                        raw_parts.append(f"[一张图片]：{meta['image_description']}")
                    # 失败图片被排除，不虚构描述
                else:
                    text = str(item.get("content") or "").strip()
                    if text:
                        valid_index += 1
                        parts.append(f"{valid_index}. {text}")
                        raw_parts.append(text)
            reply_topic = "【本批用户消息（按发送顺序）】\n" + "\n".join(parts)
            # 选曲/回忆使用原始用户文本（不带编号前缀），保证显式点歌命令能正确匹配
            query = "\n".join(raw_parts)
        # 长期回忆
        memory_text = ""
        try:
            if rt.cancelled or self._exiting:
                raise asyncio.CancelledError
            recall = await self.memory.recall(query, exclude_round_ids={rt.round_id})
            memory_text = recall.render() if recall.available else ""
            if not recall.available and recall.reason and self.config.settings.get("memory.recall_enabled", False):
                self._emit_nowait("memory.unavailable", reason=recall.reason, round_id=rt.round_id)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001
            log.info("回忆失败：%s", type(exc).__name__)
        knowledge = ""
        singing_context = ""
        singing_required = False
        selection: SingingSelection | None = None
        segment: SingingSegment | None = None
        if not rt.proactive:
            if rt.cancelled or self._exiting:
                raise asyncio.CancelledError
            try:
                plan = await self.singing.prepare(query)
            except Exception as exc:  # noqa: BLE001
                log.info("点歌规划失败：%s", type(exc).__name__)
                plan = None
            if plan is not None:
                singing_context = plan.context or ""
                if plan.kind == "sing" and plan.segment is not None and plan.selection is not None:
                    singing_required = True
                    selection = plan.selection
                    segment = plan.segment
                elif plan.kind in {"no_sing", "no_match", "clarify"}:
                    singing_context = plan.context or ""
            knowledge = self.singing.knowledge_context(query)
        rt.selection = selection
        rt.singing_segment = segment
        extra_knowledge = "\n".join(part for part in (memory_text, knowledge) if part)
        conversation_history = self.maintenance.render_history()
        template = self.prompts.reply_template("reply_agentluo")
        messages = template.render(
            character_persona=self.prompts.character_persona,
            speaking_style=self.prompts.speaking_style,
            address_instruction=address_instruction,
            user_persona=self.db.get_profile().get("description") or "（暂无画像）",
            preference_context=preference_context,
            extra_knowledge=extra_knowledge or "无",
            singing_context=singing_context,
            singing_required=singing_required,
            current_time=beijing_now().strftime("%Y-%m-%d %H:%M"),
            conversation_history=conversation_history,
            proactive=rt.proactive,
            reply_topic=reply_topic,
        )
        return messages

    async def _generate_round(self, rt: ActiveRound) -> None:
        sentinel_pushed = False

        async def push(items: tuple[Any, ...] | list[Any]) -> None:
            for item in items:
                if rt.cancelled or self._exiting:
                    raise asyncio.CancelledError
                if isinstance(item, SingingCue):
                    if rt.selection is not None:
                        await rt.queue.put(("sing", rt.selection))
                else:
                    await rt.queue.put(("draft", item))

        try:
            if rt.cancelled or self._exiting:
                raise asyncio.CancelledError
            messages = await self._build_messages(rt)
            if rt.cancelled or self._exiting:
                raise asyncio.CancelledError
            if not self.config.endpoint("chat").ready:
                raise ModelNotReady("聊天模型尚未就绪，请先在设置中配置并验证聊天模型")
            parser = StreamingReplyParser(self.tone_mapper, segment=rt.singing_segment)
            if rt.cancelled or self._exiting:
                raise asyncio.CancelledError
            async for delta in self.client.chat_stream("chat", messages):
                if rt.cancelled or self._exiting:
                    raise asyncio.CancelledError
                await push(parser.feed(delta))
            await push(parser.finish())
        except asyncio.CancelledError:
            rt.cancelled = True
        except Exception as exc:  # noqa: BLE001
            rt.generation_error = str(exc)[:240] if isinstance(exc, ModelError) else f"{type(exc).__name__}"
            log.info("生成轮次失败：%s", rt.generation_error)
        finally:
            try:
                if not rt.cancelled and not self._exiting:
                    await rt.queue.put(None)
                    sentinel_pushed = True
            except Exception:  # noqa: BLE001
                pass
            if not sentinel_pushed:
                try:
                    rt.queue.put_nowait(None)
                except Exception:  # noqa: BLE001
                    pass

    # ------------------------------------------------------------------ 交付
    async def _deliver_round(self, rt: ActiveRound) -> None:
        try:
            while not rt.cancelled and not self._exiting:
                item = await rt.queue.get()
                if item is None:
                    break
                kind, payload = item
                if rt.cancelled or self._exiting:
                    break
                if kind == "draft":
                    await self._deliver_say(rt, payload)
                elif kind == "sing":
                    await self._deliver_sing(rt, payload)
        except asyncio.CancelledError:
            if not rt.first_delivered:
                rt.cancelled = True
        except Exception as exc:  # noqa: BLE001
            log.warning("交付异常：%s", type(exc).__name__)
            rt.generation_error = rt.generation_error or type(exc).__name__
        finally:
            self._schedule_settlement(rt, cancelled=rt.cancelled and not rt.first_delivered)

    async def _present_segment(
        self,
        rt: ActiveRound,
        *,
        kind: str,
        content: str,
        model_content: str,
        tone: str,
        expression: str,
        expression_id: str,
        notify_body: str,
        meta: dict[str, Any] | None = None,
    ) -> dict[str, Any] | None:
        if rt.cancelled or self._exiting:
            return None
        rt.segment_index += 1
        message_id = str(uuid.uuid4())
        extra = {"meta_json": json.dumps(meta, ensure_ascii=False)} if meta is not None else {}
        row = self.db.add_message(
            id=message_id, role="assistant", kind=kind, content=content, model_content=model_content,
            round_id=rt.round_id, segment_index=rt.segment_index, tone=tone, expression=expression,
            status="displayed", created_at=now_iso(), **extra,
        )
        rt.first_delivered = True
        await self._emit(
            "present_segment", round_id=rt.round_id, message=self.message_view(row), expression_id=expression_id,
        )
        if self._tray:
            await self._emit("tray_notify", title="洛天依", body=notify_body)
        return row

    def _sound_suppressed(self, rt: ActiveRound) -> bool:
        return rt.sound_stopped or self._tray or self._exiting

    async def _deliver_say(self, rt: ActiveRound, draft: ReplyDraft) -> None:
        row = await self._present_segment(
            rt,
            kind="text",
            content=draft.content,
            model_content=draft.sound_content,
            tone=draft.tone,
            expression=draft.expression,
            expression_id=self._expression_map.get(draft.expression, "normal"),
            notify_body=draft.content[:80],
        )
        if row is None:
            return
        await self._maybe_speak(rt, row, draft.sound_content, draft.tone)

    async def _deliver_sing(self, rt: ActiveRound, selection: SingingSelection) -> None:
        content = f"♪《{selection.title}》· {selection.segment_name}"
        meta = {"sing": {"song_id": selection.song_id, "title": selection.title, "segment_id": selection.segment_id, "segment_name": selection.segment_name, "audio_path": selection.audio_path, "duration_ms": selection.duration_ms}}
        row = await self._present_segment(
            rt,
            kind="sing",
            content=content,
            model_content=content,
            tone="happy",
            expression="唱歌",
            expression_id="sing",
            notify_body=content,
            meta=meta,
        )
        if row is None:
            return
        # 点唱不受关闭自动朗读影响，但驻留/停止时同样静音，也不记入最近演唱
        if self._sound_suppressed(rt):
            return
        lines = [{"start_ms": line.start_ms, "end_ms": line.end_ms, "text": line.text} for line in selection.lines]
        await self._play(
            rt,
            message_id=row["id"],
            kind="sing",
            audio_path=selection.audio_path,
            duration_ms=selection.duration_ms,
            lines=lines,
            expression="唱歌",
            error_text="演唱音频播放失败",
            on_started=lambda: self.singing.record_played(selection),
        )

    async def _play(
        self,
        rt: ActiveRound,
        *,
        message_id: str,
        kind: str,
        audio_path: str,
        duration_ms: int,
        lines: list[dict[str, Any]],
        expression: str | None,
        error_text: str,
        on_started: Callable[[], None] | None = None,
    ) -> None:
        play_id = str(uuid.uuid4())
        rt.current_play_id = play_id
        rt.play_future = asyncio.get_running_loop().create_future()
        await self._emit(
            "play", play_id=play_id, message_id=message_id, kind=kind, audio_path=audio_path,
            duration_ms=duration_ms, lines=lines, expression=expression,
        )
        if on_started is not None:
            on_started()
        status = await self._wait_play(rt, play_id)
        if status == "stopped":
            rt.sound_stopped = True
        elif status == "failed":
            await self._emit("playback.error", message_id=message_id, error=error_text)

    async def _maybe_speak(self, rt: ActiveRound, row: dict[str, Any], sound_text: str, tone: str) -> None:
        allowed = not self._sound_suppressed(rt) and self.config.auto_read() and self.config.tts_consent()
        if not allowed or not self.config.endpoint("tts").ready or self.tts_reference_loader is None:
            return
        sound = build_sound_content(sound_text)
        if not sound.strip():
            return
        message_id = row["id"]
        tts_cfg = self.config.model_cfg("tts")
        out_format = str(tts_cfg.get("format") or "wav")
        cache_path = self.tts_cache_dir / f"{message_id}.{out_format}"
        try:
            if cache_path.is_file() and cache_path.stat().st_size > 0:
                audio_path = cache_path
            else:
                rt.synth_task = asyncio.create_task(self._synthesize_audio(sound, tone, cache_path, tts_cfg))
                try:
                    audio_path = await rt.synth_task
                except asyncio.CancelledError:
                    rt.synth_task = None
                    if self._sound_suppressed(rt):
                        return
                    raise
                finally:
                    rt.synth_task = None
        except Exception as exc:  # noqa: BLE001
            if self._sound_suppressed(rt):
                return
            message = str(exc)[:160] if isinstance(exc, ModelError) else f"语音合成失败（{type(exc).__name__}）"
            log.info("TTS 失败：%s", message)
            await self._emit("tts.error", message_id=message_id, error=message)
            return
        await self._emit("message.updated", message=self.message_view(row))
        if self._sound_suppressed(rt):
            return
        await self._play(
            rt,
            message_id=message_id,
            kind="say",
            audio_path=str(audio_path),
            duration_ms=0,
            lines=[],
            expression=row.get("expression"),
            error_text="语音播放失败",
        )

    async def _synthesize_audio(self, text: str, tone: str, cache_path: Path, tts_cfg: dict[str, Any]) -> Path:
        if self.tts_reference_loader is None:
            raise ModelError("缺少参考音频")
        reference = await asyncio.to_thread(self.tts_reference_loader, tone)
        audio_bytes, mime, _name = reference
        if self._exiting:
            raise asyncio.CancelledError
        fmt = str(tts_cfg.get("format") or "wav")
        blob = await self.client.synthesize_tts(
            text, audio_bytes, mime, output_format=fmt,
            sample_rate=int(tts_cfg.get("sample_rate") or 48000), channels=int(tts_cfg.get("channels") or 1),
            rate=float(tts_cfg.get("rate") or 1.0),
        )
        if len(blob) < 44:
            raise ModelError("TTS 音频无效")
        cache_path.parent.mkdir(parents=True, exist_ok=True)
        tmp = cache_path.with_name(cache_path.name + ".tmp")
        tmp.write_bytes(blob)
        tmp.replace(cache_path)
        return cache_path

    async def _wait_play(self, rt: ActiveRound, play_id: str) -> str:
        if rt.play_future is None:
            return "completed"
        try:
            status = await asyncio.wait_for(asyncio.shield(rt.play_future), timeout=900.0)
        except asyncio.TimeoutError:
            status = "failed"
        except asyncio.CancelledError:
            raise
        if rt.current_play_id == play_id:
            rt.current_play_id = None
            rt.play_future = None
        return str(status)

    def _stop_sound(self, rt: ActiveRound) -> None:
        rt.sound_stopped = True
        self._cancel_once(rt.synth_task)
        play_id = rt.current_play_id
        if rt.play_future is not None and not rt.play_future.done():
            rt.play_future.set_result("stopped")
            self._emit_nowait("play_stop", play_id=play_id)
        rt.current_play_id = None
        rt.play_future = None

    # ------------------------------------------------------------------ 收尾
    async def _finalize_round(self, rt: ActiveRound) -> None:
        if rt.finished:
            return
        try:
            rows = self.db.messages_for_round(rt.round_id)
            user_rows = [r for r in rows if r["role"] == "user" and r["status"] == "displayed"]
            char_rows = [r for r in rows if r["role"] == "assistant" and r["status"] == "displayed" and r["kind"] in {"text", "sing"}]
            if self._exiting or rt.cancelled:
                status = "interrupted"
            elif rt.generation_error:
                status = "failed"
            else:
                status = "completed"
            self.db.finalize_round(rt.round_id, status)
            if rt.generation_error and not char_rows:
                for r in user_rows:
                    self._mark_unanswered(r["id"])
                if not rt.proactive:
                    await self._emit("chat.error", round_id=rt.round_id, error=rt.generation_error or "生成失败")
            elif rt.generation_error:
                await self._emit("chat.error", round_id=rt.round_id, error=rt.generation_error or "生成中断", partial=True)
            # 本地记忆正本写入（不调用远端向量）
            if user_rows or char_rows:
                try:
                    await self.memory.write_chat_round(rt.round_id, user_rows=user_rows, character_rows=char_rows)
                except Exception as exc:  # noqa: BLE001
                    log.warning("轮次记忆写入失败：%s", type(exc).__name__)
            if not rt.proactive and char_rows:
                self.maintenance.note_round_completed()
                self._schedule_maintenance()
            await self._emit("round_finished", round_id=rt.round_id, status=status, error=rt.generation_error)
            await self._emit("chat.state", state="idle", round_id=rt.round_id)
        finally:
            rt.finished = True
            if self._current is rt:
                self._current = None
            if self._proactive_opportunity and self._proactive_idle_since is None and not self._pending and not self._exiting:
                self._proactive_idle_since = self._clock()
            self._wake.set()

    async def _finalize_exit_round(self, rt: ActiveRound) -> None:
        """退出时仅做必要本地写入：保留已提交消息、标记未答复输入、不调用摘要/画像模型。"""
        if rt.finished:
            return
        try:
            rows = self.db.messages_for_round(rt.round_id)
            user_rows = [r for r in rows if r["role"] == "user" and r["status"] == "displayed"]
            char_rows = [r for r in rows if r["role"] == "assistant" and r["status"] == "displayed"]
            if not rt.first_delivered or not char_rows:
                for r in user_rows:
                    self._mark_unanswered(r["id"])
            self.db.finalize_round(rt.round_id, "interrupted")
            if user_rows or char_rows:
                try:
                    await self.memory.write_chat_round(rt.round_id, user_rows=user_rows, character_rows=char_rows)
                except Exception:  # noqa: BLE001
                    pass
        except Exception:  # noqa: BLE001
            pass
        finally:
            rt.finished = True
            if self._current is rt:
                self._current = None
            self._wake.set()

    def _set_message_flags(self, message_id: str, **flags: bool) -> None:
        row = self.db.get_message(message_id)
        if row is None:
            return
        meta = row_meta(row)
        for key, value in flags.items():
            meta[key] = value
        self.db.update_message(message_id, meta_json=json.dumps(meta, ensure_ascii=False))
        updated = self.db.get_message(message_id)
        if updated is not None:
            self._emit_nowait("message.updated", message=self.message_view(updated))

    def _mark_unanswered(self, message_id: str) -> None:
        self._set_message_flags(message_id, unanswered=True, interrupted=True)

    def _mark_batch_no_reply(self, message_id: str) -> None:
        self._set_message_flags(message_id, no_reply=True)

    def _schedule_maintenance(self) -> None:
        if self._exiting:
            return

        async def run() -> None:
            try:
                if self._pause_guard():
                    return
                result = await self.maintenance.run_cycle()
                if any(result.get(k) for k in ("compacted", "profile_updated")):
                    await self._emit("maintenance.updated", **{k: v for k, v in result.items() if k != "profile"})
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001
                log.info("后台维护失败：%s", type(exc).__name__)

        task = asyncio.create_task(run(), name="maintenance-cycle")
        self._maintenance_tasks.add(task)
        task.add_done_callback(self._maintenance_tasks.discard)

    def wake(self) -> None:
        self._wake.set()

    async def cancel_background_maintenance(self) -> None:
        """备份/恢复暂停期间停止后台摘要/画像写入，避免快照与设置/数据库不一致。"""
        current = asyncio.current_task()
        tasks = [task for task in self._maintenance_tasks if task is not current and not task.done()]
        for task in tasks:
            self._cancel_once(task)
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)

    # ------------------------------------------------------------------ 事件
    async def _emit(self, event_type: str, **payload: Any) -> None:
        await self.events.emit(event_type, **payload)

    def _emit_nowait(self, event_type: str, **payload: Any) -> None:
        try:
            task = asyncio.create_task(self.events.emit(event_type, **payload))
            task.add_done_callback(lambda t: t.exception() if not t.cancelled() else None)
        except RuntimeError:
            pass


def math_log2(value: float) -> float:
    import math

    return math.log2(max(value, 1e-12))
