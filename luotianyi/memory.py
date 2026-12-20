from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import math
import re
import uuid
from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any, Iterable

import numpy as np

from .config import Config
from .core.db import Database
from .core.events import EventBus
from .core.llm import LLMError, LLMService
from .core.timeutil import now_iso, now_utc, parse_iso

log = logging.getLogger(__name__)

CHAT_USER_KIND = "chat_user"
CHAT_CHARACTER_KIND = "chat_character"
ACTIVE_KINDS = {
    "chat_user",
    "chat_character",
    "proactive",
    "dynamic_post",
    "dynamic_comment",
    "diary",
    "citywalk",
    "song",
    "accepted_fact",
}
_CJK_RE = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff]+")
_ALNUM_RE = re.compile(r"[a-z0-9]+")


class MemoryConflictError(RuntimeError):
    pass


def tokenize(text: str) -> list[str]:
    """上游 BM25 分词口径：CJK 连续段 → 单字 + 相邻二字；英文/数字串整体。"""
    lowered = (text or "").lower()
    tokens: list[str] = []
    for run in _CJK_RE.findall(lowered):
        tokens.extend(run)
        tokens.extend(run[i : i + 2] for i in range(len(run) - 1))
    tokens.extend(_ALNUM_RE.findall(lowered))
    return tokens


def split_content(text: str, *, max_chars: int, overlap: int) -> list[str]:
    """确定性切块：短文本整段一块；超长按窗口重叠切分。"""
    content = (text or "").strip()
    if not content:
        return []
    max_chars = max(200, int(max_chars))
    overlap = max(0, min(int(overlap), max_chars - 1))
    if len(content) <= max_chars:
        return [content]
    chunks: list[str] = []
    start = 0
    total = len(content)
    while start < total:
        end = min(total, start + max_chars)
        piece = content[start:end].strip()
        if piece:
            chunks.append(piece)
        if end >= total:
            break
        start = max(end - overlap, start + 1)
    return chunks


def _hash_content(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


@dataclass
class RecalledItem:
    id: str
    kind: str
    speaker: str | None
    title: str | None
    content: str
    occurred_at: str
    round_id: str | None
    reply_to_id: str | None
    score: float = 0.0
    sources: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "kind": self.kind,
            "speaker": self.speaker,
            "title": self.title,
            "content": self.content,
            "occurred_at": self.occurred_at,
            "round_id": self.round_id,
            "score": round(self.score, 6),
            "sources": self.sources,
        }


@dataclass
class RecallResult:
    items: list[RecalledItem] = field(default_factory=list)
    degraded: bool = False
    truncated: bool = False
    reason: str = ""

    @property
    def empty(self) -> bool:
        return not self.items

    def render(self) -> str:
        notes: list[str] = []
        if self.truncated or self.degraded:
            notes.append("本次记忆召回有截断或缺项，仅提供可用片段；不要声称内容完整或据此断定没有相关记忆。")
        if not self.items:
            return "\n".join(notes)
        payload = {
            "items": [
                {
                    "kind": item.kind,
                    "speaker": item.speaker,
                    "title": item.title,
                    "content": item.content,
                    "occurred_at": item.occurred_at,
                }
                for item in self.items
            ],
            "source_truncated": bool(self.truncated or self.degraded),
        }
        notes.append(json.dumps(payload, ensure_ascii=False, separators=(",", ":")))
        return "\n".join(notes)


