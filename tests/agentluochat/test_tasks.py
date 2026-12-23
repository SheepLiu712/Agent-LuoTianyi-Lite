from __future__ import annotations

import asyncio
import json
from datetime import datetime, timedelta, timezone

import pytest

from agentluo_lite.interaction.social.moments import MomentError
from tests.agentluochat.conftest import configure_one_key, make_core

BEIJING = timezone(timedelta(hours=8))


def _beijing_ms(y, m, d, hh, mm, ss=0) -> str:
    return datetime(y, m, d, hh, mm, ss, tzinfo=BEIJING).astimezone(timezone.utc).isoformat(timespec="seconds")


@pytest.mark.asyncio
async def test_dynamic_reply_ignore_failure_and_memory_separation(paths, backend) -> None:
    core = make_core(paths, backend)
    try:
        await configure_one_key(core)
        await core.save_preferences({"relationship": "家人", "address": "阿漂", "expression": "俏皮"})
        post = await core.publish_post("今天看到了很漂亮的晚霞！")
        comment = await core.comment(post["id"], "晚霞像橘子汽水一样。")
        # 尚未检查前：新内容待处理；未读提示只统计天依自己的新回复
        assert core.moments.unread_count() == 0
        assert {t["kind"] for t in core.moments.pending_for_reply()} == {"post", "comment"}
        assert core.moments.pending_for_memory(10, 20)  # 记忆写入与回复分离

        backend.function_responses.append(json.dumps({"should_reply": True, "reply": "晚霞和汽水都很甜呀～"}, ensure_ascii=False))
        backend.function_responses.append(json.dumps({"should_reply": False, "reply": ""}, ensure_ascii=False))
        counts = await core.dynamic.run_once()
        assert counts["replied"] == 1 and counts["ignored"] == 1 and counts["failed"] == 0
        assert counts["memory_written"] == 2

        # 动态回复提示词采用当前偏好称呼
        fn_reqs = [r for r in backend.requests if r["url"].endswith("/chat/completions") and not r["body"].get("stream")]
        assert fn_reqs
        prompt_text = json.dumps(fn_reqs[0]["body"]["messages"], ensure_ascii=False)
        assert "阿漂" in prompt_text and "晚霞" in prompt_text
        assert "家人" in prompt_text and "俏皮" in prompt_text
        # 回复挂在原帖下，或明确不回复记为 ignored
        rows = {p["id"]: p for p in core.chat_db.query("SELECT * FROM dynamic_posts")}
        assert rows[post["id"]]["reply_status"] == "replied"
        assert rows[post["id"]]["memory_status"] == "written"
        comments = {c["id"]: c for c in core.chat_db.query("SELECT * FROM dynamic_comments")}
        assert comments[comment["id"]]["reply_status"] == "ignored"
        agent_comments = [c for c in comments.values() if c["author_type"] == "agent"]
        assert len(agent_comments) == 1 and agent_comments[0]["parent_comment_id"] is None
        assert "晚霞和汽水" in agent_comments[0]["content"]
        # 未读提示 + 打开后清除已读
        assert core.moments.unread_count() == 1
        listed = await core.moments_list()
        assert listed["unread"] == 1 and len(listed["posts"]) == 1
        detail = await core.moment_detail(post["id"])
        assert len(detail["comments"]) == 2
        await core.mark_read()
        assert core.moments.unread_count() == 0
        # 记忆写入动态内容但不包含天依回复；重复检查不重复写入、不重复回复
        memories = core.memory.list_items()
        assert {m["kind"] for m in memories} == {"dynamic_post", "dynamic_comment"}
        assert all("晚霞和汽水" not in m["content"] for m in memories)
        calls_before = len([r for r in backend.requests if r["url"].endswith("/chat/completions")])
        counts2 = await core.dynamic.run_once()
        assert counts2["replied"] == 0 and counts2["ignored"] == 0 and counts2["failed"] == 0
        assert len([r for r in backend.requests if r["url"].endswith("/chat/completions")]) == calls_before
        assert len(core.chat_db.query("SELECT * FROM dynamic_comments")) == 2

        # 失败有独立状态且不会无限重试
        post2 = await core.publish_post("这条会处理失败")
        backend.function_responses.append(RuntimeError("model down"))
        counts3 = await core.dynamic.run_once()
        assert counts3["failed"] == 1 and counts3["replied"] == 0
        failed = core.chat_db.query_one("SELECT * FROM dynamic_posts WHERE id=?", (post2["id"],))
        assert failed["reply_status"] == "failed" and failed["reply_error"]
        calls_after_fail = len([r for r in backend.requests if r["url"].endswith("/chat/completions")])
        counts4 = await core.dynamic.run_once()
        assert counts4["failed"] == 0 and counts4["replied"] == 0 and counts4["ignored"] == 0
        assert len([r for r in backend.requests if r["url"].endswith("/chat/completions")]) == calls_after_fail
        # 失败的帖子仍可正常写入记忆
        assert any("这条会处理失败" in m["content"] for m in core.memory.list_items())

        # 功能模型未就绪：新待处理保持 pending，不伪装成已忽略
        await core.save_manual_model("function", base_url="https://other.example/v1")
        post3 = await core.publish_post("功能模型未就绪时的动态")
        counts5 = await core.dynamic.run_once()
        assert counts5.get("skipped") == 1 and counts5["ignored"] == 0 and counts5["replied"] == 0
        pending = core.chat_db.query_one("SELECT * FROM dynamic_posts WHERE id=?", (post3["id"],))
        assert pending["reply_status"] == "pending"
    finally:
        await core.shutdown()


