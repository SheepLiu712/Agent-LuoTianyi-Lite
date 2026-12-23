from __future__ import annotations

import json

import pytest

from agentluo_lite.character.memory.maintenance import MaintenanceService, apply_profile_changes
from agentluo_lite.character.cognition.prompts import PromptLibrary
from tests.agentluochat.conftest import configure_one_key, make_core


def test_strip_code_fence_and_row_meta_wrapper_semantics() -> None:
    from agentluo_lite.infrastructure.textutil import row_meta, strip_code_fence

    assert strip_code_fence("  ```json\n{\"a\": 1}\n```  ") == '{"a": 1}'
    assert strip_code_fence('{"a": 1}') == '{"a": 1}'
    assert strip_code_fence("```\nline1\nline2\n```") == "line1\nline2"
    assert strip_code_fence("") == ""
    assert strip_code_fence("前缀 ```x``` 后缀") == "前缀 ```x``` 后缀"
    assert strip_code_fence(None) == ""
    assert row_meta({"meta_json": '{"image_description": "猫"}'}) == {"image_description": "猫"}
    assert row_meta({"meta_json": "not json"}) == {}
    assert row_meta({"meta_json": "[1, 2]"}) == {}
    assert row_meta({}) == {}
    assert row_meta({"meta_json": None}) == {}


def test_apply_profile_changes_accepts_fenced_json_and_no_update() -> None:
    current = "喜欢猫。住在湖边。"
    recent = ["[2026-03-02] 用户：我现在住在湖边，不对，是山上", "[2026-03-02] 用户：我喜欢猫"]
    payload = {
        "add": [{"new": "喜欢散步", "quote": "我喜欢猫"}],
        "correct": [{"old": "湖边", "new": "山上", "quote": "我现在住在湖边，不对，是山上"}],
    }
    response = "```json\n" + json.dumps(payload, ensure_ascii=False) + "\n```"
    merged, required, corrected = apply_profile_changes(response, current, recent)
    assert corrected == "喜欢猫。住在山上。"
    assert merged == "喜欢猫。住在山上。喜欢散步"
    assert required
    assert apply_profile_changes("NO_UPDATE", current, recent) == ("", set(), current)
    assert apply_profile_changes("无需更新", current, recent) == ("", set(), current)


def test_diary_fence_processing_stays_distinct_from_json_wrapper() -> None:
    from agentluo_lite.character.life.diary import DiaryService
    from agentluo_lite.infrastructure.textutil import strip_code_fence

    raw = "正文前```x```正文后"
    assert DiaryService._format_diary(raw, "2026-03-01") == "正文前正文后"
    assert strip_code_fence(raw) == raw
    raw2 = "```\n心情：平静\n今天很安静。\n```"
    assert DiaryService._format_diary(raw2, "2026-03-01") == "2026-03-01 · 心情: 平静\n\n今天很安静。"


@pytest.mark.asyncio
async def test_maintenance_row_rendering_preserves_roles_and_dates_for_all_callers(paths, backend) -> None:
    core = make_core(paths, backend)
    try:
        await configure_one_key(core)
        db = core.chat_db
        db.add_message(
            id="m-u1", role="user", kind="text", content="第一句", model_content="第一句",
            status="displayed", created_at="2026-03-01T16:30:00+00:00",
        )
        db.add_message(
            id="m-u2", role="user", kind="image", content="[图片]", model_content="", status="displayed",
            created_at="2026-03-01T16:31:00+00:00",
            meta_json=json.dumps({"image_description": "一只猫"}, ensure_ascii=False),
        )
        db.add_message(
            id="m-u3", role="user", kind="image", content="[图片]", model_content="", status="displayed",
            created_at="2026-03-01T16:32:00+00:00", meta_json="{}",
        )
        db.add_message(
            id="m-a1", role="assistant", kind="text", content="晚上好～", model_content="晚上好～",
            status="displayed", created_at="2026-03-01T16:33:00+00:00",
        )

        # 1) render_history：助手标签“洛天依”，日期只取本地日期，方括号后有空格
        history = core.maintenance.render_history()
        assert "[2026-03-02] 用户：第一句" in history
        assert "[2026-03-02] 用户：[图片]：一只猫" in history
        assert "[2026-03-02] 用户：[图片]（未识别）" in history
        assert "[2026-03-02] 洛天依：晚上好～" in history
        assert "角色：" not in history

        # 2) compact_if_needed：摘要材料完整本地时间，方括号后无空格，助手标签“洛天依”
        service = MaintenanceService(
            core.chat_db, core.memory, core.config, core.client, PromptLibrary(paths.resources),
            raw_context_limit=3, keep_recent=0,
        )
        backend.function_responses.append("摘要内容")
        assert await service.compact_if_needed() is True
        summary_req = [r for r in backend.requests if r["url"].endswith("/chat/completions") and not r["body"].get("stream")][-1]
        summary_prompt = summary_req["body"]["messages"][0]["content"]
        assert "[2026-03-02T00:30:00+08:00]用户：第一句" in summary_prompt
        assert "[2026-03-02T00:31:00+08:00]用户：[图片]：一只猫" in summary_prompt
        assert "[2026-03-02T00:32:00+08:00]用户：[图片]（未识别）" in summary_prompt
        assert "[2026-03-02T00:33:00+08:00]洛天依：晚上好～" in summary_prompt
        assert "洛天依：" in summary_prompt

        # 3) update_profile：助手标签“角色”，日期只取本地日期
        db.add_message(
            id="m-u4", role="user", kind="text", content="我喜欢猫", model_content="我喜欢猫",
            status="displayed", created_at="2026-03-01T16:40:00+00:00",
        )
        db.add_message(
            id="m-a2", role="assistant", kind="text", content="喵～", model_content="喵～",
            status="displayed", created_at="2026-03-01T16:41:00+00:00",
        )
        backend.function_responses.append(json.dumps({"add": [], "correct": []}, ensure_ascii=False))
        assert await core.maintenance.update_profile(force=True) is None
        profile_req = [r for r in backend.requests if r["url"].endswith("/chat/completions") and not r["body"].get("stream")][-1]
        profile_prompt = profile_req["body"]["messages"][0]["content"]
        assert "[2026-03-02] 用户：我喜欢猫" in profile_prompt
        assert "[2026-03-02] 角色：喵～" in profile_prompt
        assert "洛天依：" not in profile_prompt.split("最近对话：")[-1]
    finally:
        await core.shutdown()
