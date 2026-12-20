from __future__ import annotations

import json

import pytest

from luotianyi.config import Config, build_default_config
from luotianyi.core.db import Database
from luotianyi.maintenance import (
    MaintenanceService,
    apply_profile_changes,
    ensure_singletons,
)
from luotianyi.memory import MemoryService, MemoryStore
from luotianyi.prompts import PromptLibrary
from tests.fakes import ScriptedLLM

from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def _add_message(db: Database, role: str, content: str, seq: int | None = None, created_at: str | None = None) -> None:
    import uuid

    db.insert(
        "messages",
        {
            "id": str(uuid.uuid4()),
            "role": role,
            "kind": "text",
            "content": content,
            "created_at": created_at or "2026-12-20T06:00:00+00:00",
        },
    )


def _service(db: Database, llm: ScriptedLLM, **overrides) -> MaintenanceService:
    raw = build_default_config()
    for key, value in overrides.items():
        section, option = key.split(".", 1)
        raw[section][option] = value
    cfg = Config(raw)
    ensure_singletons(db)
    memory = MemoryService(MemoryStore(db, cfg), llm, cfg)  # type: ignore[arg-type]
    return MaintenanceService(db, llm, memory, cfg, PromptLibrary(ROOT / "assets"))  # type: ignore[arg-type]


def test_profile_changes_require_user_quote_and_unique_old() -> None:
    current = "用户是钢琴教师，喜欢猫"
    recent = ["[2026-12-20] 用户：搞反了，钢琴教师是我妈妈，我是翻译", "[2026-12-20] 角色：原来是这样呀"]
    response = json.dumps(
        {
            "correct": [{"old": "钢琴教师", "new": "翻译", "quote": "钢琴教师是我妈妈，我是翻译"}],
            "add": [{"new": "母亲是钢琴教师", "quote": "钢琴教师是我妈妈"}],
        },
        ensure_ascii=False,
    )
    merged, required, corrected = apply_profile_changes(response, current, recent)
    assert merged == "用户是翻译，喜欢猫。母亲是钢琴教师"
    assert corrected == "用户是翻译，喜欢猫"
    assert required
    # 角色说的话不能作为证据
    bad = json.dumps({"correct": [], "add": [{"new": "用户喜欢狗", "quote": "原来是这样呀"}]}, ensure_ascii=False)
    with pytest.raises(ValueError, match="引文"):
        apply_profile_changes(bad, current, recent)
    # 旧值必须唯一
    bad_old = json.dumps({"correct": [{"old": "猫", "new": "狗", "quote": "猫"}], "add": []}, ensure_ascii=False)
    with pytest.raises(ValueError):
        apply_profile_changes(bad_old, current, recent)


def test_apply_profile_changes_no_update() -> None:
    merged, _, corrected = apply_profile_changes("无需更新", "旧画像", [])
    assert merged == "" and corrected == "旧画像"


@pytest.mark.asyncio
async def test_summary_compaction_keeps_recent_and_versions(db: Database) -> None:
    llm = ScriptedLLM(["这是新的总结：用户聊了小笼包和音乐会。"])
    service = _service(db, llm, **{"memory.raw_context_limit": 5, "memory.keep_recent": 2})
    for i in range(7):
        _add_message(db, "user" if i % 2 == 0 else "assistant", f"消息{i}")
    assert service.needs_compaction() is True
    ok = await service.compact_if_needed()
    assert ok is True
    state = service.context_state()
    assert state["summary"] == "这是新的总结：用户聊了小笼包和音乐会。"
    assert state["summary_version"] == 1
    covered_seq = state["summary_covered_seq"]
    covered_count = db.scalar("SELECT COUNT(*) FROM messages WHERE seq <= ?", (covered_seq,))
    assert covered_count == 5
    assert db.scalar("SELECT COUNT(*) FROM messages") == 7
    # 再次调用未超过阈值（只剩2条未覆盖，总计<=5）不压缩
    assert service.needs_compaction() is False
    assert await service.compact_if_needed() is False
    assert len(llm.calls) == 1
    # 渲染历史包含总结 + 未覆盖的最近两条
    rendered = service.render_conversation_history()
    assert "以往总结" in rendered and "消息6" in rendered and "消息0" not in rendered


