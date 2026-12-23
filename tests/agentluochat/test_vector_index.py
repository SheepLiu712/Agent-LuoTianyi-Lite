"""移动向量索引的用户可见排序、生命周期和跨平台召回行为。"""
import sqlite3
from contextlib import closing

import numpy as np
import pytest

from agentluo_lite.infrastructure.storage.vector_index import ChromaVectorIndex, SQLiteVectorIndex
from tests.agentluochat.conftest import configure_one_key, make_core


def test_exact_cosine_global_top_across_blocks_and_restart(tmp_path):
    rng = np.random.default_rng(512)
    vectors = rng.normal(size=(777, 65))
    vectors[0] = vectors[-1] = vectors[256]
    ids = [f"c{n:04}" for n in range(len(vectors))]
    query = vectors[-1]
    scores = (vectors @ query) / np.linalg.norm(vectors, axis=1) / np.linalg.norm(query)
    expected = [ids[i] for i in sorted(range(len(ids)), key=lambda i: (-scores[i], ids[i]))[:30]]
    index = SQLiteVectorIndex(tmp_path)
    generation = index.reset("memory_a")
    index.upsert(generation, ids[::-1], vectors[::-1].tolist())
    index.close()

    reopened = SQLiteVectorIndex(tmp_path)
    assert reopened.query(generation, query.tolist(), 30) == expected
    reopened.delete(generation, ["c0000"])
    reopened.upsert(generation, ["c0256"], [(-query).tolist()])
    assert reopened.query(generation, query.tolist(), 1) == [ids[-1]]
    assert reopened.count(generation) == len(ids) - 1
    current = reopened.reset("memory_a")
    assert reopened.count(current) == 0
    with pytest.raises(ValueError, match="代次"):
        reopened.query(generation, query.tolist(), 1)


def test_index_rejects_invalid_vectors_and_damaged_storage(tmp_path):
    index = SQLiteVectorIndex(tmp_path)
    version = index.reset("memory_b")
    index.upsert(version, ["first"], [[1, 0]])
    for malformed in ([0, 0], [1, float("nan")], [2, float("inf")], [1, 0, 0]):
        with pytest.raises(ValueError):
            index.upsert(version, ["second"], [malformed])
    assert index.count(version) == 1
    with closing(sqlite3.connect(tmp_path / "vectors.sqlite")) as db, db:
        db.execute("UPDATE vectors SET data=zeroblob(8)")
    with pytest.raises(ValueError, match="损坏"):
        index.query(version, [1, 0], 1)


@pytest.mark.asyncio
@pytest.mark.parametrize("factory", [ChromaVectorIndex, SQLiteVectorIndex])
async def test_shared_recall_and_deletion_with_fixed_candidates(paths, backend, factory):
    core = make_core(paths, backend, index_factory=factory)
    try:
        await configure_one_key(core)
        await core.set_recall_enabled(True)
        question = "想吃什么？"
        backend.embed_vectors[question] = [1, 0, 0, 0]
        rows = ["昨天提过的话题。", "我最喜欢小笼包。"] + [f"第{i}次听歌。" for i in range(11)]
        ids = []
        for n, text in enumerate(rows):
            backend.embed_vectors[text] = [1, n / 10, 0, 0]
            key, _ = await core.memory.write_item(
                kind="chat", source_type="manual", source_id=str(n), content=text,
                meta={"round_id": f"r{n}"},
            )
            ids.append(key)

        await core.memory.build_index()
        batches = [r["body"]["input"] for r in backend.requests if r["url"].endswith("/embeddings")]
        assert list(map(len, batches)) == [10, 3]
        recalled = await core.memory.recall(question, exclude_round_ids=["r0"], limit=3)
        assert recalled.available
        assert [item.id for item in recalled.items] == ids[1:3]
        assert recalled.items[0].sources == ["vector"]
        await core.delete_memory(ids[1])
        recalled = await core.memory.recall(question, exclude_round_ids=["r0"], limit=3)
        assert [item.id for item in recalled.items] == ids[2:4]
        assert (await core.memory_status())["indexed_chunks"] == 12
    finally:
        await core.shutdown()


@pytest.mark.asyncio
async def test_damaged_mobile_index_never_degrades_to_keyword_only(paths, backend):
    core = make_core(paths, backend, index_factory=SQLiteVectorIndex)
    try:
        await configure_one_key(core)
        await core.set_recall_enabled(True)
        await core.memory.write_item(kind="chat", source_type="manual", source_id="1", content="最喜欢紫藤花。")
        await core.memory.build_index()
        root = core.paths.index_dir(core.profile.version)
        with closing(sqlite3.connect(root / "vectors.sqlite")) as db, db:
            db.execute("UPDATE vectors SET data=zeroblob(length(data))")
        result = await core.memory.recall("紫藤花")
        assert not result.available and "损坏" in result.reason
        assert (await core.memory_status())["state"] == "corrupt"
        (root / "index_meta.json").write_text("{", encoding="utf8")
        assert (await core.memory_status())["state"] == "corrupt"
        await core.memory.build_index()
        assert (await core.memory.recall("紫藤花")).available
    finally:
        await core.shutdown()
