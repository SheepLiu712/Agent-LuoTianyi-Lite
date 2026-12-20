from __future__ import annotations

import asyncio
import json
import logging
import uuid
from dataclasses import dataclass, field
from typing import Any

from .config import Config
from .core.db import Database
from .core.events import EventBus
from .core.timeutil import local_now, local_date_str, now_iso, to_local_iso
from .maintenance import MaintenanceService
from .memory import MemoryService, RecallResult
from .preferences import PreferencesService
from .prompts import PromptLibrary
from .reply_text import (
    DEFAULT_FAILURE_RESPONSE,
    SingingCue,
    SingingSegment,
    StreamingReplyParser,
    ToneMapper,
    render_reply_messages,
)
from .tts import TTSError, TTSService

log = logging.getLogger(__name__)

EPHEMERAL_KINDS = {"notice", "call"}
HISTORY_KINDS = ("text", "image", "voice", "welcome", "music")


@dataclass
class RoundState:
    round_id: str
    user_message_ids: list[str] = field(default_factory=list)
    assistant_message_ids: list[str] = field(default_factory=list)
    segment: SingingSegment | None = None
    task: asyncio.Task | None = None
    cancel_event: asyncio.Event = field(default_factory=asyncio.Event)
    singing_mode: bool = False
    interrupted: bool = False
    proactive_topic: str | None = None
    proactive_kind: str = "idle"


