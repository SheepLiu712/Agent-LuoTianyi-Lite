from __future__ import annotations

import json
from datetime import date, datetime, timedelta
from pathlib import Path

import httpx
import pytest

from luotianyi.config import Config, build_default_config
from luotianyi.core.activity import EventStore
from luotianyi.core.db import Database
from luotianyi.maintenance import ensure_singletons
from luotianyi.memory import MemoryService, MemoryStore
from luotianyi.moments import MomentsService
from luotianyi.preferences import PreferencesService
from luotianyi.prompts import PromptLibrary
from luotianyi.world.tasks_core import (
    BiliDynamicFetcherTask,
    DiaryTask,
    DynamicInteractionTask,
    ExpiredEventCleanupTask,
)
from tests.fakes import ScriptedLLM

ROOT = Path(__file__).resolve().parent.parent


def _cfg(**patch) -> Config:
    raw = build_default_config()
    raw["providers"]["assist"].update({"base_url": "https://a.test/v1", "api_key": "k", "model": "m"})
    for dotted, value in patch.items():
        parts = dotted.split(".")
        node = raw
        for part in parts[:-1]:
            node = node.setdefault(part, {})
        node[parts[-1]] = value
    return Config(raw)


def test_event_store_add_dedupe_and_purge(db: Database) -> None:
    store = EventStore(db)
    tz = "Asia/Shanghai"
    today = datetime.now().astimezone().date()
    # 过期事件：end < today
    old_start = datetime.combine(today - timedelta(days=1), datetime.min.time())
    old_end = datetime.combine(today + timedelta(days=2), datetime.max.time())
    old_id, created = store.add_event(title="旧活动", event_type="concert", start_datetime=old_start, end_datetime=old_end, source="bilibili", tz_name=tz)
    assert created is True
    # 当日结束的保留
    keep_id, _ = store.add_event(title="今天结束", event_type="general", start_datetime=datetime.combine(today - timedelta(days=1), datetime.min.time()), end_datetime=datetime.combine(today, datetime.max.time()), source="bilibili", tz_name=tz)
    # 仅 start：start+1天 < today 才清；昨天开始的保留
    start_only_old, _ = store.add_event(title="仅开始-旧", event_type="general", start_datetime=datetime.combine(today - timedelta(days=3), datetime.min.time()), source="bilibili", tz_name=tz)
    # 同标题同日更新而不新增，刷新 end 后不过期
    updated_id, created2 = store.add_event(title="旧活动", description="改期到未来", event_type="concert", start_datetime=datetime.combine(today + timedelta(days=1), datetime.min.time()) + timedelta(hours=19), source="bilibili", tz_name=tz)
    assert created2 is False and updated_id == old_id
    # 再来一个真正过期的
    stale_id, _ = store.add_event(title="过期2", event_type="general", start_datetime=datetime.combine(today - timedelta(days=4), datetime.min.time()), end_datetime=datetime.combine(today - timedelta(days=3), datetime.max.time()), source="world_citywalk", tz_name=tz)
    user_id, _ = store.add_event(title="用户纪念日过期", start_datetime=datetime.combine(today - timedelta(days=10), datetime.min.time()), source="user", tz_name=tz)
    recurring_id, _ = store.add_event(title="重复节日", date_mmdd="01-01", is_recurring=True, source="system")
    purged = store.purge_expired(today=today, tz_name=tz)
    assert purged == 2  # stale + start_only_old
    assert db.scalar("SELECT is_active FROM events WHERE id=?", (stale_id,)) == 0
    assert db.scalar("SELECT is_active FROM events WHERE id=?", (start_only_old,)) == 0
    assert db.scalar("SELECT is_active FROM events WHERE id=?", (old_id,)) == 1  # 被更新到未来
    assert db.scalar("SELECT is_active FROM events WHERE id=?", (keep_id,)) == 1
    assert db.scalar("SELECT is_active FROM events WHERE id=?", (user_id,)) == 1
    assert db.scalar("SELECT is_active FROM events WHERE id=?", (recurring_id,)) == 1
    # 幂等
    assert store.purge_expired(today=today, tz_name=tz) == 0


def test_event_store_holidays_and_due_events(db: Database) -> None:
    store = EventStore(db)
    inserted = store.ensure_holidays(2026)
    assert inserted >= 8
    due = store.due_events(tz_name="Asia/Shanghai", limit=5)
    assert isinstance(due, list)
    # 手动添加今天到期事件
    store.add_event(title="今晚测试直播", description="记得来看", event_type="livestream", start_datetime=datetime.now().astimezone(), source="bilibili")
    due = store.due_events(tz_name="Asia/Shanghai", limit=5)
    target = [e for e in due if e["title"] == "今晚测试直播"]
    assert target
    store.mark_notified(target[0]["id"], target[0]["_trigger_key"])
    due2 = store.due_events(tz_name="Asia/Shanghai", limit=5)
    assert all(e["title"] != "今晚测试直播" for e in due2)


