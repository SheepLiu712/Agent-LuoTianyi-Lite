from __future__ import annotations

import json

import httpx
import pytest

from luotianyi.config import Config, build_default_config
from luotianyi.core.db import Database
from luotianyi.core.llm import LLMService
from luotianyi.memory import (
    MemoryConflictError,
    MemoryService,
    MemoryStore,
    split_content,
    tokenize,
)


def _cfg(dim: int = 4) -> Config:
    raw = build_default_config()
    raw["providers"]["embedding"].update(
        {"base_url": "https://embed.test/v1", "api_key": "sk-e", "model": "embed-test", "dimensions": dim}
    )
    raw["memory"]["embedding_dimensions"] = dim
    return Config(raw)


class EmbedBot:
    """确定性向量服务：维度=关键词桶，方便断言语义通道。"""

    def __init__(self, mapping: dict[str, list[float]]) -> None:
        self.mapping = mapping
        self.calls: list[list[str]] = []
        self.fail = False

    async def embed(self, texts, **kwargs):
        self.calls.append(list(texts))
        if self.fail:
            raise RuntimeError("embedding down")
        out = []
        for text in texts:
            vec = [0.0, 0.0, 0.0, 0.0]
            for key, weights in self.mapping.items():
                if key in text:
                    vec = [a + b for a, b in zip(vec, weights)]
            if not any(vec):
                vec = [1.0, 0.0, 0.0, 0.0]
            out.append(vec)
        return out

    def is_configured(self, name, **kwargs):
        return True


def _service(db: Database, bot: EmbedBot) -> MemoryService:
    cfg = _cfg()
    store = MemoryStore(db, cfg)
    return MemoryService(store, bot, cfg)  # type: ignore[arg-type]


def test_tokenize_cjk_single_and_bigrams() -> None:
    tokens = tokenize("洛天依爱吃小笼包 ABC123")
    assert "洛" in tokens and "洛天" in tokens and "天依" in tokens
    assert "abc123" in tokens
    assert tokenize("") == []


def test_split_content_deterministic_with_overlap() -> None:
    text = "一二三四五六七八九十" * 30
    chunks = split_content(text, max_chars=100, overlap=10)
    assert len(chunks) > 1
    assert chunks[0] == split_content(text, max_chars=100, overlap=10)[0]
    assert len(split_content("短文本", max_chars=100, overlap=10)) == 1
    assert split_content("   ", max_chars=100, overlap=10) == []


def test_store_source_idempotency_and_conflict(db: Database) -> None:
    store = MemoryStore(db, _cfg())
    item_id, created = store.write_item(kind="chat_user", content="我今天去看了演唱会很开心！", source_key="chat_round:r1:user", round_id="r1", speaker="user")
    assert created is True
    again, created_again = store.write_item(kind="chat_user", content="我今天去看了演唱会很开心！", source_key="chat_round:r1:user", round_id="r1", speaker="user")
    assert again == item_id and created_again is False
    with pytest.raises(MemoryConflictError):
        store.write_item(kind="chat_user", content="不同的内容", source_key="chat_round:r1:user")
    row = store.get_item(item_id)
    assert row["round_id"] == "r1"
    chunks = db.query("SELECT * FROM memory_chunks WHERE memory_id=?", (item_id,))
    assert len(chunks) == 1 and chunks[0]["index_state"] == "pending"


def test_keyword_rank_finds_matching_item(db: Database) -> None:
    store = MemoryStore(db, _cfg())
    a, _ = store.write_item(kind="chat_user", content="我最喜欢吃小笼包和火锅，还有甜甜的点心。", source_key="s1", speaker="user")
    b, _ = store.write_item(kind="chat_user", content="今天学了一首新歌，练习了很久的和弦。", source_key="s2", speaker="user")
    ranked = store.keyword_rank("小笼包 好吃吗", limit=5)
    assert ranked and ranked[0][0] == a
    assert all(item_id != b for item_id, _ in ranked[:1])


@pytest.mark.asyncio
async def test_recall_fuses_vector_and_keyword_with_rrf_and_expands_round(db: Database) -> None:
    bot = EmbedBot(
        {
            "小笼包": [1.0, 0.0, 0.0, 0.0],
            "演唱会": [0.0, 1.0, 0.0, 0.0],
            "吃的": [1.0, 0.0, 0.0, 0.0],
            "练琴": [0.0, 0.0, 1.0, 0.0],
        }
    )
    service = _service(db, bot)
    u_id = await service.write_round(
        "r1",
        user_messages=[{"id": "m1", "content": "我最近迷上了吃小笼包，每天都想吃！"}],
        character_messages=[{"id": "m2", "content": "哇，听起来好好吃！下次带天依尝尝。"}],
    )
    await service.write_item(kind="chat_user", content="我昨天去看了演唱会，超级开心！", source_key="chat_round:r2:user", round_id="r2", speaker="user")
    await service.write_item(kind="chat_user", content="今天在家练琴练了很久，手指都酸了。", source_key="chat_round:r3:user", round_id="r3", speaker="user")
    processed = await service.process_pending_embeddings()
    assert processed == 4
    result = await service.recall("我最近很喜欢吃小笼包", limit=5)
    assert result.degraded is False
    ids = [item.id for item in result.items]
    assert u_id["user"] in ids
    # 同轮补全另一侧
    assert u_id["character"] in ids
    top = result.items[0]
    assert top.id == u_id["user"]
    assert "vector" in top.sources and "keyword" in top.sources
    # 近期轮次排除：排除 r1 后不应召回该轮
    excluded = await service.recall("小笼包", exclude_round_ids={"r1"})
    assert all(item.round_id != "r1" for item in excluded.items)


