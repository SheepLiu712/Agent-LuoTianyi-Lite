from __future__ import annotations

import json
import random
from pathlib import Path

import httpx
import pytest

from luotianyi.config import Config, build_default_config
from luotianyi.core.activity import EventStore
from luotianyi.core.db import Database
from luotianyi.maintenance import ensure_singletons
from luotianyi.memory import MemoryService, MemoryStore
from luotianyi.moments import MomentsService
from luotianyi.prompts import PromptLibrary
from luotianyi.world.tasks_more import (
    AutoSongLearnerTask,
    CitywalkTask,
    QQMusicCredentialRefreshTask,
    SongKnowledgeTask,
    WorkerResult,
    parse_song_page,
    parse_song_titles_from_template,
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


def _services(db: Database, cfg: Config, llm):
    ensure_singletons(db)
    prompts = PromptLibrary(ROOT / "assets")
    memory = MemoryService(MemoryStore(db, cfg), llm, cfg)
    moments = MomentsService(db, None, memory)
    return prompts, memory, moments


def _amap_handler(requests: list[httpx.Request]):
    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        path = request.url.path
        params = dict(request.url.params)
        if "geocode" in path:
            return httpx.Response(200, json={"status": "1", "geocodes": [{"location": "121.47,31.23", "city": "上海市", "province": "上海市", "district": "黄浦区"}]})
        if "place/around" in path:
            return httpx.Response(200, json={"status": "1", "pois": [
                {"id": "p1", "name": "外滩", "type": "风景名胜", "address": "中山东一路", "location": "121.49,31.24"},
                {"id": "p2", "name": "城隍庙", "type": "风景名胜", "address": "方浜中路", "location": "121.49,31.22"},
                {"id": "p3", "name": "小笼包馆", "type": "餐饮服务", "address": "南京路", "location": "121.48,31.23"},
            ]})
        if "place/detail" in path:
            return httpx.Response(200, json={"status": "1", "pois": [{"name": "外滩", "address": "中山东一路", "type": "风景名胜", "biz_ext": {"rating": "4.8"}, "intro": "上海地标"}]})
        if "direction/walking" in path:
            return httpx.Response(200, json={"status": "1", "route": {"paths": [{"distance": "800", "duration": "600", "steps": []}]}})
        return httpx.Response(404, json={"status": "0", "info": "not found"})

    return handler


@pytest.mark.asyncio
async def test_citywalk_probability_sample_and_missing_key(db: Database, tmp_path: Path) -> None:
    llm = ScriptedLLM()
    cfg = _cfg(**{"world.tasks.citywalk.daily_run_probability": 0.0})
    prompts, memory, moments = _services(db, cfg, llm)
    task = CitywalkTask(cfg, db, EventStore(db), memory, moments, llm, prompts, tmp_path / "reports", rng=random.Random(1))
    outcome = await task.run()
    assert outcome.status == "success" and outcome.outcome == "skipped"
    cfg2 = _cfg(**{"world.tasks.citywalk.daily_run_probability": 1.0, "world.tasks.citywalk.amap_key": ""})
    task2 = CitywalkTask(cfg2, db, EventStore(db), memory, moments, llm, prompts, tmp_path / "reports", rng=random.Random(1))
    outcome2 = await task2.run()
    assert outcome2.status == "failed" and "高德 API Key" in outcome2.message


@pytest.mark.asyncio
async def test_citywalk_full_run_writes_report_event_memory_dynamic(db: Database, tmp_path: Path) -> None:
    llm = ScriptedLLM([
        json.dumps({"selected_index": 1}),
        "来到外滩，江风轻轻吹过来，好舒服呀。",
        json.dumps({"selected_index": 2}),
        "这里的小笼包看起来热乎乎的，好想吃一口！",
        "今天在上海散了好久的步，江风和小笼包都超治愈的啦～",
    ])
    cfg = _cfg(
        **{
            "world.tasks.citywalk.daily_run_probability": 1.0,
            "world.tasks.citywalk.amap_key": "test-amap-key",
            "world.tasks.citywalk.min_stops": 2,
            "world.tasks.citywalk.max_stops": 2,
            "world.tasks.citywalk.city": "上海市",
        }
    )
    prompts, memory, moments = _services(db, cfg, llm)
    requests: list[httpx.Request] = []
    client = httpx.AsyncClient(transport=httpx.MockTransport(_amap_handler(requests)))
    task = CitywalkTask(cfg, db, EventStore(db), memory, moments, llm, prompts, tmp_path / "reports", http_client=client, rng=random.Random(42))
    outcome = await task.run()
    assert outcome.status == "success", outcome.message
    assert len(outcome.detail["places"]) == 2
    report_path = Path(outcome.detail["report_path"])
    assert report_path.is_file()
    report = json.loads(report_path.read_text(encoding="utf-8"))
    assert report["dynamic_id"] and "上海" in report["diary_text"]
    assert report["overview"]["total_distance_m"] == 1600
    assert len(report["event_cards"]) == 2 and report["event_cards"][0]["observation"].startswith("来到外滩")
    assert "key=test-amap-key" in str(requests[0].url)
    event = db.query_one("SELECT * FROM events WHERE source='world_citywalk'")
    assert event and event["event_type"] == "travel"
    mem = db.query_one("SELECT * FROM memory_items WHERE kind='citywalk'")
    assert mem and "外滩" in mem["content"] and "小笼包" in mem["content"]
    post = db.query_one("SELECT * FROM dynamic_posts WHERE source_type='citywalk'")
    assert post and post["author_type"] == "agent" and "上海" in post["content"]
    assert db.scalar("SELECT memory_status FROM dynamic_posts WHERE id=?", (post["id"],)) == "written"
    await client.aclose()


def test_song_knowledge_parsers() -> None:
    template = """
    {{歌曲列表
    |洛天依2027年歌曲=yes
    }}
    * [[纸飞机]]
    * [[二月二龙抬头|龙抬头]]
    * [[分类:洛天依歌曲]]
    * [[Template:歌曲信息]]
    """
    titles = parse_song_titles_from_template(template)
    assert "纸飞机" in titles and "二月二龙抬头" in titles
    assert all(not t.startswith(("分类:", "Template:")) for t in titles)
    page = """
    {{歌曲信息
    |歌名=纸飞机
    |演唱=洛天依
    }}
    《纸飞机》是洛天依演唱的一首原创歌曲，由ilem创作。
    == 歌词 ==
    纸飞机呀飞呀飞
    飞过那一片蓝天
    <ref>来源</ref>
    == 其他 ==
    [[分类:洛天依歌曲]]
    """
    intro, lyrics = parse_song_page(page)
    assert "洛天依演唱" in intro
    assert "纸飞机呀飞呀飞" in lyrics and "飞过那一片蓝天" in lyrics
    assert "分类" not in lyrics and "其他" not in lyrics and "<ref>" not in lyrics


@pytest.mark.asyncio
async def test_song_knowledge_task_fetch_write_and_skip_existing(db: Database) -> None:
    llm = ScriptedLLM()
    cfg = _cfg()
    prompts, memory, moments = _services(db, cfg, llm)
    template_text = "{{歌曲列表}}\n* [[纸飞机]]\n"
    song_text = "《纸飞机》是洛天依演唱的一首原创歌曲。\n== 歌词 ==\n纸飞机呀飞呀飞\n飞过那一片蓝天\n"
    calls: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        params = dict(request.url.params)
        calls.append(params)
        if params.get("page") == "Template:洛天依/2026":
            # 适配当前年份（测试运行时年份）
            return httpx.Response(200, json={"parse": {"wikitext": {"*": template_text}}})
        if params.get("page") == "纸飞机":
            return httpx.Response(200, json={"parse": {"wikitext": {"*": song_text}}})
        return httpx.Response(200, json={"error": {"code": "missingtitle", "info": "缺少页面"}})

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    task = SongKnowledgeTask(cfg, db, memory, llm, prompts, client=client)
    outcome = await task.run()
    assert outcome.status == "success" and outcome.detail["written"] == 1
    row = db.query_one("SELECT * FROM knowledge_songs WHERE name='纸飞机'")
    assert row and "洛天依演唱" in row["introduction"] and "纸飞机呀飞呀飞" in row["lyrics"]
    mem = db.query_one("SELECT * FROM memory_items WHERE kind='song'")
    assert mem and "纸飞机" in mem["content"]
    outcome2 = await task.run()
    assert outcome2.outcome == "skipped" and outcome2.detail["skipped_existing"] == 1
    await client.aclose()


@pytest.mark.asyncio
async def test_song_knowledge_task_network_failure_returns_failed(db: Database) -> None:
    llm = ScriptedLLM()
    cfg = _cfg()
    prompts, memory, moments = _services(db, cfg, llm)

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(500, text="err")

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    task = SongKnowledgeTask(cfg, db, memory, llm, prompts, client=client)
    outcome = await task.run()
    assert outcome.status == "failed" and "VCPedia" in outcome.message
    await client.aclose()


@pytest.mark.asyncio
async def test_auto_song_learner_no_pending_and_missing_components(db: Database, tmp_path: Path) -> None:
    llm = ScriptedLLM()
    cfg = _cfg(**{"world.tasks.auto_song_learner.resource_dir": "", "world.tasks.auto_song_learner.song_learner_dir": ""})
    prompts, memory, moments = _services(db, cfg, llm)
    singing_dir = tmp_path / "singing"
    task = AutoSongLearnerTask(cfg, db, EventStore(db), memory, moments, llm, prompts, singing_dir, tmp_path / "qq.json")
    outcome = await task.run()
    assert outcome.outcome == "skipped" and "没有待学" in outcome.message
    (singing_dir).mkdir(parents=True)
    (singing_dir / "metadata.json").write_text(json.dumps({"wished_songs": {"纸飞机": {"safe_name": "纸飞机", "status": "pending", "attempt_count": 0}}, "recently_learned": []}, ensure_ascii=False), encoding="utf-8")
    outcome2 = await task.run()
    assert outcome2.status == "failed" and "资源目录" in outcome2.message and outcome2.detail.get("dependency_unavailable") is True


@pytest.mark.asyncio
async def test_auto_song_learner_worker_flow_segment_then_announce(db: Database, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import importlib.util as importlib_util

    real_find_spec = importlib_util.find_spec
    monkeypatch.setattr(importlib_util, "find_spec", lambda name, *a, **k: object() if name == "qqmusic_api" else real_find_spec(name, *a, **k))
    llm = ScriptedLLM([
        "[00:00.00][verse] 纸飞机呀飞呀飞\n[00:05.00][chorus] 飞过蓝天",
        "今天学会了《纸飞机》呢～好想唱给你听！",
    ])
    cfg = _cfg()
    prompts, memory, moments = _services(db, cfg, llm)
    resource_dir = tmp_path / "res"
    for rel in (
        "msst/configs/model_bs_roformer_ep_317_sdr_12.9755.yaml",
        "msst/pretrain/model_bs_roformer_ep_317_sdr_12.9755.ckpt",
        "msst/configs/model_mel_band_roformer_denoise.yaml",
        "msst/pretrain/dereverb_mel_band_roformer_anvuew_sdr_19.1729.ckpt",
    ):
        (resource_dir / rel).parent.mkdir(parents=True, exist_ok=True)
        (resource_dir / rel).write_text("x", encoding="utf-8")
    learner_dir = tmp_path / "learner"
    (learner_dir).mkdir()
    (learner_dir / "run_song_workflow.py").write_text("# stub\n", encoding="utf-8")
    credential = tmp_path / "qqcred.json"
    credential.write_text("{}", encoding="utf-8")
    singing_dir = tmp_path / "singing"
    song_dir = singing_dir / "songs" / "纸飞机"
    song_dir.mkdir(parents=True)
    (song_dir / "纸飞机.clear.lrc").write_text("[00:00.00]纸飞机呀飞呀飞\n[00:05.00]飞过蓝天\n", encoding="utf-8")
    (song_dir / "纸飞机.json").write_text(json.dumps({"title": "纸飞机", "segments": []}, ensure_ascii=False), encoding="utf-8")
    (song_dir / "纸飞机.cleaned.mp3").write_bytes(b"ID3fake")
    (singing_dir / "metadata.json").write_text(json.dumps({"wished_songs": {"纸飞机": {"safe_name": "纸飞机", "status": "pending", "attempt_count": 0}}, "recently_learned": []}, ensure_ascii=False), encoding="utf-8")
    runs: list[list[str]] = []

    async def fake_runner(args: list[str], cwd: Path, env: dict[str, str], timeout: float) -> WorkerResult:
        runs.append(args)
        if len(runs) == 1:
            return WorkerResult(0, "[SEGMENT] 纸飞机\n", "")
        return WorkerResult(0, "[RESULT] song_name: 纸飞机\n[SUCCESS]\n", "")

    cfg = _cfg(
        **{
            "world.tasks.auto_song_learner.resource_dir": str(resource_dir),
            "world.tasks.auto_song_learner.song_learner_dir": str(learner_dir),
            "world.tasks.auto_song_learner.credential_file": str(credential),
        }
    )
    task = AutoSongLearnerTask(cfg, db, EventStore(db), memory, moments, llm, prompts, singing_dir, credential, runner=fake_runner)
    outcome = await task.run()
    assert outcome.status == "success", outcome.message
    assert outcome.detail["learned"] == ["纸飞机"]
    assert len(runs) == 2 and runs[1][2] == "纸飞机" and "--defer_segmentation" in runs[1]
    assert (song_dir / "纸飞机.llm.lrc").is_file()
    workflow = json.loads((song_dir / "workflow_status.json").read_text(encoding="utf-8"))
    assert workflow["generate_llm_lrc"] is True
    meta = json.loads((singing_dir / "metadata.json").read_text(encoding="utf-8"))
    assert meta["wished_songs"]["纸飞机"]["status"] == "learned"
    assert "纸飞机" in meta["recently_learned"]
    assert db.scalar("SELECT COUNT(*) FROM events WHERE event_type='new_song' AND source='world_song_learner'") == 1
    assert db.scalar("SELECT COUNT(*) FROM dynamic_posts WHERE source_type='song_learned'") == 1
    fact = db.query_one("SELECT * FROM memory_items WHERE kind='accepted_fact'")
    assert fact and "纸飞机" in fact["content"]


@pytest.mark.asyncio
async def test_auto_song_learner_worker_failure_updates_attempts(db: Database, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import importlib.util as importlib_util

    real_find_spec = importlib_util.find_spec
    monkeypatch.setattr(importlib_util, "find_spec", lambda name, *a, **k: object() if name == "qqmusic_api" else real_find_spec(name, *a, **k))
    llm = ScriptedLLM()
    cfg = _cfg()
    prompts, memory, moments = _services(db, cfg, llm)
    resource_dir = tmp_path / "res"
    for rel in (
        "msst/configs/model_bs_roformer_ep_317_sdr_12.9755.yaml",
        "msst/pretrain/model_bs_roformer_ep_317_sdr_12.9755.ckpt",
        "msst/configs/model_mel_band_roformer_denoise.yaml",
        "msst/pretrain/dereverb_mel_band_roformer_anvuew_sdr_19.1729.ckpt",
    ):
        (resource_dir / rel).parent.mkdir(parents=True, exist_ok=True)
        (resource_dir / rel).write_text("x", encoding="utf-8")
    learner_dir = tmp_path / "learner"
    learner_dir.mkdir()
    (learner_dir / "run_song_workflow.py").write_text("# stub\n", encoding="utf-8")
    credential = tmp_path / "qqcred.json"
    credential.write_text("{}", encoding="utf-8")
    singing_dir = tmp_path / "singing"
    singing_dir.mkdir()
    (singing_dir / "metadata.json").write_text(json.dumps({"wished_songs": {"不存在的歌": {"safe_name": "不存在的歌", "status": "pending", "attempt_count": 2}}, "recently_learned": []}, ensure_ascii=False), encoding="utf-8")

    async def failing_runner(args, cwd, env, timeout):
        return WorkerResult(2, "", "[SONGLEARNER_ERROR] code=SL020 step=download message=未找到歌曲\n")

    cfg = _cfg(
        **{
            "world.tasks.auto_song_learner.resource_dir": str(resource_dir),
            "world.tasks.auto_song_learner.song_learner_dir": str(learner_dir),
            "world.tasks.auto_song_learner.credential_file": str(credential),
        }
    )
    task = AutoSongLearnerTask(cfg, db, EventStore(db), memory, moments, llm, prompts, singing_dir, credential, runner=failing_runner)
    outcome = await task.run()
    assert outcome.status == "failed" and "SL020" in outcome.message
    meta = json.loads((singing_dir / "metadata.json").read_text(encoding="utf-8"))
    entry = meta["wished_songs"]["不存在的歌"]
    assert entry["attempt_count"] == 3 and entry["status"] == "abandoned" and "未找到歌曲" in entry["failure_reason"]


@pytest.mark.asyncio
async def test_qq_credential_refresh_missing_file_and_sdk(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    cfg = _cfg(**{"world.tasks.qq_music_credential_refresh.credential_file": ""})
    task = QQMusicCredentialRefreshTask(cfg, tmp_path / "missing.json")
    outcome = await task.run()
    assert outcome.status == "success" and outcome.outcome == "skipped"
    cred = tmp_path / "qq.json"
    cred.write_text(json.dumps({"musickey_create_time": 0, "key_expires_in": 1}), encoding="utf-8")
    import importlib.util as importlib_util

    real_find_spec = importlib_util.find_spec
    monkeypatch.setattr(importlib_util, "find_spec", lambda name, *a, **k: None if name == "qqmusic_api" else real_find_spec(name, *a, **k))
    task2 = QQMusicCredentialRefreshTask(cfg, cred)
    outcome2 = await task2.run()
    assert outcome2.status == "failed" and "qqmusic-api-python" in outcome2.message
    # 未临期则不刷新
    import time

    cred.write_text(json.dumps({"musickey_create_time": time.time(), "key_expires_in": 999999999}), encoding="utf-8")
    monkeypatch.setattr(importlib_util, "find_spec", lambda name, *a, **k: object())
    outcome3 = await task2.run()
    assert outcome3.status == "success" and outcome3.detail["refreshed"] is False
