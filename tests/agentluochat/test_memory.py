from __future__ import annotations

import asyncio
import json

import pytest

from agentluo_lite import memory as memory_module
from tests.agentluochat.conftest import configure_one_key, make_core, wait_until


async def _build(core) -> dict:
    started = await core.start_build_index()
    assert started["started"] is True
    await wait_until(lambda: core._index_task is not None and core._index_task.done(), timeout=30)
    return await core.memory_status()


@pytest.mark.asyncio
async def test_index_lifecycle_recall_and_rerank_change(paths, backend, monkeypatch) -> None:
    monkeypatch.setattr(memory_module, "MAX_TOKENS", 6000)
    core = make_core(paths, backend)
    try:
        await configure_one_key(core)
        # 索引未启用/未建立时：正本照常写入，但长期回忆明确不可用
        item_id, created = await core.memory.write_item(
            kind="chat", source_type="manual", source_id="fact-1", content="我最喜欢的星星颜色是薄荷青。", speaker="user",
        )
        assert created is True
        await core.memory.write_item(kind="chat", source_type="manual", source_id="fact-2", content="周末我想去图书馆看科幻小说。", speaker="user")
        status = await core.memory_status()
        assert status["state"] == "disabled" and status["counts"]["items"] == 2
        recall = await core.memory.recall("薄荷青")
        assert recall.available is False

        await core.set_recall_enabled(True)
        status = await core.memory_status()
        assert status["state"] == "unbuilt"
        recall = await core.memory.recall("薄荷青")
        assert recall.available is False and "索引" in recall.reason

        built = await _build(core)
        assert built["state"] == "ready", built
        assert built["index"]["total_chunks"] == built["counts"]["chunks"]
        assert built["pending_chunks"] == 0
        # 嵌入请求只包含个人记忆分片，不含曲库
        embed_reqs = [r for r in backend.requests if r["url"].endswith("/embeddings")]
        assert embed_reqs and all(
            "薄荷青" in text or "图书馆" in text
            for r in embed_reqs for text in r["body"]["input"]
        )
        # 召回使用向量 + BM25 + 重排
        backend.rerank_results.append([
            {"index": 1, "relevance_score": 0.99},
            {"index": 0, "relevance_score": 0.5},
        ])
        result = await core.memory.recall("薄荷青")
        assert result.available is True and result.items
        assert result.items[0].id is not None
        rerank_reqs = [r for r in backend.requests if "rerank" in r["url"]]
        assert rerank_reqs and rerank_reqs[-1]["body"]["model"] == "qwen3.7-text-rerank"

        # 仅更换重排模型：无需重建向量索引
        await core.save_manual_model("rerank", model="qwen3.7-text-rerank-pro")
        assert (await core.memory_status())["state"] == "ready"
        changed_embed = [r for r in backend.requests if r["url"].endswith("/embeddings")]
        await core.memory.recall("薄荷青")
        assert len([r for r in backend.requests if r["url"].endswith("/embeddings")]) == len(changed_embed) + 1  # 只有查询向量

        # 更换向量模型：标记不匹配且不可召回，直到用户重建
        await core.save_manual_model("embedding", model="text-embedding-v5")
        status = await core.memory_status()
        assert status["state"] == "mismatch" and status["reason"]
        recall = await core.memory.recall("薄荷青")
        assert recall.available is False

        # 构建失败：保持不可用，不能把不完整索引报成 ready；不自动重试
        backend.fail_embed = True
        started = await core.start_build_index()
        assert started["started"] is True
        await wait_until(lambda: core._index_task is not None and core._index_task.done(), timeout=30)
        status = await core.memory_status()
        assert status["state"] == "error" and "失败" in status["reason"]
        await asyncio.sleep(0.1)
        requests_after_failure = len([r for r in backend.requests if r["url"].endswith("/embeddings")])
        await asyncio.sleep(0.2)
        assert len([r for r in backend.requests if r["url"].endswith("/embeddings")]) == requests_after_failure

        backend.fail_embed = False
        built = await _build(core)
        assert built["state"] == "ready"

        # 索引建立后新增正本：索引仍可用，新条目可被关键词检索；不自动上传
        calls_before = len([r for r in backend.requests if r["url"].endswith("/embeddings")])
        new_id, _ = await core.memory.write_item(
            kind="dynamic_post", source_type="dynamic_post", source_id="post-9", content="新帖里提到了蓝莓气泡水。", speaker="user",
        )
        assert len([r for r in backend.requests if r["url"].endswith("/embeddings")]) == calls_before
        status = await core.memory_status()
        assert status["state"] == "ready" and status["pending_chunks"] == 1
        found = await core.memory.recall("蓝莓气泡水")
        assert found.available is True and any(i.id == new_id for i in found.items)

        # 重建会在完成后补齐新增材料
        built = await _build(core)
        assert built["state"] == "ready" and built["pending_chunks"] == 0

        # 删除条目同步清理向量，不破坏索引
        assert core.memory.delete_item(new_id) is True
        status = await core.memory_status()
        assert status["state"] == "ready", status

        # 重排失败时明确不可用，但仍保留正本
        backend.fail_rerank = True
        failed = await core.memory.recall("薄荷青")
        assert failed.available is False and "检索失败" in failed.reason
        assert (await core.memory_status())["state"] == "ready"
        backend.fail_rerank = False

        # 记忆列表与删除接口
        listed = await core.memory_list()
        assert len(listed["items"]) == 2
        deleted = await core.delete_memory(item_id)
        assert deleted["deleted"] is True
        assert len((await core.memory_list())["items"]) == 1
    finally:
        await core.shutdown()


@pytest.mark.asyncio
async def test_index_corruption_detected_and_excluded_from_round(paths, backend) -> None:
    core = make_core(paths, backend)
    try:
        await configure_one_key(core)
        await core.memory.write_item(kind="chat", source_type="manual", source_id="f1", content="紫藤花在五月开放。", speaker="user")
        await core.set_recall_enabled(True)
        built = await _build(core)
        assert built["state"] == "ready"
        # 模拟向量索引与正本不一致：不静默重建，不返回部分结果
        meta_file = core.paths.index_dir(core.profile.version) / "index_meta.json"
        meta = json.loads(meta_file.read_text(encoding="utf-8"))
        meta["total_chunks"] = 99
        meta_file.write_text(json.dumps(meta), encoding="utf-8")
        status = await core.memory_status()
        assert status["state"] == "corrupt" and "不一致" in status["reason"], status
        recall = await core.memory.recall("紫藤花")
        assert recall.available is False and "索引" in recall.reason
        # 清理索引相关元数据后被视为未建立
        meta_file.unlink()
        assert (await core.memory_status())["state"] == "unbuilt"
    finally:
        await core.shutdown()
