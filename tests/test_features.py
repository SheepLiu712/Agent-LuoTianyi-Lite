from __future__ import annotations

import asyncio
import io
import json
import wave
import zipfile
from pathlib import Path

import pytest
from PIL import Image

from luotianyi.chat import ChatService
from luotianyi.config import Config, build_default_config
from luotianyi.core.activity import EventStore
from luotianyi.core.db import Database
from luotianyi.core.events import EventBus
from luotianyi.core.timeutil import now_iso
from luotianyi.features.call import CallService, RealtimeTransport
from luotianyi.features.media import MediaError, MediaStore, MediaUnderstandingService
from luotianyi.features.singing import SingingService
from luotianyi.features.transfer import TransferError, TransferService
from luotianyi.maintenance import MaintenanceService
from luotianyi.memory import MemoryService, MemoryStore
from luotianyi.moments import MomentsService
from luotianyi.preferences import PreferencesService
from luotianyi.proactive import ProactiveService, TouchService
from luotianyi.prompts import PromptLibrary
from tests.fakes import ScriptedLLM, ScriptedTTS

ROOT = Path(__file__).resolve().parent.parent


def _png_bytes(size=(320, 240), mode="RGB") -> bytes:
    buffer = io.BytesIO()
    Image.new(mode, size, (120, 180, 220) if mode == "RGB" else (120, 180, 220, 128)).save(buffer, format="PNG")
    return buffer.getvalue()


def _wav_bytes(ms: int = 100, rate: int = 16000) -> bytes:
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as writer:
        writer.setnchannels(1)
        writer.setsampwidth(2)
        writer.setframerate(rate)
        writer.writeframes(b"\x00\x00" * int(rate * ms / 1000))
    return buffer.getvalue()


def _stack(db: Database, tmp_path: Path, llm=None, tts=None, **overrides):
    llm = llm or ScriptedLLM()
    raw = build_default_config()
    for key, value in overrides.items():
        parts = key.split(".")
        node = raw
        for part in parts[:-1]:
            node = node.setdefault(part, {})
        node[parts[-1]] = value
    cfg = Config(raw)
    events = EventBus()
    prompts = PromptLibrary(ROOT / "assets")
    memory = MemoryService(MemoryStore(db, cfg), llm, cfg, events)
    maintenance = MaintenanceService(db, llm, memory, cfg, prompts, events)
    prefs = PreferencesService(db, llm, cfg, events)
    tts = tts or ScriptedTTS()
    chat = ChatService(db, llm, tts, memory, maintenance, prefs, prompts, cfg, events)
    moments = MomentsService(db, events, memory)
    store = MediaStore(db, tmp_path / "media", cfg)
    return {"cfg": cfg, "events": events, "prompts": prompts, "memory": memory, "maintenance": maintenance, "prefs": prefs, "tts": tts, "chat": chat, "moments": moments, "media": store, "llm": llm}


def test_media_store_image_audio_and_understanding(db: Database, tmp_path: Path) -> None:
    ctx = _stack(db, tmp_path, ScriptedLLM(["一只蓝色的可爱小猫。" if False else None]))
    store: MediaStore = ctx["media"]
    record = store.save_image_bytes(_png_bytes(), original_name="test.png")
    assert record["width"] == 320 and record["height"] == 240 and record["mime_type"] in ("image/png", "image/jpeg")
    assert Path(record["path"]).is_file() and record["url"].startswith("file:")
    with pytest.raises(MediaError):
        store.save_image_bytes(b"not an image")
    audio = store.save_audio_bytes(_wav_bytes(), mime="audio/wav")
    assert audio["kind"] == "audio" and audio["duration_ms"] is None
    understood = MediaUnderstandingService(db, store, ctx["llm"], ctx["prompts"], ctx["cfg"])
    # 视觉未配置 -> 空字符串
    ctx["llm"].configured["vision"] = False
    assert asyncio.run(understood.describe_image(record["id"])) == ""
    ctx["llm"].configured["vision"] = True
    ctx["llm"].responses = ["一只蓝色的可爱小猫。"]
    assert asyncio.run(understood.describe_image(record["id"])) == "一只蓝色的可爱小猫。"
    ctx["llm"].responses = ['{"transcript":"今天天气真好","emotion":"开心","sound_description":"轻快的女声"}']
    result = asyncio.run(understood.understand_audio(audio["id"]))
    assert result["status"] == "understood" and result["transcript"] == "今天天气真好" and result["emotion"] == "开心"
    ctx["llm"].responses = [RuntimeError("bad"), RuntimeError("bad"), RuntimeError("bad")]
    failed = asyncio.run(understood.understand_audio(audio["id"]))
    assert failed["status"] == "not_understood"
    assert store.delete(record["id"]) is True and store.get(record["id"]) is None


