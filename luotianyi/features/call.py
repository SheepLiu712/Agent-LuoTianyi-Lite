from __future__ import annotations

import asyncio
import base64
import json
import logging
import time
import uuid
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable

from ..chat import ChatService
from ..config import Config
from ..core.db import Database
from ..core.events import EventBus
from ..core.timeutil import now_iso
from ..maintenance import MaintenanceService
from ..memory import MemoryService
from ..preferences import PreferencesService
from ..preferences import GUIDANCE
from ..prompts import PromptLibrary
from ..reply_text import ToneMapper, build_sound_content

log = logging.getLogger(__name__)


class CallError(RuntimeError):
    pass


class RealtimeTransport:
    """实时语音供应商传输接口（默认实现见 QwenRealtimeTransport）。"""

    async def connect(self) -> None: ...

    async def send_json(self, payload: dict[str, Any]) -> None: ...

    async def recv_json(self) -> dict[str, Any]: ...

    async def close(self) -> None: ...


class QwenRealtimeTransport(RealtimeTransport):
    """Qwen Realtime（DashScope）WebSocket 传输。"""

    def __init__(self, endpoint: str, api_key: str, model: str) -> None:
        self.endpoint = endpoint
        self.api_key = api_key
        self.model = model
        self._ws: Any = None

    async def connect(self) -> None:
        try:
            import websockets

            self._ws = await websockets.connect(
                f"{self.endpoint}?model={self.model}",
                additional_headers={"Authorization": f"Bearer {self.api_key}"},
                max_size=8 * 1024 * 1024,
                open_timeout=10,
                ping_interval=20,
            )
        except Exception as exc:  # noqa: BLE001
            raise CallError(f"连接实时语音服务失败：{type(exc).__name__}") from exc

    async def send_json(self, payload: dict[str, Any]) -> None:
        if self._ws is None:
            raise CallError("实时语音连接尚未建立")
        await self._ws.send(json.dumps(payload, ensure_ascii=False))

    async def recv_json(self) -> dict[str, Any]:
        if self._ws is None:
            raise CallError("实时语音连接尚未建立")
        raw = await self._ws.recv()
        if isinstance(raw, bytes):
            raw = raw.decode("utf-8", "replace")
        data = json.loads(raw)
        if not isinstance(data, dict):
            raise CallError("实时语音返回了非法事件")
        return data

    async def close(self) -> None:
        if self._ws is not None:
            try:
                await self._ws.close()
            except Exception:  # noqa: BLE001
                pass
            self._ws = None


class SilentAudioIO:
    """无语卡/测试环境音频门面：不采集、不出声。"""

    async def start_capture(self) -> None:
        return None

    async def stop_capture(self) -> None:
        return None

    async def play_pcm16(self, pcm: bytes, sample_rate: int) -> None:
        return None

    async def stop_playback(self) -> None:
        return None


@dataclass
class CallRecord:
    call_id: str
    started_at: str
    turns: list[dict[str, str]] = field(default_factory=list)
    transcript: list[dict[str, str]] = field(default_factory=list)
    ended: bool = False
    outcome: str = "completed"