@pytest.mark.asyncio
async def test_diary_threshold_once_comment_forbidden_and_idempotent(paths, backend) -> None:
    clock = {"now": datetime(2026, 3, 1, 21, 0, 0, tzinfo=BEIJING)}
    core = make_core(paths, backend, clock=lambda: clock["now"])
    try:
        await configure_one_key(core)
        await core.save_preferences({"relationship": "家人", "address": "阿漂", "expression": "俏皮", "personality": "爱唱歌", "background": "湖畔长大"})
        await core.start()  # 21 点启动不检查写作

        def add_messages(day: str, count: int, *, prefix: str = "", include_invalid: bool = True) -> None:
            for i in range(count):
                core.chat_db.add_message(
                    id=f"{day}-{prefix}-{i}", role="user" if i % 2 == 0 else "assistant", kind="text",
                    content=f"{prefix}消息{i}", model_content=f"{prefix}消息{i}", status="displayed", created_at=day,
                )
            if include_invalid:
                # 草稿（accepted）与导入只读材料都不计入当天正式消息数
                core.chat_db.add_message(id=f"{day}-draft", role="assistant", kind="text", content="草稿", status="accepted", created_at=day)
                core.chat_db.add_message(id=f"{day}-ro", role="user", kind="text", content="只读旧料", status="displayed", read_only=1, created_at=day)
                core.chat_db.add_message(id=f"{day}-ho", role="assistant", kind="text", content="历史镜像", status="displayed", history_only=1, created_at=day)

        day1 = "2026-03-01T12:00:00+08:00"
        add_messages(day1, 49)
        # 22 点前即使达标（49 未达标）不写；先到 22 点再检查仍不足 50
        clock["now"] = datetime(2026, 3, 1, 22, 0, 0, tzinfo=BEIJING)
        assert await core.diary.on_messages_changed() == []
        assert not [r for r in backend.requests if r["url"].endswith("/chat/completions")]

        # 加入第 50 条正式消息 → 尝试一次并发布
        core.chat_db.add_message(
            id="day1-50", role="user", kind="text", content="第五十条正式消息", model_content="第五十条正式消息",
            status="displayed", created_at=day1,
        )
        backend.function_responses.append("心情：开心\n正文：今天和大家聊了好多好多，心里暖暖的。")
        clock["now"] = datetime(2026, 3, 1, 22, 30, 0, tzinfo=BEIJING)
        results = await core.diary.on_messages_changed()
        assert len(results) == 1 and results[0]["status"] == "published" and results[0]["date"] == "2026-03-01"
        post_id = results[0]["post_id"]
        post = await core.moment_detail(post_id)
        assert post["source_type"] == "diary" and post["allow_comment"] is False and post["author_type"] == "agent"
        assert "2026-03-01" in post["content"] and "暖暖" in post["content"]
        # 日记提示词带当前称呼偏好
        fn_reqs = [r for r in backend.requests if r["url"].endswith("/chat/completions")]
        assert "阿漂" in json.dumps(fn_reqs[-1]["body"]["messages"], ensure_ascii=False)
        assert "家人" in json.dumps(fn_reqs[-1]["body"]["messages"], ensure_ascii=False)
        assert "俏皮" in json.dumps(fn_reqs[-1]["body"]["messages"], ensure_ascii=False)
        # 日记进入记忆（kind=diary），但不可评论
        assert any(m["kind"] == "diary" for m in core.memory.list_items())
        with pytest.raises(MomentError):
            await core.comment(post_id, "想评论日记")
        model_calls = len([r for r in backend.requests if r["url"].endswith("/chat/completions")])

        # 当天写成后不追加、不重复：再加 10 条并多次触发时钟/消息检查
        add_messages("2026-03-01T23:00:00+08:00", 10, prefix="more-", include_invalid=False)
        clock["now"] = datetime(2026, 3, 1, 23, 10, 0, tzinfo=BEIJING)
        assert await core.diary.on_messages_changed() == []
        assert await core.diary.check() == []
        assert len([r for r in backend.requests if r["url"].endswith("/chat/completions")]) == model_calls
        assert len(core.chat_db.query("SELECT * FROM dynamic_posts WHERE source_type='diary'")) == 1

        # 并发触发（消息提交与时钟同时）只生成一篇
        clock["now"] = datetime(2026, 3, 2, 22, 5, 0, tzinfo=BEIJING)
        add_messages("2026-03-02T12:00:00+08:00", 50, prefix="d2-")
        backend.function_responses.append("今天也很充实。")
        await asyncio.gather(core.diary.on_messages_changed(), core.diary.check(), core.diary.on_messages_changed())
        diaries = core.chat_db.query("SELECT * FROM dynamic_posts WHERE source_type='diary' AND source_id='diary:2026-03-02'")
        assert len(diaries) == 1 and "充实" in diaries[0]["content"]
    finally:
        await core.shutdown()