@pytest.mark.asyncio
async def test_summary_failure_keeps_old_summary_and_progress(db: Database) -> None:
    llm = ScriptedLLM([RuntimeError("llm down")])
    service = _service(db, llm, **{"memory.raw_context_limit": 3, "memory.keep_recent": 1})
    for i in range(5):
        _add_message(db, "user", f"消息{i}")
    assert await service.compact_if_needed() is False
    state = service.context_state()
    assert state["summary"] == "" and state["summary_covered_seq"] == 0 and state["summary_version"] == 0


@pytest.mark.asyncio
async def test_profile_update_validates_and_persists_with_version(db: Database) -> None:
    response = json.dumps(
        {"correct": [], "add": [{"new": "用户喜欢小笼包", "quote": "我最喜欢吃小笼包"}]},
        ensure_ascii=False,
    )
    llm = ScriptedLLM([response])
    service = _service(db, llm)
    _add_message(db, "user", "你好呀，我最喜欢吃小笼包。")
    _add_message(db, "assistant", "小笼包确实很好吃呢。")
    profile = await service.update_profile(force=True)
    assert profile == "用户喜欢小笼包"
    row = service.profile_row()
    assert row["description"] == "用户喜欢小笼包" and row["version"] == 1
    assert service.context_state()["profile_covered_seq"] > 0
    # 没有新消息时不调用模型
    assert await service.update_profile(force=True) is None


@pytest.mark.asyncio
async def test_profile_update_invalid_quote_keeps_old(db: Database) -> None:
    db.execute("UPDATE user_profile SET description='旧画像', version=3 WHERE id=1")
    bad = json.dumps({"correct": [], "add": [{"new": "用户是医生", "quote": "我其实是医生"}]}, ensure_ascii=False)
    service = _service(db, ScriptedLLM([bad]))
    _add_message(db, "user", "今天天气真好")
    assert await service.update_profile(force=True) is None
    assert service.profile() == "旧画像"
    assert service.profile_row()["version"] == 3


@pytest.mark.asyncio
async def test_profile_truncates_over_limit_via_sentence_order(db: Database) -> None:
    long_existing = "用户喜欢音乐和唱歌" + "。" + "用户喜欢吃小笼包和火锅" + "。" + "用户住在上海"
    db.execute("UPDATE user_profile SET description=? WHERE id=1", (long_existing,))
    add = "用户最近在学习弹吉他并且每天坚持练习"
    response = json.dumps({"correct": [], "add": [{"new": add, "quote": "我最近一直在学弹吉他，每天都练习"}]}, ensure_ascii=False)
    # 第二次调用为压缩排序：优先保留受保护的新增句，再保留旧句
    llm = ScriptedLLM([response, json.dumps({"order": [3, 0, 1, 2]})])
    service = _service(db, llm, **{"memory.profile_limit": 40})
    _add_message(db, "user", "我最近一直在学弹吉他，每天都练习")
    profile = await service.update_profile(force=True)
    assert profile is not None and len(profile) <= 40
    assert "吉他" in profile


@pytest.mark.asyncio
async def test_run_cycle_respects_round_counter(db: Database) -> None:
    add = json.dumps({"correct": [], "add": [{"new": "用户喜欢猫", "quote": "我喜欢猫"}]}, ensure_ascii=False)
    llm = ScriptedLLM([add])
    service = _service(db, llm, **{"memory.profile_every_rounds": 2})
    _add_message(db, "user", "我喜欢猫")
    assert service.note_round_completed() == 1
    result = await service.run_cycle()
    assert result["profile_updated"] is False and len(llm.calls) == 0
    assert service.note_round_completed() == 2
    result = await service.run_cycle()
    assert result["profile_updated"] is True
    assert service.profile() == "用户喜欢猫"
    assert service.context_state()["profile_updated_rounds"] == 0