class ChatService:
    """本地单用户聊天：流式回复、可打断、按句并发 TTS、轮次记忆写入。"""

    def __init__(
        self,
        db: Database,
        llm: Any,
        tts: TTSService | Any,
        memory: MemoryService,
        maintenance: MaintenanceService,
        preferences: PreferencesService,
        prompts: PromptLibrary,
        config: Config,
        events: EventBus,
        *,
        singing: Any | None = None,
    ) -> None:
        self.db = db
        self.llm = llm
        self.tts = tts
        self.memory = memory
        self.maintenance = maintenance
        self.preferences = preferences
        self.prompts = prompts
        self.config = config
        self.events = events
        self.singing = singing
        self.tone_mapper = ToneMapper(prompts.tone_mapping)
        self._state = "idle"
        self._current: RoundState | None = None
        self._tts_tasks: set[asyncio.Task] = set()
        self._round_tasks: set[asyncio.Task] = set()
        self._send_lock = asyncio.Lock()
        self._welcome_done = False
        self._background_tasks: set[asyncio.Task] = set()

    # ------------------------------------------------------------------ 查询
    @property
    def state(self) -> str:
        if self._current and self._current.task and not self._current.task.done():
            return "thinking"
        return "idle"

    def _message_view(self, row: dict[str, Any]) -> dict[str, Any]:
        return {
            "id": row["id"],
            "seq": row["seq"],
            "role": row["role"],
            "kind": row["kind"],
            "content": row["content"],
            "tone": row.get("tone"),
            "expression": row.get("expression"),
            "round_id": row.get("round_id"),
            "reply_to": row.get("reply_to"),
            "media_id": row.get("media_id"),
            "audio_error": row.get("audio_error"),
            "is_fallback": bool(row.get("is_fallback")),
            "is_ephemeral": bool(row.get("is_ephemeral")),
            "meta": _loads(row.get("meta_json"), {}),
            "created_at": row["created_at"],
            "local_time": to_local_iso(row["created_at"], self.config.get("world.timezone")),
        }

    def list_messages(self, *, limit: int = 80, before_seq: int | None = None) -> dict[str, Any]:
        clauses = ["is_ephemeral=0"]
        params: list[Any] = []
        if before_seq is not None:
            clauses.append("seq < ?")
            params.append(int(before_seq))
        limit = max(1, min(int(limit), 500))
        params.append(limit + 1)
        rows = self.db.query(
            f"SELECT * FROM messages WHERE {' AND '.join(clauses)} ORDER BY seq DESC LIMIT ?", params
        )
        has_more = len(rows) > limit
        rows = rows[:limit][::-1]
        return {"messages": [self._message_view(r) for r in rows], "has_more": has_more}

    def get_message(self, message_id: str) -> dict[str, Any] | None:
        row = self.db.query_one("SELECT * FROM messages WHERE id=?", (message_id,))
        return self._message_view(row) if row else None

    # ------------------------------------------------------------------ 启动
    async def ensure_welcome(self) -> None:
        if self._welcome_done:
            return
        self._welcome_done = True
        if not bool(self.config.get("conversation.welcome_enabled", True)):
            return
        if self.db.scalar("SELECT COUNT(*) FROM messages", default=0) > 0:
            return
        welcomes = self.config.get("conversation.welcome_messages") or []
        for text in welcomes[:2]:
            text = str(text).strip()
            if not text:
                continue
            msg = self._insert_assistant_message(
                content=text, tone="normal", expression="微笑脸", kind="welcome", round_id=None
            )
            await self.events.emit("chat.message", message=self._message_view(msg))
            self._enqueue_tts(msg)

    # ------------------------------------------------------------------ 写入
    def _insert_assistant_message(
        self,
        *,
        content: str,
        tone: str,
        expression: str,
        kind: str = "text",
        round_id: str | None = None,
        reply_to: str | None = None,
        is_fallback: bool = False,
        is_ephemeral: bool = False,
        history_only: bool = False,
        meta: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        message_id = str(uuid.uuid4())
        ts = now_iso()
        with self.db.transaction():
            self.db.insert(
                "messages",
                {
                    "id": message_id,
                    "role": "assistant",
                    "kind": kind,
                    "content": content,
                    "sound_content": None,
                    "tone": tone,
                    "expression": expression,
                    "round_id": round_id,
                    "reply_to": reply_to,
                    "is_fallback": 1 if is_fallback else 0,
                    "is_ephemeral": 1 if is_ephemeral else 0,
                    "history_only": 1 if history_only else 0,
                    "meta_json": json.dumps(meta or {}, ensure_ascii=False),
                    "created_at": ts,
                },
            )
        return self.db.query_one("SELECT * FROM messages WHERE id=?", (message_id,))

    def _insert_user_message(
        self,
        *,
        content: str,
        model_content: str | None = None,
        kind: str = "text",
        round_id: str | None = None,
        media_id: str | None = None,
        meta: dict[str, Any] | None = None,
        history_only: bool = False,
    ) -> dict[str, Any]:
        message_id = str(uuid.uuid4())
        ts = now_iso()
        with self.db.transaction():
            self.db.insert(
                "messages",
                {
                    "id": message_id,
                    "role": "user",
                    "kind": kind,
                    "content": content,
                    "sound_content": None,
                    "model_content": model_content or content,
                    "round_id": round_id,
                    "media_id": media_id,
                    "history_only": 1 if history_only else 0,
                    "meta_json": json.dumps(meta or {}, ensure_ascii=False),
                    "created_at": ts,
                },
            )
            self.db.execute(
                "UPDATE proactive_state SET last_user_activity_at=?, updated_at=? WHERE id=1", (ts, ts)
            )
        return self.db.query_one("SELECT * FROM messages WHERE id=?", (message_id,))

    # ------------------------------------------------------------------ 发送
    async def send_text(self, text: str) -> dict[str, Any]:
        content = (text or "").strip()
        if not content:
            raise ValueError("消息内容不能为空")
        if len(content) > 8000:
            raise ValueError("消息过长")
        return await self._start_round(content=content, model_content=content, kind="text")

    async def send_media_message(
        self, *, content: str, model_content: str, kind: str, media_id: str, meta: dict[str, Any] | None = None
    ) -> dict[str, Any]:
        return await self._start_round(
            content=content, model_content=model_content, kind=kind, media_id=media_id, meta=meta
        )

    async def proactive_speak(self, topic: str, kind: str = "idle") -> dict[str, Any] | None:
        """角色主动发言：无用户消息，产生一轮主动话题（取消进行中的轮次）。"""
        if self._current is not None and self._current.task and not self._current.task.done():
            await self._cancel_current_for_new_message()
        round_id = str(uuid.uuid4())
        state = RoundState(round_id=round_id, proactive_topic=topic, proactive_kind=kind)
        self._current = state
        await self.events.emit("chat.state", state="thinking", round_id=round_id)
        state.task = asyncio.create_task(self._run_proactive(state), name=f"chat-proactive-{round_id[:8]}")
        self._round_tasks.add(state.task)
        state.task.add_done_callback(self._round_tasks.discard)
        return {"round_id": round_id}

    async def _run_proactive(self, state: RoundState) -> None:
        round_id = state.round_id
        delivered = False
        status = "completed"
        try:
            topic = state.proactive_topic or ""
            recall = await self._recall_memory(topic, round_id)
            messages = render_reply_messages(
                self.prompts,
                profile=str(self.config.get("conversation.reply_profile") or "reply_glm_v471"),
                user_persona=self.maintenance.profile(),
                preference_context=self.preferences.context(),
                extra_knowledge=recall.render() if recall is not None else "",
                conversation_history=self.maintenance.render_conversation_history(tz_name=self.config.get("world.timezone")),
                reply_topic=f"【主动发言触发】{topic}",
                current_time=local_now(self.config.get("world.timezone")).strftime("%Y-%m-%d %H:%M"),
                address_instruction=self.preferences.address_instruction(),
                proactive=True,
            )
            parser = StreamingReplyParser(self.tone_mapper)
            async for delta in self.llm.chat_stream(messages, provider="chat"):
                if state.cancel_event.is_set():
                    raise asyncio.CancelledError
                for item in parser.feed(delta):
                    if isinstance(item, SingingCue):
                        continue
                    row = await self._deliver_draft(state, item, None)
                    delivered = True
                    self._enqueue_tts(row, item.sound_content)
            for item in parser.finish():
                if isinstance(item, SingingCue):
                    continue
                row = await self._deliver_draft(state, item, None)
                delivered = True
                self._enqueue_tts(row, item.sound_content)
        except asyncio.CancelledError:
            status = "interrupted"
            state.interrupted = True
        except Exception as exc:  # noqa: BLE001
            status = "interrupted" if delivered else "failed"
            log.info("主动发言失败：%s", exc)
            if not delivered:
                await self.events.emit("chat.error", round_id=round_id, error=str(exc)[:200], proactive=True)
        finally:
            await self._finalize_round(state, status)

    async def _start_round(
        self,
        *,
        content: str,
        model_content: str,
        kind: str,
        media_id: str | None = None,
        meta: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        async with self._send_lock:
            if self._current is not None and self._current.task and not self._current.task.done():
                await self._cancel_current_for_new_message()
            round_id = str(uuid.uuid4())
            user_row = self._insert_user_message(
                content=content,
                model_content=model_content,
                kind=kind,
                round_id=round_id,
                media_id=media_id,
                meta=meta,
            )
            state = RoundState(round_id=round_id, user_message_ids=[user_row["id"]])
            self._current = state
            await self.events.emit("chat.user_message", message=self._message_view(user_row), round_id=round_id)
            await self.events.emit("chat.state", state="thinking", round_id=round_id)
            state.task = asyncio.create_task(self._run_round(state), name=f"chat-round-{round_id[:8]}")
            self._round_tasks.add(state.task)
            state.task.add_done_callback(self._round_tasks.discard)
        return {"round_id": round_id, "user_message_id": user_row["id"]}

    async def _cancel_current_for_new_message(self) -> None:
        state = self._current
        if state is None or state.task is None or state.task.done():
            return
        state.interrupted = True
        state.cancel_event.set()
        state.task.cancel()
        try:
            await state.task
        except (asyncio.CancelledError, Exception):  # noqa: BLE001
            pass

    async def cancel(self) -> bool:
        state = self._current
        if state is None or state.task is None or state.task.done():
            return False
        state.interrupted = True
        state.cancel_event.set()
        state.task.cancel()
        try:
            await state.task
        except (asyncio.CancelledError, Exception):  # noqa: BLE001
            pass
        return True

    async def shutdown(self) -> None:
        await self.cancel()
        pending = [task for task in self._tts_tasks if not task.done()]
        for task in pending:
            task.cancel()
        if pending:
            await asyncio.gather(*pending, return_exceptions=True)
        self._tts_tasks.clear()

    # ------------------------------------------------------------------ 轮次执行
    def _fallback_message(self, round_id: str, reply_to: str | None) -> dict[str, Any]:
        row = self._insert_assistant_message(
            content=DEFAULT_FAILURE_RESPONSE,
            tone="normal",
            expression="微笑脸",
            round_id=round_id,
            reply_to=reply_to,
            is_fallback=True,
        )
        return row

    async def _run_round(self, state: RoundState) -> None:
        round_id = state.round_id
        reply_to = state.user_message_ids[0] if state.user_message_ids else None
        delivered = False
        status = "completed"
        try:
            user_row = self.db.query_one("SELECT * FROM messages WHERE id=?", (reply_to,))
            user_text = str((user_row or {}).get("model_content") or (user_row or {}).get("content") or "")
            plan = None
            if self.singing is not None and user_row is not None and user_row["kind"] == "text":
                try:
                    plan = await self.singing.prepare(user_text)
                except Exception as exc:  # noqa: BLE001
                    log.info("演唱规划跳过：%s", exc)
                    plan = None
            segment: SingingSegment | None = getattr(plan, "segment", None)
            state.segment = segment
            state.singing_mode = segment is not None
            recall = await self._recall_memory(user_text, round_id)
            profile = self.maintenance.profile()
            conversation_history = self.maintenance.render_conversation_history(tz_name=self.config.get("world.timezone"))
            extra_knowledge = recall.render() if recall is not None else ""
            messages = render_reply_messages(
                self.prompts,
                profile=str(self.config.get("conversation.reply_profile") or "reply_glm_v471"),
                user_persona=profile,
                preference_context=self.preferences.context(),
                extra_knowledge=extra_knowledge,
                conversation_history=conversation_history,
                reply_topic=user_text,
                current_time=local_now(self.config.get("world.timezone")).strftime("%Y-%m-%d %H:%M"),
                address_instruction=self.preferences.address_instruction(),
                proactive=False,
                singing_context=getattr(plan, "context", "") or "",
                singing_required=segment is not None,
            )
            parser = StreamingReplyParser(self.tone_mapper, segment=segment)
            async for delta in self.llm.chat_stream(messages, provider="chat"):
                if state.cancel_event.is_set():
                    raise asyncio.CancelledError
                for item in parser.feed(delta):
                    if isinstance(item, SingingCue):
                        if state.segment is not None:
                            await self._emit_sing(state, state.segment)
                        continue
                    row = await self._deliver_draft(state, item, reply_to)
                    delivered = True
                    if row is not None:
                        self._enqueue_tts(row, item.sound_content)
            for item in parser.finish():
                if isinstance(item, SingingCue):
                    if state.segment is not None:
                        await self._emit_sing(state, state.segment)
                    continue
                row = await self._deliver_draft(state, item, reply_to)
                delivered = True
                if row is not None:
                    self._enqueue_tts(row, item.sound_content)
        except asyncio.CancelledError:
            status = "interrupted"
            state.interrupted = True
        except Exception as exc:  # noqa: BLE001
            status = "interrupted" if delivered else "failed"
            log.warning("聊天轮次失败：%s", exc)
            if not delivered:
                row = self._fallback_message(round_id, reply_to)
                message = self._message_view(row)
                await self.events.emit("chat.message", message=message, round_id=round_id)
                await self.events.emit("chat.error", round_id=round_id, error=str(exc)[:300])
            else:
                await self.events.emit("chat.error", round_id=round_id, error=str(exc)[:300], partial=True)
        finally:
            await self._finalize_round(state, status)

    async def _deliver_draft(self, state: RoundState, draft: Any, reply_to: str | None) -> dict[str, Any]:
        row = self._insert_assistant_message(
            content=draft.content,
            tone=draft.tone,
            expression=draft.expression,
            round_id=state.round_id,
            reply_to=reply_to,
        )
        state.assistant_message_ids.append(row["id"])
        view = self._message_view(row)
        await self.events.emit("chat.message", message=view, round_id=state.round_id)
        return row

    async def _emit_sing(self, state: RoundState, segment: SingingSegment) -> None:
        await self.events.emit(
            "chat.sing",
            round_id=state.round_id,
            song_id=segment.song_id,
            title=segment.title,
            segment_name=segment.segment_name,
            audio_path=segment.audio_path,
            start_ms=segment.start_ms,
            end_ms=segment.end_ms,
        )
        if self.singing is not None and hasattr(self.singing, "record_played"):
            try:
                self.singing.record_played(segment)
            except Exception as exc:  # noqa: BLE001
                log.info("记录演唱失败：%s", exc)

    async def _recall_memory(self, query: str, round_id: str) -> RecallResult | None:
        try:
            recent_texts = await asyncio.to_thread(self._recent_texts, 12)
            return await self.memory.recall(query, exclude_round_ids={round_id}, exclude_texts=recent_texts)
        except Exception as exc:  # noqa: BLE001
            log.info("记忆召回跳过：%s", exc)
            return None

    def _recent_texts(self, limit: int) -> list[str]:
        rows = self.db.query(
            "SELECT content FROM messages WHERE is_ephemeral=0 AND history_only=0 AND role='user' ORDER BY seq DESC LIMIT ?",
            (limit,),
        )
        return [str(r["content"]).strip() for r in rows if str(r["content"]).strip()]

    # ------------------------------------------------------------------ TTS
    def _enqueue_tts(self, row: dict[str, Any], sound_text: str | None = None) -> None:
        if not bool(self.config.get("tts.auto_play", True)) and not bool(self.config.get("ui.auto_play_tts", True)):
            return
        sound = (sound_text if sound_text is not None else row.get("sound_content")) or ""
        if not str(sound).strip():
            return
        if not self.tts.is_configured():
            return
        task = asyncio.create_task(self._synthesize_message(row, str(sound)))
        self._tts_tasks.add(task)
        task.add_done_callback(self._tts_tasks.discard)

    async def _synthesize_message(self, row: dict[str, Any], text: str) -> None:
        try:
            result = await self.tts.synthesize(text, row.get("tone") or "normal")
            payload = {
                "message_id": row["id"],
                "round_id": row.get("round_id"),
                "tone": row.get("tone") or "normal",
                "expression": row.get("expression"),
                "path": str(result.cache_path),
                "fmt": result.audio.fmt,
                "mime": result.audio.mime,
                "cached": result.cached,
            }
            self.db.execute("UPDATE messages SET audio_error=NULL WHERE id=?", (row["id"],))
            await self.events.emit("tts.ready", **payload)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001
            log.info("TTS 合成失败：%s", exc)
            self.db.execute("UPDATE messages SET audio_error=? WHERE id=?", (str(exc)[:200], row["id"]))
            await self.events.emit("tts.error", message_id=row["id"], error=str(exc)[:200])

    async def retry_tts(self, message_id: str) -> bool:
        row = self.db.query_one("SELECT * FROM messages WHERE id=?", (message_id,))
        if row is None or row["role"] != "assistant":
            return False
        if not self.tts.is_configured():
            return False
        from .reply_text import build_sound_content

        sound = build_sound_content(row["content"] or "")
        if not sound:
            return False
        self._enqueue_tts(row, sound)
        return True

    # ------------------------------------------------------------------ 收尾
    async def _finalize_round(self, state: RoundState, status: str) -> None:
        round_id = state.round_id
        try:
            with self.db.transaction():
                existing = self.db.query_one("SELECT * FROM chat_rounds WHERE id=?", (round_id,))
                if existing is None:
                    self.db.insert(
                        "chat_rounds",
                        {
                            "id": round_id,
                            "status": status,
                            "memory_state": "pending",
                            "created_at": now_iso(),
                            "finalized_at": now_iso(),
                        },
                    )
                else:
                    self.db.execute(
                        "UPDATE chat_rounds SET status=?, finalized_at=? WHERE id=? AND status='open'",
                        (status, now_iso(), round_id),
                    )
            user_rows = self.db.query(
                "SELECT * FROM messages WHERE round_id=? AND role='user' ORDER BY seq", (round_id,)
            )
            assistant_rows = self.db.query(
                "SELECT * FROM messages WHERE round_id=? AND role='assistant' AND is_fallback=0 AND is_ephemeral=0 ORDER BY seq",
                (round_id,),
            )
            try:
                if user_rows:
                    ids = await self.memory.write_round(
                        round_id,
                        user_messages=[{"id": r["id"], "content": r["model_content"] or r["content"]} for r in user_rows],
                        character_messages=[{"id": r["id"], "content": r["content"]} for r in assistant_rows],
                    )
                elif assistant_rows:
                    content = "\n".join(str(r["content"]).strip() for r in assistant_rows if str(r["content"]).strip())
                    item_id, _ = await self.memory.write_item(
                        kind="proactive",
                        content=content,
                        speaker="character",
                        source_key=f"proactive:{round_id}",
                        round_id=round_id,
                    )
                    ids = {"character": item_id}
                else:
                    ids = {}
                memory_state = "pending" if ids else "none"
            except Exception as exc:  # noqa: BLE001
                log.warning("轮次记忆写入失败 round=%s: %s", round_id, exc)
                memory_state = "failed"
            self.db.execute("UPDATE chat_rounds SET memory_state=? WHERE id=?", (memory_state, round_id))
            if user_rows:
                self.maintenance.note_round_completed()
            if assistant_rows or user_rows:
                self._schedule_maintenance()
        except Exception as exc:  # noqa: BLE001
            log.warning("轮次收尾失败：%s", exc)
        finally:
            if self._current is state:
                self._current = None
            await self.events.emit(
                "chat.round_done",
                round_id=round_id,
                status=status,
                user_message_ids=state.user_message_ids,
                assistant_message_ids=state.assistant_message_ids,
                interrupted=state.interrupted,
            )
            await self.events.emit("chat.state", state="idle", round_id=round_id)

    def _schedule_maintenance(self) -> None:
        async def run() -> None:
            try:
                result = await self.maintenance.run_cycle()
                if any(result.get(k) for k in ("compacted", "profile_updated")):
                    await self.events.emit("memory.updated", **{k: v for k, v in result.items() if k != "profile"})
            except Exception as exc:  # noqa: BLE001
                log.info("后台维护失败：%s", exc)

        task = asyncio.create_task(run(), name="chat-maintenance")
        self._background_tasks.add(task)
        task.add_done_callback(self._background_tasks.discard)

    async def wait_idle(self) -> None:
        """等待当前轮次与已调度的后台任务结束（测试/关闭用）。"""
        state = self._current
        if state and state.task:
            try:
                await state.task
            except (asyncio.CancelledError, Exception):  # noqa: BLE001
                pass
        while True:
            tasks = [t for t in (*self._tts_tasks, *self._background_tasks) if not t.done()]
            if not tasks:
                break
            await asyncio.gather(*tasks, return_exceptions=True)

    def history_for_prompt(self, *, limit: int = 20) -> list[dict[str, str]]:
        rows = self.db.query(
            "SELECT role, content FROM messages WHERE is_ephemeral=0 AND history_only=0 AND kind IN ('text','image','voice','welcome','music') "
            "ORDER BY seq DESC LIMIT ?",
            (limit,),
        )[::-1]
        return [{"role": r["role"], "content": r["content"]} for r in rows]


def _loads(raw: str | None, default: Any) -> Any:
    try:
        return json.loads(raw) if raw else default
    except (TypeError, ValueError):
        return default