@pytest.mark.asyncio
async def test_diary_next_day_retry_once_and_no_third_day_catchup(paths, backend) -> None:
    clock = {"now": datetime(2026, 4, 10, 22, 30, 0, tzinfo=BEIJING)}
    core = make_core(paths, backend, clock=lambda: clock["now"])
    try:
        await configure_one_key(core)
        day = "2026-04-10T12:00:00+08:00"
        for i in range(50):
            core.chat_db.add_message(
                id=f"n-{i}", role="user" if i % 2 == 0 else "assistant", kind="text",
                content=f"当天消息{i}", model_content=f"当天消息{i}", status="displayed", created_at=day,
            )
        # 当晚尝试失败：记录已尝试、状态 failed
        backend.function_responses.append(RuntimeError("diary model down"))
        first = await core.diary.on_messages_changed()
        assert len(first) == 1 and first[0]["status"] == "failed"
        state = core.chat_db.query_one("SELECT * FROM diary_state WHERE target_date='2026-04-10'")
        assert state["night_attempted"] == 1 and state["status"] == "failed"
        assert core.chat_db.query("SELECT * FROM dynamic_posts WHERE source_type='diary'") == []
        # 当晚不再重复尝试
        assert await core.diary.on_messages_changed() == []

        # 次日首次启动：只补试一次，成功发布 4 月 10 日的日记
        clock["now"] = datetime(2026, 4, 11, 8, 0, 0, tzinfo=BEIJING)
        backend.function_responses.append("补写的日记：昨天虽然有些波折，但也很开心。")
        retried = await core.diary.on_startup()
        assert len(retried) == 1 and retried[0]["status"] == "published" and retried[0]["date"] == "2026-04-10"
        state = core.chat_db.query_one("SELECT * FROM diary_state WHERE target_date='2026-04-10'")
        assert state["next_day_attempted"] == 1 and state["status"] == "published"
        assert len(core.chat_db.query("SELECT * FROM dynamic_posts WHERE source_type='diary' AND source_id='diary:2026-04-10'")) == 1
        calls = len([r for r in backend.requests if r["url"].endswith("/chat/completions")])
        # 再次启动/跨日不重复
        assert await core.diary.on_startup() == []
        clock["now"] = datetime(2026, 4, 12, 8, 0, 0, tzinfo=BEIJING)
        assert await core.diary.on_startup() == []
        assert len([r for r in backend.requests if r["url"].endswith("/chat/completions")]) == calls

        # 第三天起不再补：4 月 12 日达标但当晚失败，4 月 14 日才启动 → 永久跳过
        clock["now"] = datetime(2026, 4, 12, 22, 10, 0, tzinfo=BEIJING)
        for i in range(50):
            core.chat_db.add_message(
                id=f"m-{i}", role="user", kind="text", content=f"四月十二日消息{i}", model_content=f"四月十二日消息{i}",
                status="displayed", created_at="2026-04-12T12:00:00+08:00",
            )
        backend.function_responses.append(RuntimeError("again down"))
        failed = await core.diary.on_messages_changed()
        assert failed and failed[0]["status"] == "failed"
        clock["now"] = datetime(2026, 4, 14, 9, 0, 0, tzinfo=BEIJING)
        assert await core.diary.on_startup() == []
        state = core.chat_db.query_one("SELECT * FROM diary_state WHERE target_date='2026-04-12'")
        assert state["next_day_attempted"] == 0 and state["status"] == "failed"
        assert core.chat_db.query("SELECT * FROM dynamic_posts WHERE source_id='diary:2026-04-12'") == []
    finally:
        await core.shutdown()