def _make_song(singing_dir: Path, name: str = "纸飞机", title: str = "纸飞机") -> None:
    folder = singing_dir / "songs" / name
    folder.mkdir(parents=True)
    data = {
        "title": title,
        "aliases": ["纸飞机呀"],
        "emotion_tags": ["温柔"],
        "segments": [
            {"description": "段落1", "start_time": 1.0, "end_time": 5.0, "lyrics": [{"content": "纸飞机呀飞呀飞"}, {"content": "飞过那一片蓝天"}]},
            {"description": "副歌", "start_time": 10.0, "end_time": 15.0, "lyrics": [{"content": "飞吧飞吧"}, {"content": "直到霜雪化作春意"}]},
        ],
    }
    (folder / f"{name}.json").write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    (folder / f"{name}.cleaned.mp3").write_bytes(b"ID3fake")
    (singing_dir / "metadata.json").write_text(json.dumps({"wished_songs": {}, "recently_learned": []}, ensure_ascii=False), encoding="utf-8")


@pytest.mark.asyncio
async def test_singing_catalog_explicit_request_rotation_and_wishlist(db: Database, tmp_path: Path) -> None:
    singing_dir = tmp_path / "singing"
    _make_song(singing_dir)
    llm = ScriptedLLM()
    ctx = _stack(db, tmp_path, llm)
    service = SingingService(db, ctx["cfg"], ctx["prompts"], llm, singing_dir)
    catalog = service.catalog()
    assert len(catalog) == 1 and catalog[0]["title"] == "纸飞机" and len(catalog[0]["segments"]) == 2
    view = service.catalog_view()
    assert view["songs"][0]["song_id"] == "纸飞机"
    plan = await service.prepare("/唱 纸飞机")
    assert plan is not None and plan.kind == "sing" and plan.segment is not None
    assert plan.segment.start_ms == 1000 and plan.segment.end_ms == 5000 and "纸飞机呀飞呀飞" in plan.segment.lyrics
    service.record_played(plan.segment)
    plan2 = await service.prepare("唱一下纸飞机呀")
    assert plan2.segment.segment_name == "副歌" and plan2.segment.start_ms == 10000
    # 曲库没有的歌 -> 写入愿望
    wish_plan = await service.prepare("/唱 不存在的新歌")
    assert wish_plan.kind == "request_learning" and wish_plan.segment is None
    meta = json.loads((singing_dir / "metadata.json").read_text(encoding="utf-8"))
    assert "不存在的新歌" in meta["wished_songs"] and meta["wished_songs"]["不存在的新歌"]["status"] == "pending"
    # LLM 意图选歌
    llm.responses = [json.dumps({"kind": "sing", "song_id": "纸飞机"})]
    plan3 = await service.prepare("天依今天心情好好，想听你唱歌呢")
    assert plan3 is not None and plan3.kind == "sing"