class MemoryStore:
    """memory_items / memory_chunks 的 SQLite 正本存储。"""

    def __init__(self, db: Database, config: Config) -> None:
        self.db = db
        self.config = config

    def _chunk_params(self) -> tuple[int, int]:
        return (
            int(self.config.get("memory.chunk_max_chars", 1800)),
            int(self.config.get("memory.chunk_overlap_chars", 180)),
        )

    def get_item(self, item_id: str) -> dict[str, Any] | None:
        return self.db.query_one("SELECT * FROM memory_items WHERE id=?", (item_id,))

    def get_by_source(self, source_key: str) -> dict[str, Any] | None:
        return self.db.query_one("SELECT * FROM memory_items WHERE source_key=?", (source_key,))

    def write_item(
        self,
        *,
        kind: str,
        content: str,
        source_key: str,
        speaker: str | None = None,
        round_id: str | None = None,
        reply_to_id: str | None = None,
        title: str | None = None,
        occurred_at: str | None = None,
        history_only: bool = False,
        meta: dict[str, Any] | None = None,
        content_hash: str | None = None,
    ) -> tuple[str, bool]:
        """按来源键幂等写入正本与 pending 切片。返回 (item_id, created)。"""
        text = (content or "").strip()
        if not text:
            raise ValueError("记忆内容不能为空")
        digest = content_hash or _hash_content(text)
        existing = self.get_by_source(source_key)
        if existing is not None:
            if existing["source_hash"] == digest:
                return existing["id"], False
            raise MemoryConflictError(f"同一来源 {source_key} 写入不同内容")
        item_id = str(uuid.uuid4())
        ts = now_iso()
        occurred = occurred_at or ts
        max_chars, overlap = self._chunk_params()
        pieces = split_content(text, max_chars=max_chars, overlap=overlap)
        with self.db.transaction():
            self.db.insert(
                "memory_items",
                {
                    "id": item_id,
                    "kind": kind,
                    "speaker": speaker,
                    "source_key": source_key,
                    "source_hash": digest,
                    "round_id": round_id,
                    "reply_to_id": reply_to_id,
                    "title": title,
                    "content": text,
                    "occurred_at": occurred,
                    "created_at": ts,
                    "history_only": 1 if history_only else 0,
                    "meta_json": json.dumps(meta or {}, ensure_ascii=False),
                },
            )
            for position, piece in enumerate(pieces):
                chunk_id = str(uuid.uuid5(uuid.NAMESPACE_URL, f"chunk:{item_id}:{position}"))
                self.db.insert(
                    "memory_chunks",
                    {
                        "id": chunk_id,
                        "memory_id": item_id,
                        "position": position,
                        "chunk_text": piece,
                        "token_count": len(tokenize(piece)),
                        "content_hash": _hash_content(piece),
                        "index_state": "pending",
                        "created_at": ts,
                        "updated_at": ts,
                    },
                )
        return item_id, True

    def delete_item(self, item_id: str) -> bool:
        with self.db.transaction():
            cursor = self.db.execute("DELETE FROM memory_items WHERE id=?", (item_id,))
        return cursor.rowcount > 0

    def list_items(self, *, kind: str | None = None, limit: int = 100, offset: int = 0) -> list[dict[str, Any]]:
        clauses = ["history_only=0"]
        params: list[Any] = []
        if kind:
            clauses.append("kind=?")
            params.append(kind)
        params.extend([max(1, min(int(limit), 500)), max(0, int(offset))])
        return self.db.query(
            f"SELECT * FROM memory_items WHERE {' AND '.join(clauses)} ORDER BY occurred_at DESC, created_at DESC LIMIT ? OFFSET ?",
            params,
        )

    def count(self) -> dict[str, int]:
        items = self.db.scalar("SELECT COUNT(*) FROM memory_items WHERE history_only=0", default=0)
        chunks = self.db.scalar("SELECT COUNT(*) FROM memory_chunks", default=0)
        ready = self.db.scalar("SELECT COUNT(*) FROM memory_chunks WHERE index_state='ready'", default=0)
        pending = self.db.scalar("SELECT COUNT(*) FROM memory_chunks WHERE index_state IN ('pending','failed')", default=0)
        return {"items": int(items), "chunks": int(chunks), "ready": int(ready), "pending": int(pending)}

    def pending_chunks(self, limit: int = 64, *, now: str | None = None) -> list[dict[str, Any]]:
        moment = now or now_iso()
        return self.db.query(
            "SELECT c.* FROM memory_chunks c JOIN memory_items i ON i.id=c.memory_id "
            "WHERE c.index_state IN ('pending','failed') AND (c.next_retry_at IS NULL OR c.next_retry_at <= ?) "
            "ORDER BY c.created_at, c.position LIMIT ?",
            (moment, max(1, min(int(limit), 256))),
        )

    def apply_embeddings(self, vectors: list[tuple[str, str, list[float], str, int]]) -> None:
        """vectors: (chunk_id, content_hash, normalized vector, model, dim)."""
        ts = now_iso()
        with self.db.transaction():
            for chunk_id, content_hash, vector, model, dim in vectors:
                blob = np.asarray(vector, dtype=np.float32).tobytes()
                self.db.execute(
                    "UPDATE memory_chunks SET embedding=?, embedding_model=?, embedding_dim=?, index_state='ready', "
                    "retry_count=0, next_retry_at=NULL, last_error=NULL, updated_at=? "
                    "WHERE id=? AND content_hash=?",
                    (blob, model, dim, ts, chunk_id, content_hash),
                )

    def mark_chunk_failed(self, chunk_id: str, error: str, *, retry_count: int, next_retry_at: str) -> None:
        self.db.execute(
            "UPDATE memory_chunks SET index_state='failed', retry_count=?, next_retry_at=?, last_error=?, updated_at=? WHERE id=?",
            (retry_count, next_retry_at, error[:300], now_iso(), chunk_id),
        )

    def invalidate_stale(self, model: str, dim: int) -> int:
        cursor = self.db.execute(
            "UPDATE memory_chunks SET index_state='stale', updated_at=? WHERE index_state='ready' AND "
            "(embedding_model IS NULL OR embedding_model != ? OR embedding_dim IS NULL OR embedding_dim != ?)",
            (now_iso(), model, dim),
        )
        return cursor.rowcount

    def requeue_all(self, model: str, dim: int) -> None:
        """配置模型/维度变更后：不匹配向量作废并重新排队。"""
        ts = now_iso()
        with self.db.transaction():
            self.db.execute(
                "UPDATE memory_chunks SET index_state='pending', embedding=NULL, embedding_model=NULL, embedding_dim=NULL, "
                "retry_count=0, next_retry_at=NULL, updated_at=? WHERE index_state='ready' AND "
                "(embedding_model IS NULL OR embedding_model != ? OR embedding_dim IS NULL OR embedding_dim != ?)",
                (ts, model, dim),
            )

    def keyword_rank(
        self,
        query: str,
        *,
        limit: int,
        exclude_round_ids: set[str] | None = None,
        exclude_texts: set[str] | None = None,
    ) -> list[tuple[str, float]]:
        """BM25 风格关键词打分（上游公式）；返回 (memory_id, score) 列表。"""
        query_tokens = Counter(tokenize(query))
        if not query_tokens:
            return []
        rows = self.db.query(
            "SELECT c.id, c.memory_id, c.chunk_text, c.token_count, i.round_id, i.history_only, i.content "
            "FROM memory_chunks c JOIN memory_items i ON i.id=c.memory_id WHERE i.history_only=0"
        )
        if not rows:
            return []
        exclude_round_ids = exclude_round_ids or set()
        exclude_texts = exclude_texts or set()
        docs: list[tuple[dict[str, Any], Counter[str], int]] = []
        for row in rows:
            if row["round_id"] and row["round_id"] in exclude_round_ids:
                continue
            if row["content"] in exclude_texts:
                continue
            counts = Counter(tokenize(row["chunk_text"]))
            docs.append((row, counts, max(1, int(row["token_count"] or 1))))
        if not docs:
            return []
        total = len(docs)
        avgdl = sum(doc[2] for doc in docs) / total
        df = {token: sum(1 for _, counts, _ in docs if token in counts) for token in query_tokens}
        best: dict[str, float] = {}
        for row, counts, dl in docs:
            score = 0.0
            for token, qtf in query_tokens.items():
                tf = counts.get(token, 0)
                if not tf:
                    continue
                dfi = df[token]
                idf = math.log(1 + (total - dfi + 0.5) / (dfi + 0.5))
                tf_part = tf * 2.5 / (tf + 1.5 * (0.25 + 0.75 * dl / avgdl))
                score += idf * tf_part * (1 + math.log(qtf))
            if score > 0 and score > best.get(row["memory_id"], 0.0):
                best[row["memory_id"]] = score
        ranked = sorted(best.items(), key=lambda pair: (-pair[1], pair[0]))[:limit]
        return ranked

    def vector_rank(
        self,
        query_vector: list[float],
        *,
        model: str,
        dim: int,
        limit: int,
        exclude_round_ids: set[str] | None = None,
        exclude_texts: set[str] | None = None,
    ) -> list[tuple[str, float]]:
        rows = self.db.query(
            "SELECT c.id, c.memory_id, c.embedding, i.round_id, i.history_only, i.content "
            "FROM memory_chunks c JOIN memory_items i ON i.id=c.memory_id "
            "WHERE c.index_state='ready' AND c.embedding IS NOT NULL AND c.embedding_model=? AND c.embedding_dim=? AND i.history_only=0",
            (model, dim),
        )
        exclude_round_ids = exclude_round_ids or set()
        exclude_texts = exclude_texts or set()
        query = np.asarray(query_vector, dtype=np.float32)
        qnorm = float(np.linalg.norm(query))
        if qnorm <= 0:
            return []
        query = query / qnorm
        best: dict[str, float] = {}
        usable: list[tuple[str, np.ndarray]] = []
        for row in rows:
            if row["round_id"] and row["round_id"] in exclude_round_ids:
                continue
            if row["content"] in exclude_texts:
                continue
            try:
                vector = np.frombuffer(row["embedding"], dtype=np.float32)
            except (TypeError, ValueError):
                continue
            if vector.shape != (dim,):
                continue
            usable.append((row["memory_id"], vector))
        if not usable:
            return []
        matrix = np.stack([vector for _, vector in usable])
        scores = matrix @ query
        for (memory_id, _), score in zip(usable, scores.tolist()):
            if memory_id not in best or score > best[memory_id]:
                best[memory_id] = float(score)
        return sorted(best.items(), key=lambda pair: (-pair[1], pair[0]))[:limit]