class CallService:
    """进程内实时通话：直连 Qwen Realtime 文本输出 + 本地 TTS 语音；不与聊天并行。"""

    def __init__(
        self,
        db: Database,
        config: Config,
        llm: Any,
        tts: Any,
        chat: ChatService,
        memory: MemoryService,
        maintenance: MaintenanceService,
        preferences: PreferencesService,
        prompts: PromptLibrary,
        events: EventBus,
        *,
        transport_factory: Callable[[], RealtimeTransport] | None = None,
        audio_io: Any | None = None,
    ) -> None:
        self.db = db
        self.config = config
        self.llm = llm
        self.tts = tts
        self.chat = chat
        self.memory = memory
        self.maintenance = maintenance
        self.preferences = preferences
        self.prompts = prompts
        self.events = events
        self.transport_factory = transport_factory
        self.audio_io = audio_io or SilentAudioIO()
        self.tone_mapper = ToneMapper(prompts.tone_mapping)
        self.active: CallRecord | None = None
        self._task: asyncio.Task | None = None
        self._transport: RealtimeTransport | None = None
        self._muted = False
        self._assistant_buffer: list[str] = []
        self._llm_buffer = ""
        self._turns: list[dict[str, str]] = []
        self._limit_task: asyncio.Task | None = None

    # ---------- 能力检查 ----------
    def _realtime_config(self) -> dict[str, Any]:
        try:
            provider = self.config.provider("realtime")
        except Exception:  # noqa: BLE001
            provider = {}
        cfg = self.config.section("providers.realtime") if self.config.get("providers.realtime") else {}
        merged = {**cfg, **{k: v for k, v in provider.items() if k in {"api_key", "endpoint", "model", "max_sentence_silence"}}}
        return merged

    def capability(self) -> dict[str, Any]:
        reasons: list[str] = []
        if not bool(self.config.get("call.enabled", True)):
            reasons.append("通话已在设置中关闭")
        rt = self._realtime_config()
        if not str(rt.get("api_key") or "").strip():
            reasons.append("未配置实时语音 API Key（继承自主对话或单独填写）")
        if not str(rt.get("model") or "").strip() or "realtime" not in str(rt.get("model") or "").lower():
            reasons.append("实时语音模型名需包含 realtime")
        if not str(rt.get("endpoint") or "").startswith("wss://"):
            reasons.append("实时语音 endpoint 必须是 wss://")
        if not self.tts.is_configured():
            reasons.append("TTS 未配置，无法合成通话语音")
        if self.active is not None:
            reasons.append("当前正在通话中")
        return {"available": not reasons, "reasons": reasons}

    # ---------- 启动 ----------
    async def start(self) -> dict[str, Any]:
        cap = self.capability()
        if not cap["available"]:
            raise CallError("；".join(cap["reasons"]))
        # 与聊天互斥：取消进行中的聊天轮次
        try:
            await self.chat.cancel()
        except Exception:  # noqa: BLE001
            pass
        call_id = str(uuid.uuid4())
        record = CallRecord(call_id=call_id, started_at=now_iso())
        self.active = record
        rt = self._realtime_config()
        transport = (
            self.transport_factory()
            if self.transport_factory is not None
            else QwenRealtimeTransport(str(rt["endpoint"]), str(rt["api_key"]), str(rt["model"]))
        )
        self._transport = transport
        try:
            await transport.connect()
            await self._send_session_update(transport)
            await self.audio_io.start_capture()
            self._task = asyncio.create_task(self._receive_loop(record, transport), name=f"call-{call_id[:8]}")
            self._limit_task = asyncio.create_task(self._time_limit_loop(record), name=f"call-limit-{call_id[:8]}")
        except Exception:
            self.active = None
            await self._cleanup(transport)
            raise
        await self.events.emit("call.started", call_id=call_id)
        return {"call_id": call_id}

    async def _send_session_update(self, transport: RealtimeTransport) -> None:
        rt = self._realtime_config()
        tz = str(self.config.get("world.timezone") or "Asia/Shanghai")
        from ..core.timeutil import local_now, to_local_iso

        prompt = self.prompts.render(
            "realtime_call_prompt",
            address_instruction=self.preferences.address_instruction(),
            call_started_at=local_now(tz).strftime("%Y-%m-%d %H:%M"),
            character_name=self.prompts.character_name,
            character_persona=self.prompts.character_persona,
            conversation_history=self.maintenance.render_conversation_history(tz_name=tz),
            memory_pool="（可在需要时调用 lookup_call_memory 查询长期记忆）",
            speaking_style=self.prompts.speaking_style,
            user_preferences={**self.preferences.effective(), "说明": GUIDANCE},
            user_profile=self.maintenance.profile() or "（暂无画像）",
        )
        await transport.send_json(
            {
                "type": "session.update",
                "session": {
                    "modalities": ["text"],
                    "instructions": prompt,
                    "input_audio_format": "pcm16",
                    "input_audio_transcription": {"model": "qwen3-asr-flash-realtime"},
                    "turn_detection": {"type": "server_vad", "silence_duration_ms": int(rt.get("max_sentence_silence") or 500)},
                    "tools": [
                        {
                            "type": "function",
                            "name": "lookup_call_memory",
                            "description": "查询与当前话题相关的长期记忆",
                            "parameters": {"type": "object", "properties": {"query": {"type": "string"}}, "required": ["query"]},
                        }
                    ],
                },
            }
        )

    # ---------- 音频上行 ----------
    async def push_audio(self, pcm16_chunk: bytes) -> None:
        """由音频采集回调调用：把 16kHz 单声道 PCM16 上行到实时服务。"""
        if self.active is None or self._transport is None or self._muted:
            return
        if not pcm16_chunk:
            return
        await self._transport.send_json(
            {"type": "input_audio_buffer.append", "audio": base64.b64encode(pcm16_chunk).decode("ascii")}
        )

    def set_muted(self, muted: bool) -> None:
        self._muted = bool(muted)

    # ---------- 事件循环 ----------
    async def _receive_loop(self, record: CallRecord, transport: RealtimeTransport) -> None:
        try:
            while self.active is record:
                try:
                    event = await asyncio.wait_for(transport.recv_json(), timeout=float(self.config.get("call.idle_prompt_seconds", 8) or 8) * 3)
                except asyncio.TimeoutError:
                    continue
                await self._handle_event(record, transport, event)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001
            if self.active is record:
                log.warning("通话接收循环结束：%s", exc)
                record.outcome = "error"
                await self._finish(record, error=str(exc)[:200])

    async def _handle_event(self, record: CallRecord, transport: RealtimeTransport, event: dict[str, Any]) -> None:
        kind = str(event.get("type") or "")
        if kind in {"response.text.delta", "response.audio_transcript.delta"}:
            delta = event.get("delta") or (event.get("response") or {}).get("delta")
            if isinstance(delta, str):
                self._assistant_buffer.append(delta)
            return
        if kind in {"response.text.done", "response.audio_transcript.done"}:
            text = event.get("text")
            if isinstance(text, str) and text.strip():
                self._assistant_buffer = [text]
            return
        if kind == "response.done":
            await self._flush_assistant(record, transport)
            return
        if kind == "conversation.item.input_audio_transcription.completed":
            transcript = str(event.get("transcript") or "").strip()
            if transcript:
                record.turns.append({"role": "user", "text": transcript})
                record.transcript.append({"role": "user", "text": transcript})
                await self.events.emit("call.transcript", call_id=record.call_id, role="user", text=transcript)
            return
        if kind == "input_audio_buffer.speech_started":
            if bool(self.config.get("call.auto_interrupt", True)):
                self._assistant_buffer.clear()
                self._llm_buffer = ""
                try:
                    await transport.send_json({"type": "response.cancel"})
                except Exception:  # noqa: BLE001
                    pass
                await self.audio_io.stop_playback()
                await self.events.emit("call.playback_stopped", call_id=record.call_id)
            return
        if kind == "response.function_call_arguments.done":
            await self._handle_function_call(transport, event)
            return
        if kind == "error":
            message = event.get("error") or event.get("message") or "实时语音服务返回错误"
            if isinstance(message, dict):
                message = message.get("message") or message
            await self.events.emit("call.error", call_id=record.call_id, error=str(message)[:200])

    async def _handle_function_call(self, transport: RealtimeTransport, event: dict[str, Any]) -> None:
        if event.get("name") != "lookup_call_memory":
            return
        try:
            args = json.loads(event.get("arguments") or "{}")
            query = str(args.get("query") or "")
            recalled = await self.memory.recall(query, limit=5)
            output = recalled.render() or "没有找到相关记忆。"
        except Exception as exc:  # noqa: BLE001
            output = f"记忆查询失败：{type(exc).__name__}"
        call_id = event.get("call_id") or ""
        await transport.send_json(
            {
                "type": "conversation.item.create",
                "item": {"type": "function_call_output", "call_id": call_id, "output": output[:4000]},
            }
        )
        await transport.send_json({"type": "response.create"})

    async def _flush_assistant(self, record: CallRecord, transport: RealtimeTransport) -> None:
        text = "".join(self._assistant_buffer).strip()
        self._assistant_buffer = []
        if not text or self.active is not record:
            return
        for line in text.splitlines():
            line = line.strip()
            if not line:
                continue
            tone_label = "中性"
            body = line
            if line.startswith("[") and "]" in line:
                tone_label, body = line[1:].split("]", 1)
            expression, tts_tone = self.tone_mapper.map(tone_label)
            body = body.strip()
            if not body:
                continue
            record.turns.append({"role": "assistant", "text": body})
            record.transcript.append({"role": "assistant", "text": body})
            await self.events.emit("call.message", call_id=record.call_id, role="assistant", text=body, tone=tts_tone, expression=expression)
            sound = build_sound_content(body)
            if sound and self.tts.is_configured():
                try:
                    synth = await self.tts.synthesize(sound, tts_tone)
                    pcm = self._to_pcm16(synth.audio.data, synth.audio.fmt)
                    if pcm:
                        await self.audio_io.play_pcm16(pcm, int(self.config.get("call.output_sample_rate", 24000)))
                except Exception as exc:  # noqa: BLE001
                    log.info("通话 TTS 失败：%s", exc)
                    await self.events.emit("call.tts_error", call_id=record.call_id, error=str(exc)[:200])

    def _to_pcm16(self, data: bytes, fmt: str) -> bytes:
        """把 TTS 音频转为 24kHz 单声道 PCM16（wav 直接解析；其他格式尝试用 QtMultimedia 解码或要求 WAV）。"""
        if fmt == "wav":
            try:
                import io
                import wave

                with wave.open(io.BytesIO(data), "rb") as reader:
                    channels = reader.getnchannels()
                    frames = reader.readframes(reader.getnframes())
                    rate = reader.getframerate()
                    sample_width = reader.getsampwidth()
                if sample_width != 2:
                    return b""
                if channels == 2:
                    import array

                    samples = array.array("h")
                    samples.frombytes(frames)
                    frames = samples[::2].tobytes()
                target = int(self.config.get("call.output_sample_rate", 24000))
                if rate != target:
                    import numpy as np

                    audio = np.frombuffer(frames, dtype=np.int16).astype(np.float32)
                    n_out = int(len(audio) * target / rate)
                    if n_out <= 0:
                        return b""
                    x_old = np.linspace(0, 1, len(audio), endpoint=False)
                    x_new = np.linspace(0, 1, n_out, endpoint=False)
                    frames = np.interp(x_new, x_old, audio).astype(np.int16).tobytes()
                return frames
            except Exception:  # noqa: BLE001
                return b""
        return b""

    async def _time_limit_loop(self, record: CallRecord) -> None:
        limit = float(self.config.get("call.time_limit_seconds", 1800) or 1800)
        warning = float(self.config.get("call.time_limit_warning_seconds", 30) or 30)
        try:
            if limit > warning >= 0:
                await asyncio.sleep(limit - warning)
                if self.active is record:
                    await self.events.emit("call.warning", call_id=record.call_id, text="通话时间快到了，我们很快就要结束啦。")
                await asyncio.sleep(min(warning, 30))
            else:
                await asyncio.sleep(limit)
            if self.active is record:
                await self.hangup("time_limit")
        except asyncio.CancelledError:
            raise

    # ---------- 结束 ----------
    async def hangup(self, reason: str = "user_hangup") -> dict[str, Any]:
        record = self.active
        if record is None:
            return {"ended": False}
        if self._limit_task is not None:
            self._limit_task.cancel()
            self._limit_task = None
        if self._task is not None and not self._task.done():
            self._task.cancel()
        return await self._finish(record, error=None, reason=reason)

    async def _finish(self, record: CallRecord, *, error: str | None, reason: str = "completed") -> dict[str, Any]:
        if record.ended:
            return {"ended": True, "call_id": record.call_id}
        record.ended = True
        self.active = None
        transport = self._transport
        self._transport = None
        await self._cleanup(transport)
        ended_at = now_iso()
        started = time.monotonic()
        try:
            await self.audio_io.stop_capture()
        except Exception:  # noqa: BLE001
            pass
        summary = ""
        if record.turns and bool(self.config.get("call.summary_enabled", True)) and self.llm.is_configured("assist", require_key=False):
            try:
                turns_text = "\n".join(f"{'用户' if t['role']=='user' else '洛天依'}：{t['text']}" for t in record.turns[-60:])
                prompt = self.prompts.render("call_summary_prompt", completed_turns=turns_text)
                summary = (await self.llm.chat([{"role": "user", "content": prompt}], provider="assist", temperature=0.3, max_tokens=300)).strip()[:400]
            except Exception as exc:  # noqa: BLE001
                log.info("通话摘要生成失败：%s", exc)
        duration_ms = 0
        try:
            from ..core.timeutil import parse_iso

            start_dt = parse_iso(record.started_at)
            end_dt = parse_iso(ended_at)
            if start_dt and end_dt:
                duration_ms = max(0, int((end_dt - start_dt).total_seconds() * 1000))
        except Exception:  # noqa: BLE001
            duration_ms = 0
        try:
            self.db.insert(
                "call_records",
                {
                    "id": record.call_id,
                    "started_at": record.started_at,
                    "ended_at": ended_at,
                    "duration_ms": duration_ms,
                    "outcome": "error" if error else ("cancelled" if reason != "completed" and not record.turns else "completed"),
                    "summary": summary or None,
                    "transcript_json": json.dumps(record.transcript, ensure_ascii=False),
                    "error": error,
                    "created_at": ended_at,
                },
            )
        except Exception as exc:  # noqa: BLE001
            log.warning("通话记录保存失败：%s", exc)
        if record.turns:
            # 把通话结论作为一条可见的聊天记录（不写入长期记忆）
            try:
                self.db.insert(
                    "messages",
                    {
                        "id": str(uuid.uuid4()),
                        "role": "assistant",
                        "kind": "call",
                        "content": f"通话结束 · {duration_ms // 1000} 秒" + (f"\n{summary}" if summary else ""),
                        "round_id": None,
                        "meta_json": json.dumps({"call_id": record.call_id, "duration_ms": duration_ms, "summary": summary}, ensure_ascii=False),
                        "created_at": ended_at,
                    },
                )
            except Exception:  # noqa: BLE001
                pass
        await self.events.emit(
            "call.ended",
            call_id=record.call_id,
            duration_ms=duration_ms,
            summary=summary,
            reason=reason,
            error=error,
        )
        return {"ended": True, "call_id": record.call_id, "duration_ms": duration_ms, "summary": summary}

    async def _cleanup(self, transport: RealtimeTransport | None) -> None:
        if self._limit_task is not None:
            self._limit_task.cancel()
            self._limit_task = None
        if (
            self._task is not None
            and not self._task.done()
            and self.active is None
            and self._task is not asyncio.current_task()
        ):
            self._task.cancel()
        self._task = None
        if transport is not None:
            try:
                await transport.close()
            except Exception:  # noqa: BLE001
                pass

    async def shutdown(self) -> None:
        if self.active is not None:
            await self.hangup("shutdown")
        if self._limit_task is not None:
            self._limit_task.cancel()