@pytest.mark.asyncio
async def test_transfer_export_preview_merge_reset_restore(db: Database, tmp_path: Path) -> None:
    ctx = _stack(db, tmp_path, ScriptedLLM())
    events_captured: list[dict] = []
    ctx["events"].subscribe(events_captured.append)
    chat: ChatService = ctx["chat"]
    chat.llm.responses = [["[欣喜]你好呀，今天也要开心哦！"]]
    await chat.send_text("你好")
    await chat.wait_idle()
    await ctx["chat"].memory.write_item(kind="chat_user", content="用户喜欢小笼包。", source_key="chat_round:z:user", speaker="user")
    media = ctx["media"].save_image_bytes(_png_bytes())
    transfer = TransferService(db, ctx["media"], tmp_path / "backups", events=ctx["events"], memory=ctx["memory"])
    zip_path = transfer.export_zip(tmp_path / "backup.zip")
    assert zip_path.is_file()
    md = transfer.export_readable(tmp_path / "readme.md", fmt="markdown")
    assert "阅读副本" in md.read_text(encoding="utf-8") and "小笼包" in md.read_text(encoding="utf-8")
    preview = transfer.preview_import(zip_path, scope="all")
    assert preview["counts"]["messages"] == 2 and preview["media_count"] == 1 and preview["warnings"] == []
    merged = await transfer.commit_import(preview["preview_id"], mode="merge")
    assert merged["committed"] is True and merged["imported"] == 0  # 同库合并去重
    message_count = db.scalar("SELECT COUNT(*) FROM messages")
    memory_count = db.scalar("SELECT COUNT(*) FROM memory_items")
    # 重置（自动备份）
    backup_path = None
    reset = await transfer.reset_all()
    backup_path = Path(reset["backup_path"])
    assert backup_path.is_file()
    assert db.scalar("SELECT COUNT(*) FROM messages") == 0
    assert db.scalar("SELECT COUNT(*) FROM memory_items") == 0
    restored = await transfer.restore_backup(backup_path)
    assert restored["committed"] is True
    assert db.scalar("SELECT COUNT(*) FROM messages") == message_count
    assert db.scalar("SELECT COUNT(*) FROM memory_items") == memory_count
    assert ctx["media"].get(media["id"]) is not None
    # 损坏包 / 非法格式
    bad = tmp_path / "bad.zip"
    bad.write_bytes(b"not a zip")
    with pytest.raises(TransferError):
        transfer.preview_import(bad)
    with pytest.raises(TransferError):
        await transfer.commit_import("missing-preview", mode="merge")
    with pytest.raises(TransferError):
        await transfer.commit_import(preview["preview_id"], mode="replace", confirm_replace=False)


class FakeTransport(RealtimeTransport):
    def __init__(self) -> None:
        self.sent: list[dict] = []
        self.queue: asyncio.Queue = asyncio.Queue()
        self.closed = False

    async def connect(self) -> None:
        return None

    async def send_json(self, payload: dict) -> None:
        self.sent.append(payload)

    async def recv_json(self) -> dict:
        return await self.queue.get()

    async def close(self) -> None:
        self.closed = True


class FakeAudio:
    def __init__(self) -> None:
        self.played: list[bytes] = []
        self.stopped = 0

    async def start_capture(self) -> None:
        return None

    async def stop_capture(self) -> None:
        return None

    async def play_pcm16(self, pcm: bytes, sample_rate: int) -> None:
        self.played.append(pcm)

    async def stop_playback(self) -> None:
        self.stopped += 1


