from __future__ import annotations

import hashlib
import json
import sqlite3
import threading
import uuid
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from ..timeutil import now_iso

MEMORY_SCHEMA_VERSION = 1

SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);

CREATE TABLE IF NOT EXISTS memory_items (
    id TEXT PRIMARY KEY,
    kind TEXT NOT NULL,
    source_type TEXT NOT NULL,
    source_id TEXT NOT NULL,
    object_id TEXT,
    content TEXT NOT NULL,
    content_hash TEXT NOT NULL,
    speaker TEXT,
    title TEXT,
    occurred_at TEXT NOT NULL,
    created_at TEXT NOT NULL,
    history_only INTEGER NOT NULL DEFAULT 0,
    read_only INTEGER NOT NULL DEFAULT 0,
    meta_json TEXT NOT NULL DEFAULT '{}',
    UNIQUE(source_type, source_id)
);
CREATE INDEX IF NOT EXISTS idx_memory_kind ON memory_items(kind, occurred_at);

CREATE TABLE IF NOT EXISTS memory_chunks (
    id TEXT PRIMARY KEY,
    memory_id TEXT NOT NULL REFERENCES memory_items(id) ON DELETE CASCADE,
    position INTEGER NOT NULL,
    chunk_text TEXT NOT NULL,
    token_count INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    UNIQUE(memory_id, position)
);
CREATE INDEX IF NOT EXISTS idx_chunks_memory ON memory_chunks(memory_id);
"""


class MemoryConflictError(RuntimeError):
    pass


class MemoryDB:
    def __init__(self, path: Path) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._depth = 0
        self._closed = False
        self._conn = sqlite3.connect(str(self.path), check_same_thread=False, isolation_level=None)
        self._conn.row_factory = sqlite3.Row
        with self._lock:
            self._conn.execute("PRAGMA journal_mode=WAL")
            self._conn.execute("PRAGMA synchronous=NORMAL")
            self._conn.execute("PRAGMA foreign_keys=ON")
            self._conn.execute("PRAGMA busy_timeout=5000")
            self._conn.executescript(SCHEMA)
            row = self._conn.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()
            current = int(row["value"]) if row else 0
            if current > MEMORY_SCHEMA_VERSION:
                raise RuntimeError(f"记忆数据库版本 {current} 高于程序支持的 {MEMORY_SCHEMA_VERSION}")
            if current < MEMORY_SCHEMA_VERSION:
                self._conn.execute(
                    "INSERT INTO meta(key,value) VALUES('schema_version',?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                    (str(MEMORY_SCHEMA_VERSION),),
                )

    @contextmanager
    def transaction(self) -> Iterator[None]:
        with self._lock:
            if self._depth > 0:
                self._depth += 1
                try:
                    yield
                finally:
                    self._depth -= 1
                return
            self._conn.execute("BEGIN IMMEDIATE")
            self._depth = 1
            try:
                yield
            except BaseException:
                self._conn.execute("ROLLBACK")
                raise
            else:
                self._conn.execute("COMMIT")
            finally:
                self._depth = 0

    def execute(self, sql: str, params: Sequence[Any] | dict[str, Any] = ()) -> sqlite3.Cursor:
        with self._lock:
            return self._conn.execute(sql, params)

    def query(self, sql: str, params: Sequence[Any] | dict[str, Any] = ()) -> list[dict[str, Any]]:
        with self._lock:
            return [dict(row) for row in self._conn.execute(sql, params).fetchall()]

    def query_one(self, sql: str, params: Sequence[Any] | dict[str, Any] = ()) -> dict[str, Any] | None:
        with self._lock:
            row = self._conn.execute(sql, params).fetchone()
        return dict(row) if row is not None else None

    def scalar(self, sql: str, params: Sequence[Any] | dict[str, Any] = (), default: Any = None) -> Any:
        with self._lock:
            row = self._conn.execute(sql, params).fetchone()
        if row is None or row[0] is None:
            return default
        return row[0]

    def close(self) -> None:
        with self._lock:
            if self._closed:
                return
            self._closed = True
            try:
                self._conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
            except sqlite3.Error:
                pass
            self._conn.close()

    def get_meta(self, key: str, default: str = "") -> str:
        row = self.query_one("SELECT value FROM meta WHERE key=?", (key,))
        return str(row["value"]) if row else default

    def set_meta(self, key: str, value: str) -> None:
        self.execute(
            "INSERT INTO meta(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (key, str(value)),
        )

    # ---------- items ----------
    def write_item(self, item: dict[str, Any], chunks: list[str], tokenizer) -> tuple[str, bool]:
        source_type = str(item["source_type"])
        source_id = str(item["source_id"])
        content = str(item["content"]).strip()
        if not content:
            raise ValueError("记忆内容不能为空")
        digest = hashlib.sha256(content.encode("utf-8")).hexdigest()
        existing = self.query_one(
            "SELECT * FROM memory_items WHERE source_type=? AND source_id=?", (source_type, source_id)
        )
        if existing is not None:
            if existing["content_hash"] == digest:
                return str(existing["id"]), False
            raise MemoryConflictError(f"同一来源写入不同内容：{source_type}:{source_id}")
        item_id = str(item.get("id") or uuid.uuid4())
        ts = now_iso()
        occurred = str(item.get("occurred_at") or ts)
        record = {
            "id": item_id,
            "kind": str(item.get("kind") or "chat"),
            "source_type": source_type,
            "source_id": source_id,
            "object_id": item.get("object_id"),
            "content": content,
            "content_hash": digest,
            "speaker": item.get("speaker"),
            "title": item.get("title"),
            "occurred_at": occurred,
            "created_at": ts,
            "history_only": 1 if item.get("history_only") else 0,
            "read_only": 1 if item.get("read_only") else 0,
            "meta_json": json.dumps(item.get("meta") or {}, ensure_ascii=False),
        }
        with self.transaction():
            self.execute(
                "INSERT INTO memory_items(id,kind,source_type,source_id,object_id,content,content_hash,speaker,title,"
                "occurred_at,created_at,history_only,read_only,meta_json) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (
                    record["id"], record["kind"], record["source_type"], record["source_id"], record["object_id"],
                    record["content"], record["content_hash"], record["speaker"], record["title"],
                    record["occurred_at"], record["created_at"], record["history_only"], record["read_only"],
                    record["meta_json"],
                ),
            )
            for position, chunk in enumerate(chunks):
                chunk_id = str(uuid.uuid5(uuid.NAMESPACE_URL, f"chunk:{item_id}:{position}"))
                self.execute(
                    "INSERT INTO memory_chunks(id,memory_id,position,chunk_text,token_count,created_at) VALUES(?,?,?,?,?,?)",
                    (chunk_id, item_id, position, chunk, len(tokenizer(chunk)), ts),
                )
        return item_id, True

    def get_item(self, item_id: str) -> dict[str, Any] | None:
        return self.query_one("SELECT * FROM memory_items WHERE id=?", (item_id,))

    def get_by_source(self, source_type: str, source_id: str) -> dict[str, Any] | None:
        return self.query_one(
            "SELECT * FROM memory_items WHERE source_type=? AND source_id=?", (source_type, source_id)
        )

    def delete_item(self, item_id: str) -> bool:
        return self.execute("DELETE FROM memory_items WHERE id=?", (item_id,)).rowcount > 0

    def list_items(self, *, limit: int = 200, offset: int = 0, kinds: Sequence[str] | None = None) -> list[dict[str, Any]]:
        clauses = ["history_only=0"]
        params: list[Any] = []
        if kinds:
            clauses.append(f"kind IN ({', '.join('?' for _ in kinds)})")
            params.extend(kinds)
        params.extend([max(1, min(int(limit), 1000)), max(0, int(offset))])
        return self.query(
            f"SELECT * FROM memory_items WHERE {' AND '.join(clauses)} ORDER BY occurred_at DESC, created_at DESC LIMIT ? OFFSET ?",
            params,
        )

    def all_chunks(self) -> list[dict[str, Any]]:
        return self.query(
            "SELECT c.id, c.memory_id, c.position, c.chunk_text, c.token_count, i.kind, i.speaker, i.title, "
            "i.occurred_at, i.source_type, i.source_id, i.meta_json, i.history_only "
            "FROM memory_chunks c JOIN memory_items i ON i.id=c.memory_id WHERE i.history_only=0"
        )

    def counts(self) -> dict[str, int]:
        items = int(self.scalar("SELECT COUNT(*) FROM memory_items WHERE history_only=0", default=0))
        chunks = int(self.scalar("SELECT COUNT(*) FROM memory_chunks", default=0))
        return {"items": items, "chunks": chunks}