@pytest.mark.asyncio
async def test_recall_degrades_to_keyword_when_embedding_fails(db: Database) -> None:
    bot = EmbedBot({"小笼包": [1.0, 0.0, 0.0, 0.0]})
    service = _service(db, bot)
    await service.write_item(kind="chat_user", content="我最喜欢吃小笼包啦。", source_key="s1")
    await service.process_pending_embeddings()
    bot.fail = True
    result = await service.recall("小笼包")
    assert result.degraded is True
    assert [item.id for item in result.items]
    assert "vector" not in result.items[0].sources
    # 两路都无结果时返回空 + degraded
    empty = await service.recall("完全无关的词语xyz")
    assert empty.empty and empty.degraded


@pytest.mark.asyncio
async def test_recall_budget_truncation_sets_flag(db: Database) -> None:
    raw = build_default_config()
    raw["providers"]["embedding"].update({"base_url": "https://e.test/v1", "api_key": "k", "model": "m", "dimensions": 4})
    raw["memory"]["embedding_dimensions"] = 4
    raw["memory"]["max_items"] = 2
    raw["memory"]["max_tokens"] = 1000
    cfg = Config(raw)
    bot = EmbedBot({"蛋糕": [1.0, 0.0, 0.0, 0.0]})
    service = MemoryService(MemoryStore(db, cfg), bot, cfg)  # type: ignore[arg-type]
    for index in range(5):
        await service.write_item(kind="chat_user", content=f"蛋糕第{index}次出现，真的很好吃。", source_key=f"s{index}")
    result = await service.recall("蛋糕")
    assert len(result.items) == 2
    assert result.truncated is True
    rendered = result.render()
    assert "仅有可用片段" in rendered or "仅提供可用片段" in rendered


@pytest.mark.asyncio
async def test_embedding_worker_retries_failed_and_marks_ready(db: Database) -> None:
    bot = EmbedBot({"小笼包": [1.0, 0.0, 0.0, 0.0]})
    service = _service(db, bot)
    item_id, _ = await service.write_item(kind="chat_user", content="小笼包真好吃。", source_key="s1")
    bot.fail = True
    assert await service.process_pending_embeddings() == 0
    row = db.query_one("SELECT * FROM memory_chunks WHERE memory_id=?", (item_id,))
    assert row["index_state"] == "failed" and row["retry_count"] == 1
    assert row["next_retry_at"]
    bot.fail = False
    # 下一重试时间未到：跳过
    assert await service.process_pending_embeddings() == 0
    db.execute("UPDATE memory_chunks SET next_retry_at=NULL WHERE memory_id=?", (item_id,))
    assert await service.process_pending_embeddings() == 1
    row = db.query_one("SELECT * FROM memory_chunks WHERE memory_id=?", (item_id,))
    assert row["index_state"] == "ready" and row["embedding_model"] == "embed-test" and row["embedding_dim"] == 4
    assert service.stats()["ready"] == 1


@pytest.mark.asyncio
async def test_changing_embedding_model_requeues_stale_chunks(db: Database) -> None:
    bot = EmbedBot({"小笼包": [1.0, 0.0, 0.0, 0.0]})
    cfg = _cfg()
    store = MemoryStore(db, cfg)
    service = MemoryService(store, bot, cfg)  # type: ignore[arg-type]
    item_id, _ = await service.write_item(kind="chat_user", content="小笼包真好吃。", source_key="s1")
    await service.process_pending_embeddings()
    assert db.scalar("SELECT index_state FROM memory_chunks WHERE memory_id=?", (item_id,)) == "ready"
    # 更换模型：旧向量不可参与新查询，并被重新排队
    cfg2 = Config({**cfg.data, "memory": {**cfg.get("memory"), "embedding_model": "embed-other"}})
    service2 = MemoryService(MemoryStore(db, cfg2), bot, cfg2)  # type: ignore[arg-type]
    vectors_before = store.vector_rank([1.0, 0.0, 0.0, 0.0], model="embed-other", dim=4, limit=5)
    assert vectors_before == []
    service2.store.requeue_all("embed-other", 4)
    assert db.scalar("SELECT index_state FROM memory_chunks WHERE memory_id=?", (item_id,)) == "pending"
    assert await service2.process_pending_embeddings() == 1
    assert service2.store.vector_rank([1.0, 0.0, 0.0, 0.0], model="embed-other", dim=4, limit=5)


def test_llm_embedding_integration_with_mock_transport(db: Database) -> None:
    import asyncio

    captured: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        captured.append(body)
        return httpx.Response(200, json={"data": [{"index": i, "embedding": [0.5, 0.5, 0.5, 0.5]} for i in range(len(body["input"]))]})

    cfg = _cfg()
    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    llm = LLMService(cfg, client=client)
    service = MemoryService(MemoryStore(db, cfg), llm, cfg)

    async def run() -> int:
        await service.write_item(kind="chat_user", content="小笼包真好吃。", source_key="s1")
        count = await service.process_pending_embeddings()
        res = await service.recall("小笼包")
        await llm.close()
        return count if res.items else -1

    assert asyncio.run(run()) == 1
    assert captured[0]["model"] == "embed-test"
