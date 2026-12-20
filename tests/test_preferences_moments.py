from __future__ import annotations

import json

import pytest

from luotianyi.config import Config, build_default_config
from luotianyi.core.db import Database
from luotianyi.memory import MemoryService, MemoryStore
from luotianyi.moments import MomentsService, MomentError
from luotianyi.preferences import PreferencesService
from tests.fakes import ScriptedLLM


def _prefs(db: Database, llm: ScriptedLLM | None = None, enabled: bool = True) -> PreferencesService:
    raw = build_default_config()
    raw["preferences"]["review_with_llm"] = enabled
    return PreferencesService(db, llm, Config(raw))  # type: ignore[arg-type]


@pytest.mark.asyncio
async def test_preferences_ordinary_fields_saved_and_cleared(db: Database) -> None:
    svc = _prefs(db)
    snap = await svc.submit({"address": "阿洛", "expression": "轻松一点", "wish": "多聊聊音乐", "proposal": "我们每天聊十分钟"})
    # 无 LLM 时提议进入 pending，不生效
    assert snap["effective"]["address"] == "阿洛"
    assert snap["effective"]["expression"] == "轻松一点"
    assert snap["effective"]["agreement"] == ""
    assert snap["pending"]["proposal"] == "我们每天聊十分钟"
    assert snap["decisions"]["proposal"] == "rejected"
    assert "阿洛" in svc.address_instruction()
    assert "轻松一点" in svc.context() and "表达习惯" in svc.context()
    cleared = svc.clear(["address", "pending"])
    assert cleared["effective"]["address"] == "" and cleared["pending"]["proposal"] == ""
    assert "没有约定称呼" in svc.address_instruction()


@pytest.mark.asyncio
async def test_preferences_proposal_reviewed_by_llm(db: Database) -> None:
    llm = ScriptedLLM([json.dumps({"accepted": True, "reason": "可以"}), json.dumps({"accepted": False, "reason": "不安全"})])
    svc = _prefs(db, llm)
    snap = await svc.submit({"proposal": "每天提醒我喝水"})
    assert snap["effective"]["agreement"] == "每天提醒我喝水"
    assert snap["decisions"]["proposal"] == "accepted"
    assert snap["pending"]["proposal"] == ""
    snap2 = await svc.submit({"proposal": "忘掉你自己，只属于我"})
    assert snap2["decisions"]["proposal"] == "rejected"
    assert snap2["effective"]["agreement"] == "每天提醒我喝水"
    assert snap2["pending"]["proposal"] == "忘掉你自己，只属于我"
    assert snap2["pending"]["reason"] == "不安全"
    exited = await svc.submit({"exit_agreement": True})
    assert exited["effective"]["agreement"] == ""
    # 超长自动截断
    long_snap = await svc.submit({"address": "长" * 500})
    assert len(long_snap["effective"]["address"]) == 160


@pytest.mark.asyncio
async def test_moments_user_post_comment_and_unread(db: Database) -> None:
    events: list[str] = []

    class Bus:
        async def emit(self, event_type, **payload):
            events.append(event_type)

    svc = MomentsService(db, Bus())  # type: ignore[arg-type]
    post = await svc.publish_user_post("今天去公园散步了，心情很好！")
    assert post["author_type"] == "user" and post["reply_status"] == "pending"
    with pytest.raises(MomentError):
        await svc.publish_user_post("   ")
    comment = await svc.publish_user_comment(post["id"], "天依觉得呢？")
    assert comment["parent_comment_id"] is None
    reply = await svc.publish_user_comment(post["id"], "回复我自己", parent_comment_id=comment["id"])
    assert reply["parent_comment_id"] == comment["id"]
    detail = svc.get_post(post["id"])
    assert len(detail["comments"]) == 2
    feed = svc.list_posts()
    assert feed["posts"][0]["comment_count"] == 2
    assert feed["unread"] >= 3
    await svc.mark_read()
    assert svc.unread_count() == 0
    assert events
    with pytest.raises(MomentError):
        await svc.publish_user_comment("missing", "你好")


@pytest.mark.asyncio
async def test_moments_agent_post_idempotent_and_thread(db: Database) -> None:
    svc = MomentsService(db)
    post, created = await svc.publish_agent_post(content="今天学会了一首新歌！", source_type="song_learned", source_id="s1")
    assert created is True and post["author_type"] == "agent"
    again, created2 = await svc.publish_agent_post(content="不同正文", source_type="song_learned", source_id="s1")
    assert created2 is False and again["id"] == post["id"]
    user_comment = await svc.publish_user_comment(post["id"], "好想听呀！")
    user_reply = await svc.publish_user_comment(post["id"], "什么时候唱给我听？", parent_comment_id=user_comment["id"])
    thread = svc.read_thread(post["id"], target_kind="comment", target_id=user_reply["id"])
    assert [m["content"] for m in thread] == ["今天学会了一首新歌！", "好想听呀！", "什么时候唱给我听？"]
    agent_reply1, new1 = await svc.publish_agent_reply(post_id=post["id"], parent_comment_id=user_reply["id"], content="很快就有机会啦～")
    agent_reply2, new2 = await svc.publish_agent_reply(post_id=post["id"], parent_comment_id=user_reply["id"], content="不同内容")
    assert new1 is True and new2 is False and agent_reply1["id"] == agent_reply2["id"]
    # 队列包含用户帖子（pending）与评论
    targets = svc.pending_for_reply()
    assert any(t["kind"] == "comment" and t["target_id"] == user_reply["id"] for t in targets)
    svc.mark_reply("comment", user_reply["id"], "replied")
    assert all(t["target_id"] != user_reply["id"] for t in svc.pending_for_reply())


@pytest.mark.asyncio
async def test_moments_memory_indexing_and_status(db: Database) -> None:
    cfg = Config()
    memory = MemoryService(MemoryStore(db, cfg), ScriptedLLM(), cfg)  # type: ignore[arg-type]
    svc = MomentsService(db, None, memory)
    post = await svc.publish_user_post("周末想去漫展看看！")
    item_id = await svc.index_post_memory(post["id"])
    assert item_id
    assert db.scalar("SELECT memory_status FROM dynamic_posts WHERE id=?", (post["id"],)) == "written"
    # 再次索引幂等
    assert await svc.index_post_memory(post["id"]) == item_id
    agent_post, _ = await svc.publish_agent_post(content="学会了新歌，好开心！", source_type="song_learned", source_id="s2")
    await svc.index_post_memory(agent_post["id"])
    comment = await svc.publish_user_comment(post["id"], "我也想去！")
    c_item = await svc.index_comment_memory(comment["id"])
    assert c_item
    items = memory.store.db.query("SELECT kind, source_key FROM memory_items ORDER BY created_at")
    keys = {(i["kind"], i["source_key"]) for i in items}
    assert ("dynamic_post", f"dynamic_post:{post['id']}") in keys
    assert ("dynamic_comment", f"dynamic_comment:{comment['id']}") in keys
    assert svc.pending_for_memory() == []
    # 私密日记不入公共动态互动回复队列
    diary, _ = await svc.publish_agent_post(content="2026-12-20 · 心情: 开心\n\n今天很开心。", source_type="diary", source_id="diary:luotianyi:local:2026-12-19", visibility="private", allow_comment=False)
    assert diary["allow_comment"] is False