class MemoryService:
    """方案 B：SQLite 正本 + OpenAI 兼容 embeddings 语义召回 + 关键词双路 RRF。"""

    def __init__(
        self,
        store: MemoryStore,
        llm: LLMService,
        config: Config,
        events: EventBus | None = None,
    ) -> None:
        self.store = store
        self.llm = llm
        self.config = config
        self.events = events
        self._wake = asyncio.Event()

    # ---- 配置 ----
    def embedding_model(self) -> str:
        configured = str(self.config.get("memory.embedding_model") or "").strip()
        if configured:
            return configured
        try:
            return str(self.config.provider("embedding").get("model") or "")
        except Exception:  # noqa: BLE001
            return ""

    def embedding_dim(self) -> int:
        return int(self.config.get("memory.embedding_dimensions") or 1024)

    def enabled(self) -> bool:
        return bool(self.config.get("memory.enabled", True))

    def notify(self) -> None:
        self._wake.set()

    async def wait_for_work(self, timeout: float = 5.0) -> None:
        try:
            await asyncio.wait_for(self._wake.wait(), timeout=timeout)
        except asyncio.TimeoutError:
            pass
        self._wake.clear()

    # ---- 写入 ----
    async def write_round(
        self,
        round_id: str,
        *,
        user_messages: list[dict[str, Any]],
        character_messages: list[dict[str, Any]],
        occurred_at: str | None = None,
    ) -> dict[str, str]:
        """轮次冻结后按侧合并写入 memory_items（来源幂等）。返回 {side: item_id}。"""
        ids: dict[str, str] = {}
        ts = occurred_at or now_iso()
        if user_messages:
            text = "\n".join(str(m.get("content") or "").strip() for m in user_messages if str(m.get("content") or "").strip())
            if text:
                item_id, created = self.store.write_item(
                    kind=CHAT_USER_KIND,
                    content=text,
                    speaker="user",
                    source_key=f"chat_round:{round_id}:user",
                    round_id=round_id,
                    occurred_at=ts,
                    meta={"message_ids": [m.get("id") for m in user_messages]},
                )
                ids["user"] = item_id
                if created:
                    self.notify()
        if character_messages:
            text = "\n".join(
                str(m.get("content") or "").strip() for m in character_messages if str(m.get("content") or "").strip()
            )
            if text:
                item_id, created = self.store.write_item(
                    kind=CHAT_CHARACTER_KIND,
                    content=text,
                    speaker="character",
                    source_key=f"chat_round:{round_id}:character",
                    round_id=round_id,
                    occurred_at=ts,
                    meta={"message_ids": [m.get("id") for m in character_messages]},
                )
                ids["character"] = item_id
                if created:
                    self.notify()
        return ids

    async def write_item(self, **kwargs: Any) -> tuple[str, bool]:
        result = self.store.write_item(**kwargs)
        if result[1]:
            self.notify()
        return result

    # ---- 召回 ----
    def _expand_parents(self, items: list[RecalledItem], budget: int) -> list[RecalledItem]:
        """同轮补全另一侧（仅当未超预算，补全不挤掉直接命中）。"""
        if not items:
            return items
        seen_rounds = {item.round_id for item in items if item.round_id}
        seen_ids = {item.id for item in items}
        extra: list[RecalledItem] = []
        slots = max(0, budget - len(items))
        if slots <= 0:
            return items
        for item in items:
            if not item.round_id or slots <= 0:
                continue
            rows = self.store.db.query(
                "SELECT * FROM memory_items WHERE round_id=? AND history_only=0 ORDER BY created_at",
                (item.round_id,),
            )
            for row in rows:
                if row["id"] in seen_ids:
                    continue
                seen_ids.add(row["id"])
                extra.append(self._row_to_item(row, score=0.0, sources=["round_pair"]))
                slots -= 1
                if slots <= 0:
                    break
        # 动态评论补直接父评论（meta.parent_source_key）
        for item in list(items):
            if slots <= 0:
                break
            row = self.store.get_item(item.id)
            if not row:
                continue
            meta = _loads(row.get("meta_json"), {})
            parent_key = meta.get("parent_source_key")
            if parent_key:
                try:
                    parent = self.store.get_by_source(parent_key)
                except Exception:  # noqa: BLE001
                    parent = None
                if parent and parent["id"] not in seen_ids:
                    seen_ids.add(parent["id"])
                    extra.append(self._row_to_item(parent, score=0.0, sources=["parent"]))
                    slots -= 1
        return items + extra

    @staticmethod
    def _row_to_item(row: dict[str, Any], *, score: float, sources: list[str]) -> RecalledItem:
        return RecalledItem(
            id=row["id"],
            kind=row["kind"],
            speaker=row.get("speaker"),
            title=row.get("title"),
            content=row["content"],
            occurred_at=row["occurred_at"],
            round_id=row.get("round_id"),
            reply_to_id=row.get("reply_to_id"),
            score=score,
            sources=sources,
        )

    async def recall(
        self,
        query: str,
        *,
        limit: int | None = None,
        exclude_round_ids: Iterable[str] = (),
        exclude_texts: Iterable[str] = (),
    ) -> RecallResult:
        text = (query or "").strip()
        result = RecallResult()
        if not self.enabled() or not bool(self.config.get("memory.recall_enabled", True)) or not text:
            return result
        pool = max(1, int(self.config.get("memory.recall_pool", 30)))
        limit = int(limit or pool)
        exclude_rounds = {value for value in exclude_round_ids if value}
        exclude_set = {value for value in exclude_texts if value}
        keyword_ranked: list[tuple[str, float]] = []
        try:
            keyword_ranked = self.store.keyword_rank(
                text, limit=pool, exclude_round_ids=exclude_rounds, exclude_texts=exclude_set
            )
        except Exception as exc:  # noqa: BLE001
            log.warning("关键词召回失败: %s", exc)
        vector_ranked: list[tuple[str, float]] = []
        try:
            timeout = float(self.config.get("memory.query_timeout_seconds", 2.5))
            vectors = await asyncio.wait_for(self.llm.embed([text]), timeout=timeout)
            vector_ranked = self.store.vector_rank(
                vectors[0],
                model=self.embedding_model(),
                dim=self.embedding_dim(),
                limit=pool,
                exclude_round_ids=exclude_rounds,
                exclude_texts=exclude_set,
            )
        except Exception as exc:  # noqa: BLE001
            result.degraded = True
            result.reason = f"语义召回不可用：{type(exc).__name__}"
            log.info("语义召回跳过：%s", exc)
        if not keyword_ranked and not vector_ranked:
            if result.degraded and not keyword_ranked:
                result.reason = result.reason or "关键词与语义召回均无可用结果"
            return result
        k = 60.0
        scores: dict[str, float] = {}
        sources: dict[str, list[str]] = {}
        for source, ranked in (("keyword", keyword_ranked), ("vector", vector_ranked)):
            for rank, (item_id, _score) in enumerate(ranked):
                scores[item_id] = scores.get(item_id, 0.0) + 1.0 / (k + rank + 1)
                sources.setdefault(item_id, []).append(source)
        ordered = sorted(scores.items(), key=lambda pair: (-pair[1], pair[0]))[:limit]
        rows: list[dict[str, Any]] = []
        for item_id, score in ordered:
            row = self.store.get_item(item_id)
            if row and not row["history_only"]:
                rows.append({**row, "_score": score})
        items = [
            self._row_to_item(row, score=row["_score"], sources=sources.get(row["id"], [])) for row in rows
        ]
        max_items = int(self.config.get("memory.max_items", 10))
        expanded = self._expand_parents(items, max_items)
        max_tokens = int(self.config.get("memory.max_tokens", 6000))
        selected: list[RecalledItem] = []
        used = 0
        for item in expanded:
            cost = len(item.content) + len(item.title or "") + 20
            if len(selected) >= max_items or (selected and used + cost > max_tokens):
                result.truncated = True
                continue
            selected.append(item)
            used += cost
        result.items = selected
        return result

    # ---- 后台嵌入 ----
    def _retry_delay(self, retry_count: int) -> float:
        base = float(self.config.get("memory.embedding_retry_base_seconds", 5))
        maximum = float(self.config.get("memory.embedding_retry_max_seconds", 300))
        return min(maximum, base * (2 ** max(0, retry_count - 1)))

    async def process_pending_embeddings(self, *, max_batches: int = 4) -> int:
        """处理待嵌入切片；成功返回处理的切片数。失败切片保留并安排重试。"""
        if not self.enabled():
            return 0
        if not self.llm.is_configured("embedding"):
            return 0
        processed = 0
        model, dim = self.embedding_model(), self.embedding_dim()
        batch_size = max(1, int(self.config.get("memory.embedding_batch_size", 16)))
        max_attempts = int(self.config.get("memory.embedding_max_attempts", 8))
        for _ in range(max_batches):
            rows = self.store.pending_chunks(limit=batch_size)
            if not rows:
                break
            texts = [row["chunk_text"] for row in rows]
            try:
                vectors = await self.llm.embed(texts)
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001
                now = now_utc()
                for row in rows:
                    retry = int(row["retry_count"] or 0) + 1
                    next_at = (now + timedelta(seconds=self._retry_delay(retry))).isoformat(timespec="seconds")
                    self.store.mark_chunk_failed(
                        row["id"], f"{type(exc).__name__}: {exc}", retry_count=retry, next_retry_at=next_at
                    )
                if self.events:
                    await self.events.emit("memory.embedding_failed", error=type(exc).__name__)
                break
            if len(vectors) != len(rows):
                raise LLMError("embedding 数量不匹配")
            payload = [
                (row["id"], row["content_hash"], vector, model, dim) for row, vector in zip(rows, vectors)
            ]
            self.store.apply_embeddings(payload)
            processed += len(rows)
            if self.events:
                await self.events.emit("memory.indexed", count=len(rows))
        self.store.invalidate_stale(model, dim)
        return processed

    def stats(self) -> dict[str, Any]:
        counts = self.store.count()
        return {
            **counts,
            "embedding_model": self.embedding_model(),
            "embedding_dim": self.embedding_dim(),
            "embedding_configured": self.llm.is_configured("embedding"),
        }


def _loads(raw: str | None, default: Any) -> Any:
    try:
        return json.loads(raw) if raw else default
    except (TypeError, ValueError):
        return default