@pytest.mark.asyncio
async def test_cleanup_task(db: Database) -> None:
    cfg = _cfg()
    store = EventStore(db)
    store.add_event(title="过期任务", source="bilibili", start_datetime=datetime.now().astimezone() - timedelta(days=5), end_datetime=datetime.now().astimezone() - timedelta(days=3))
    task = ExpiredEventCleanupTask(cfg, store)
    outcome = await task.run()
    assert outcome.status == "success" and outcome.detail["purged"] == 1


def _bili_payload(items: list[dict]) -> dict:
    return {"code": 0, "message": "0", "data": {"items": items}}


def _bili_item(dyn_id: str, text: str, ts: int, pinned: bool = False) -> dict:
    return {
        "id_str": dyn_id,
        "modules": {
            "module_tag": {"text": "置顶" if pinned else ""},
            "module_author": {"pub_ts": ts},
            "module_dynamic": {"desc": {"text": text}, "major": None},
        },
    }


@pytest.mark.asyncio
async def test_bili_task_fetch_parse_dedupe_and_cache(db: Database, tmp_path: Path) -> None:
    cfg = _cfg(**{"world.tasks.bili_dynamic_fetcher.bilibili_uid": "12345"})
    prompts = PromptLibrary(ROOT / "assets")
    llm = ScriptedLLM([
        json.dumps([{"event_type": "concert", "title": "洛天依2027新年演唱会", "description": "新年演唱会", "start_time": "2027-01-01T19:00:00", "end_time": "2027-01-01T21:00:00"}], ensure_ascii=False)
    ])
    ts = int(datetime(2026, 12, 1, 12, 0).timestamp())
    items = [
        _bili_item("2", "置顶旧动态：感谢大家", ts + 100, pinned=True),
        _bili_item("1", "2027年1月1日将举办新年演唱会，记得来呀！", ts),
        _bili_item("0", "更早的旧动态", ts - 100),
    ]
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(200, json=_bili_payload(items))

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    db.execute("INSERT INTO kv(key, value) VALUES('bili_seen:12345', ?)", (json.dumps(["1"]),))
    task = BiliDynamicFetcherTask(cfg, db, EventStore(db), llm, prompts, client=client)
    outcome = await task.run()
    assert outcome.status == "success"
    assert outcome.detail["fetched"] == 1
    assert outcome.detail["created"] == 1
    events = db.query("SELECT * FROM events WHERE source='bilibili'")
    assert len(events) == 1 and events[0]["title"] == "洛天依2027新年演唱会" and events[0]["event_type"] == "concert"
    seen = json.loads(db.scalar("SELECT value FROM kv WHERE key='bili_seen:12345'"))
    assert seen[0] == "2" and "0" not in seen  # 置顶旧动态被跳过但仍记入 seen；更早的停止
    # 再次运行无新动态
    outcome2 = await task.run()
    assert outcome2.status == "success" and outcome2.detail["fetched"] == 0
    assert len(requests) == 2
    await client.aclose()


@pytest.mark.asyncio
async def test_bili_task_http_error_fails_and_cookie_file_sent(db: Database, tmp_path: Path) -> None:
    cfg = _cfg()
    cookie = tmp_path / "cookie.txt"
    cookie.write_text("SESSDATA=abc; bili_jct=xyz", encoding="utf-8")
    cfg = _cfg(**{"world.tasks.bili_dynamic_fetcher.cookie_file": str(cookie)})
    prompts = PromptLibrary(ROOT / "assets")
    captured: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        captured.append(request)
        return httpx.Response(412, text="blocked")

    llm = ScriptedLLM()
    llm.configured["assist"] = False
    task = BiliDynamicFetcherTask(cfg, db, EventStore(db), llm, prompts, client=httpx.AsyncClient(transport=httpx.MockTransport(handler)))
    with pytest.raises(Exception, match="412"):
        await task.run()
    assert "SESSDATA=abc" in captured[0].headers["cookie"]
    assert captured[0].url.params["host_mid"] == "36081646"