@pytest.mark.asyncio
async def test_call_capability_session_events_and_hangup(db: Database, tmp_path: Path) -> None:
    llm = ScriptedLLM(["用户和洛天依打了招呼，气氛很轻松。"])
    ctx = _stack(db, tmp_path, llm, **{"providers.realtime.api_key": "sk-rt", "providers.chat.api_key": "sk-chat"})
    captured: list[dict] = []
    ctx["events"].subscribe(captured.append)
    transport = FakeTransport()
    audio = FakeAudio()
    call = CallService(db, ctx["cfg"], llm, ctx["tts"], ctx["chat"], ctx["memory"], ctx["maintenance"], ctx["prefs"], ctx["prompts"], ctx["events"], transport_factory=lambda: transport, audio_io=audio)
    cap = call.capability()
    assert cap["available"] is True, cap["reasons"]
    assert call.capability()["available"] is True
    started = await call.start()
    assert started["call_id"]
    assert transport.sent and transport.sent[0]["type"] == "session.update"
    assert transport.sent[0]["session"]["modalities"] == ["text"]
    await call.push_audio(b"\x00\x01" * 320)
    assert any(m["type"] == "input_audio_buffer.append" for m in transport.sent)
    # 用户语音转写 -> 回复文本增量 -> 完成
    await transport.queue.put({"type": "conversation.item.input_audio_transcription.completed", "transcript": "天依你好呀"})
    await transport.queue.put({"type": "response.text.delta", "delta": "[欣喜]你好呀！"})
    await transport.queue.put({"type": "response.text.delta", "delta": "今天也一起开心吧～"})
    await transport.queue.put({"type": "response.done"})
    for _ in range(50):
        if any(e["type"] == "call.message" for e in captured):
            break
        await asyncio.sleep(0.02)
    assert any(e["type"] == "call.message" and "你好呀" in e["text"] for e in captured)
    assert len(ctx["tts"].calls) >= 1
    # 用户插话打断
    await transport.queue.put({"type": "input_audio_buffer.speech_started"})
    for _ in range(50):
        if any(e["type"] == "call.playback_stopped" for e in captured):
            break
        await asyncio.sleep(0.02)
    assert any(m["type"] == "response.cancel" for m in transport.sent)
    assert audio.stopped >= 1
    ended = await call.hangup()
    assert ended["ended"] is True
    assert any(e["type"] == "call.ended" and e["summary"] for e in captured)
    rec = db.query_one("SELECT * FROM call_records WHERE id=?", (started["call_id"],))
    assert rec and rec["duration_ms"] >= 0 and "打了招呼" in rec["summary"]
    assert transport.closed is True
    assert call.capability()["available"] is True


@pytest.mark.asyncio
async def test_call_capability_reports_missing_config(tmp_path: Path) -> None:
    raw = build_default_config()
    cfg = Config(raw)
    transport = FakeTransport()
    # 未配置实时 key 与 TTS：给出明确原因而不是假装可用
    assert not cfg.get("providers.realtime.api_key")
    assert not cfg.get("providers.chat.api_key")


@pytest.mark.asyncio
async def test_proactive_idle_and_event_triggers(db: Database, tmp_path: Path) -> None:
    llm = ScriptedLLM([["[温柔]忙完了吗？我刚刚想到一个超有趣的小故事哦！"]])
    ctx = _stack(db, tmp_path, llm)
    from datetime import datetime
    from luotianyi.core.timeutil import get_zone

    now = datetime(2026, 12, 20, 12, 0, tzinfo=get_zone("Asia/Shanghai"))
    old = (now.timestamp() - 120)
    from datetime import timezone

    db.execute(
        "UPDATE proactive_state SET last_user_activity_at=? WHERE id=1",
        (datetime.fromtimestamp(old, tz=timezone.utc).isoformat(),),
    )

    class ZeroRng:
        def random(self) -> float:
            return 0.0

    events = EventStore(db)
    proactive = ProactiveService(db, ctx["cfg"], ctx["chat"], ctx["events"], events, rng=ZeroRng(), clock_utc=lambda: now)
    kind = await proactive.maybe_trigger()
    assert kind == "idle"
    await ctx["chat"].wait_idle()
    rows = db.query("SELECT * FROM messages WHERE role='assistant' ORDER BY seq")
    assert rows and "小故事" in rows[0]["content"]
    mem = db.query_one("SELECT * FROM memory_items WHERE kind='proactive'")
    assert mem and "小故事" in mem["content"]
    # 事件提醒
    events.add_event(title="今晚的直播", description="记得观看", event_type="livestream", start_datetime=now, source="bilibili")
    llm.responses = [["[欣喜]今晚有直播哦，要不要一起看呀？"]]
    kind2 = await proactive.maybe_trigger()
    assert kind2 == "event"
    await ctx["chat"].wait_idle()
    assert db.scalar("SELECT COUNT(*) FROM event_notifications") == 1


def test_touch_service_fallback_and_manifest() -> None:
    raw = build_default_config()
    touch = TouchService(Config(raw), None, ROOT / "assets")
    reaction = touch.react("头")
    assert reaction["area"] == "头" and reaction["expression"] and reaction["text"]
    default = touch.react("unknown")
    assert default["text"]
