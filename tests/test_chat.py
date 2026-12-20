from __future__ import annotations

import asyncio
import json
from pathlib import Path

import pytest

from luotianyi.chat import ChatService
from luotianyi.config import Config, build_default_config
from luotianyi.core.db import Database
from luotianyi.core.events import EventBus
from luotianyi.maintenance import MaintenanceService
from luotianyi.memory import MemoryService, MemoryStore
from luotianyi.preferences import PreferencesService
from luotianyi.prompts import PromptLibrary
from tests.fakes import ScriptedLLM, ScriptedTTS

ROOT = Path(__file__).resolve().parent.parent


def _build(db: Database, llm, tts=None, **overrides) -> tuple[ChatService, EventBus, list[dict]]:
    raw = build_default_config()
    for key, value in overrides.items():
        section, option = key.split(".", 1)
        raw[section][option] = value
    cfg = Config(raw)
    events = EventBus()
    captured: list[dict] = []
    events.subscribe(captured.append)
    prompts = PromptLibrary(ROOT / "assets")
    memory = MemoryService(MemoryStore(db, cfg), llm, cfg, events)
    maintenance = MaintenanceService(db, llm, memory, cfg, prompts, events)
    prefs = PreferencesService(db, llm, cfg, events)
    chat = ChatService(db, llm, tts or ScriptedTTS(), memory, maintenance, prefs, prompts, cfg, events)
    return chat, events, captured


@pytest.mark.asyncio
async def test_chat_streams_reply_persists_and_writes_memory(db: Database) -> None:
    llm = ScriptedLLM([["[欣喜]你好呀！", "今天也要开开心心的哦～"]])
    tts = ScriptedTTS()
    chat, _, captured = _build(db, llm, tts)
    result = await chat.send_text("天依，你好！")
    await chat.wait_idle()
    assert result["round_id"]
    history = chat.list_messages()["messages"]
    assert [m["role"] for m in history] == ["user", "assistant"]
    reply = history[1]
    assert "你好呀" in reply["content"] and reply["tone"] == "happy" and reply["expression"] == "卖萌"
    types = [e["type"] for e in captured]
    assert "chat.user_message" in types and "chat.message" in types and "chat.round_done" in types
    assert any(e["type"] == "tts.ready" for e in captured)
    assert len(tts.calls) == 1
    # 已经保存为轮次记忆
    items = db.query("SELECT * FROM memory_items ORDER BY created_at")
    assert {i["kind"] for i in items} == {"chat_user", "chat_character"}
    assert items[1]["content"].startswith("你好呀") and "今天也要开开心心的哦" in items[1]["content"]
    round_row = db.query_one("SELECT * FROM chat_rounds WHERE id=?", (result["round_id"],))
    assert round_row["status"] == "completed" and round_row["memory_state"] == "pending"
    done = [e for e in captured if e["type"] == "chat.round_done"][0]
    assert done["status"] == "completed" and done["interrupted"] is False


@pytest.mark.asyncio
async def test_new_message_cancels_previous_round_and_preserves_prefix(db: Database) -> None:
    class SlowLLM(ScriptedLLM):
        def __init__(self) -> None:
            super().__init__()
            self.stream_count = 0

        async def chat_stream(self, messages, *, provider="chat", **kwargs):
            self.calls.append({"kind": "stream", "provider": provider, "messages": messages})
            self.stream_count += 1
            if self.stream_count == 1:
                yield "[欣喜]第一句先说出来吧！"
                await asyncio.sleep(30)
                yield "不该出现的第二句。"
            else:
                yield "[温柔]这一轮好好回答你哦～"

    llm = SlowLLM()
    chat, _, captured = _build(db, llm, ScriptedTTS())
    first = await chat.send_text("第一句话")
    for _ in range(100):
        if any(e["type"] == "chat.message" for e in captured):
            break
        await asyncio.sleep(0.02)
    second = await chat.send_text("第二句话")
    await chat.wait_idle()
    done_events = [e for e in captured if e["type"] == "chat.round_done"]
    assert len(done_events) == 2
    first_done = next(e for e in done_events if e["round_id"] == first["round_id"])
    assert first_done["status"] == "interrupted" and first_done["interrupted"] is True
    rows = db.query("SELECT * FROM messages WHERE round_id=? AND role='assistant' ORDER BY seq", (first["round_id"],))
    assert [r["content"] for r in rows] == ["第一句先说出来吧！"]
    second_rows = db.query("SELECT * FROM messages WHERE round_id=? ORDER BY seq", (second["round_id"],))
    assert [r["role"] for r in second_rows] == ["user", "assistant"]
    assert "好好回答你" in second_rows[1]["content"]
    # 中断轮次也写入了正式前缀记忆
    items = db.query("SELECT content FROM memory_items WHERE round_id=? AND kind='chat_character'", (first["round_id"],))
    assert len(items) == 1 and items[0]["content"] == "第一句先说出来吧！"