@pytest.mark.asyncio
async def test_diary_task_skips_without_material_and_writes_previous_day(db: Database) -> None:
    cfg = _cfg()
    prompts = PromptLibrary(ROOT / "assets")
    ensure_singletons(db)
    llm = ScriptedLLM(["心情：开心\n\n今天和你聊了好多有趣的事，心里暖暖的。真希望明天也能一起说说话。"])
    memory = MemoryService(MemoryStore(db, cfg), llm, cfg)
    prefs = PreferencesService(db, llm, cfg)
    moments = MomentsService(db, None, memory)
    task = DiaryTask(cfg, db, llm, moments, prompts, prefs)
    # 没有前一日素材 -> 业务跳过
    skipped = await task.run()
    assert skipped.status == "success" and skipped.outcome == "skipped"
    # 添加前一日一条用户消息
    from luotianyi.core.timeutil import local_now

    yesterday = (local_now("Asia/Shanghai").date() - timedelta(days=1))
    created = datetime(yesterday.year, yesterday.month, yesterday.day, 12, 0, tzinfo=local_now("Asia/Shanghai").tzinfo)
    db.insert("messages", {"id": "m-y", "role": "user", "kind": "text", "content": "今天去看了演唱会，好开心！", "created_at": created.astimezone(tz=None).astimezone(__import__("datetime").timezone.utc).isoformat(), "is_ephemeral": 0, "history_only": 0})
    outcome = await task.run()
    assert outcome.status == "success" and outcome.detail["created"] is True
    post = db.query_one("SELECT * FROM dynamic_posts WHERE source_type='diary'")
    assert post["visibility"] == "private" and post["allow_comment"] == 0
    assert yesterday.isoformat() in post["content"] and "心情: 开心" in post["content"]
    assert db.scalar("SELECT memory_status FROM dynamic_posts WHERE id=?", (post["id"],)) == "written"
    # 同日重复不重写
    again = await task.run()
    assert again.outcome == "skipped"


@pytest.mark.asyncio
async def test_dynamic_interaction_replies_and_memories_pending_targets(db: Database) -> None:
    cfg = _cfg()
    ensure_singletons(db)
    prompts = PromptLibrary(ROOT / "assets")
    llm = ScriptedLLM([
        json.dumps({"should_reply": True, "reply": "公园散步一定很舒服吧～我好羡慕呀。"}, ensure_ascii=False),
        json.dumps({"should_reply": False, "reply": ""}, ensure_ascii=False),
    ])
    memory = MemoryService(MemoryStore(db, cfg), llm, cfg)
    prefs = PreferencesService(db, llm, cfg)
    moments = MomentsService(db, None, memory)
    post = await moments.publish_user_post("今天去公园散步了，风很舒服！")
    comment = await moments.publish_user_comment(post["id"], "下次要不要一起去呀？")
    task = DynamicInteractionTask(cfg, moments, llm, prompts, prefs)
    outcome = await task.run()
    assert outcome.status == "success"
    assert outcome.detail["reply"]["replied"] == 1
    assert outcome.detail["reply"]["ignored"] == 1
    assert outcome.detail["memory"]["written"] == 2
    replies = db.query("SELECT * FROM dynamic_comments WHERE author_type='agent'")
    assert len(replies) == 1 and "公园散步" in replies[0]["content"]
    assert db.scalar("SELECT reply_status FROM dynamic_posts WHERE id=?", (post["id"],)) == "replied"
    assert db.scalar("SELECT reply_status FROM dynamic_comments WHERE id=?", (comment["id"],)) == "ignored"
    assert db.scalar("SELECT memory_status FROM dynamic_posts WHERE id=?", (post["id"],)) == "written"
    # 后续运行无待处理目标 -> skipped
    outcome2 = await task.run()
    assert outcome2.outcome == "skipped"


@pytest.mark.asyncio
async def test_dynamic_interaction_without_llm_marks_failed_for_retry(db: Database) -> None:
    raw = build_default_config()
    cfg = Config(raw)
    ensure_singletons(db)
    prompts = PromptLibrary(ROOT / "assets")
    llm = ScriptedLLM()
    llm.configured["assist"] = False
    memory = MemoryService(MemoryStore(db, cfg), llm, cfg)
    prefs = PreferencesService(db, llm, cfg)
    moments = MomentsService(db, None, memory)
    await moments.publish_user_post("没有模型时先排队")
    task = DynamicInteractionTask(cfg, moments, llm, prompts, prefs)
    outcome = await task.run()
    assert outcome.status == "failed" and "未配置辅助模型" in outcome.message
    # 记忆仍然写入正本（不依赖 LLM）
    assert db.scalar("SELECT memory_status FROM dynamic_posts") == "written"