@pytest.mark.asyncio
async def test_dynamic_reply_accepts_code_fenced_json_wrapper(paths, backend) -> None:
    core = make_core(paths, backend)
    try:
        await configure_one_key(core)
        await core.publish_post("围栏包装测试")
        backend.function_responses.append(
            "```json\n" + json.dumps({"should_reply": True, "reply": "围栏里的回复也可以哦～"}, ensure_ascii=False) + "\n```"
        )
        counts = await core.dynamic.run_once()
        assert counts["replied"] == 1 and counts["failed"] == 0
        comments = core.chat_db.query("SELECT * FROM dynamic_comments WHERE author_type='agent'")
        assert len(comments) == 1 and "围栏里的回复" in comments[0]["content"]
    finally:
        await core.shutdown()


@pytest.mark.asyncio
async def test_moment_pagination_keeps_posts_from_same_second(paths, backend, monkeypatch):
    core = make_core(paths, backend)
    try:
        monkeypatch.setattr("agentluo_lite.interaction.social.moments._moment_time", lambda: "2026-12-21T10:00:00+00:00")
        for text in ["早安", "午安", "晚安", "好梦"]:
            await core.publish_post(text)
        first = await core.moments_list(limit=2)
        assert first["has_more"]
        last = first["posts"][-1]
        second = await core.moments_list(limit=2, before=(last["created_at"], last["id"]))
        assert not second["has_more"]
        assert second == await core.moments_list(limit=2, before=[last["created_at"], last["id"]])
        with pytest.raises(MomentError, match="游标"):
            await core.moments_list(before=[last["created_at"]])
        assert {p["content"] for p in first["posts"] + second["posts"]} == {"早安", "午安", "晚安", "好梦"}
    finally:
        await core.shutdown()

@pytest.mark.asyncio
async def test_mobile_mark_read_keeps_new_replies_until_their_list_is_visible(paths, backend, monkeypatch):
    core = make_core(paths, backend)
    try:
        # 在同一秒内交错发布、打开动态、收到评论及已读回执。
        ticks = iter(datetime(2026, 12, 21, 10, microsecond=i, tzinfo=timezone.utc) for i in range(1, 20))
        monkeypatch.setattr("agentluo_lite.interaction.social.moments.now_utc", lambda: next(ticks))
        post = await core.publish_post("今天吃什么？")
        await core.moments.publish_agent_reply(post_id=post["id"], content="小笼包！")
        await core.publish_post("更新的动态在首页")
        first = await core.moments_list(limit=1, include_inbox=True)
        assert first["posts"][0]["id"] != post["id"]
        assert first["inbox"][0]["post_content"] == post["content"]
        assert first["inbox"][0]["content"] == "小笼包！"
        assert (await core.mark_read(seen_ids=[]))["unread"] == 1
        assert first["unread"] == 1
        parent = await core.comment(post["id"], "我也想吃。")
        await core.moments.publish_agent_reply(
            post_id=post["id"], parent_comment_id=parent["id"], content="那一起去吧！"
        )
        assert (await core.mark_read(seen_ids=[first["inbox"][0]["key"]]))["unread"] == 2
        second = await core.moments_list(include_inbox=True)
        assert second["inbox"][1]["parent_content"] == parent["content"]
        ids = [entry["key"] for entry in second["inbox"]]
        assert (await core.mark_read(seen_ids=[ids[0], ids[0]]))["unread"] == 2
        assert second["unread"] == 2
        assert (await core.mark_read(seen_ids=ids))["unread"] == 0
        diary, created = await core.moments.publish_diary(target_date="2026-12-21", content="晚安")
        assert created and not diary["allow_comment"]
        third = await core.moments_list(include_inbox=True)
        assert third["unread"] == 1 and third["inbox"][0]["content"] == "晚安"
        assert (await core.mark_read(seen_ids=[ids[0]]))["unread"] == 1
        # 兼容可能携带旧评论开关的外部资料，日记仍一律不可评论。
        core.chat_db.execute("UPDATE dynamic_posts SET allow_comment=1 WHERE id=?", (diary["id"],))
        assert not (await core.moment_detail(diary["id"]))["allow_comment"]
        with pytest.raises(MomentError, match="不允许评论"):
            await core.comment(diary["id"], "私密日记不可评论")
    finally:
        await core.shutdown()