@pytest.mark.asyncio
async def test_llm_failure_without_draft_saves_fallback_excluded_from_memory(db: Database) -> None:
    llm = ScriptedLLM([RuntimeError("upstream down")])
    chat, _, captured = _build(db, llm)
    await chat.send_text("你好")
    await chat.wait_idle()
    rows = db.query("SELECT * FROM messages ORDER BY seq")
    assert len(rows) == 2
    assert rows[1]["role"] == "assistant" and rows[1]["is_fallback"] == 1
    assert "抱歉" in rows[1]["content"]
    mem = db.query("SELECT kind FROM memory_items")
    assert [m["kind"] for m in mem] == ["chat_user"]
    assert any(e["type"] == "chat.error" for e in captured)
    done = [e for e in captured if e["type"] == "chat.round_done"][0]
    assert done["status"] == "failed"


@pytest.mark.asyncio
async def test_tts_failure_keeps_text_and_emits_error(db: Database) -> None:
    llm = ScriptedLLM([["[中性]这是一句够长的回答哦！"]])
    tts = ScriptedTTS(fail=True)
    chat, _, captured = _build(db, llm, tts)
    await chat.send_text("你好")
    await chat.wait_idle()
    assert len(db.query("SELECT * FROM messages WHERE role='assistant'")) == 1
    error = [e for e in captured if e["type"] == "tts.error"]
    assert error and "tts down" in error[0]["error"]
    row = db.query_one("SELECT audio_error FROM messages WHERE role='assistant'")
    assert "tts down" in row["audio_error"]


@pytest.mark.asyncio
async def test_welcome_messages_only_on_empty_database(db: Database) -> None:
    chat, _, captured = _build(db, ScriptedLLM(), ScriptedTTS(configured=False))
    await chat.ensure_welcome()
    messages = chat.list_messages()["messages"]
    assert len(messages) == 2 and all(m["kind"] == "welcome" for m in messages)
    chat2, _, _ = _build(db, ScriptedLLM(), ScriptedTTS(configured=False))
    await chat2.ensure_welcome()
    assert len(chat2.list_messages()["messages"]) == 2


@pytest.mark.asyncio
async def test_recall_memory_injected_into_prompt(db: Database) -> None:
    llm = ScriptedLLM([["[中性]我记得你喜欢吃小笼包呀，我们一起聊聊吧！"]])
    chat, _, _ = _build(db, llm)
    await chat.memory.write_item(
        kind="chat_user", content="用户最爱吃小笼包，每个周末都会去吃。", speaker="user", source_key="chat_round:old:user", round_id="old"
    )
    await chat.send_text("今天又想吃小笼包了")
    await chat.wait_idle()
    stream_calls = [c for c in llm.calls if c["kind"] == "stream"]
    rendered = stream_calls[0]["messages"][1]["content"]
    assert "小笼包" in rendered and "每个周末" in rendered
    assert "本轮称呼规则" in rendered


@pytest.mark.asyncio
async def test_empty_input_rejected(db: Database) -> None:
    chat, _, _ = _build(db, ScriptedLLM())
    with pytest.raises(ValueError):
        await chat.send_text("   ")
