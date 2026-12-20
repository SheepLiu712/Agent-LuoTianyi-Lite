from __future__ import annotations

import json
import logging
import sqlite3
import threading
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from ..timeutil import now_iso

log = logging.getLogger(__name__)
SCHEMA_VERSION = 1

SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);

CREATE TABLE IF NOT EXISTS messages (
    seq INTEGER PRIMARY KEY AUTOINCREMENT,
    id TEXT NOT NULL UNIQUE,
    role TEXT NOT NULL CHECK(role IN ('user','assistant','system')),
    kind TEXT NOT NULL DEFAULT 'text',
    content TEXT NOT NULL DEFAULT '',
    model_content TEXT NOT NULL DEFAULT '',
    media_id TEXT,
    round_id TEXT,
    segment_index INTEGER,
    tone TEXT,
    expression TEXT,
    status TEXT NOT NULL DEFAULT 'accepted',
    read_only INTEGER NOT NULL DEFAULT 0,
    history_only INTEGER NOT NULL DEFAULT 0,
    meta_json TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_messages_round ON messages(round_id);
CREATE INDEX IF NOT EXISTS idx_messages_created ON messages(created_at);

CREATE TABLE IF NOT EXISTS rounds (
    id TEXT PRIMARY KEY,
    status TEXT NOT NULL DEFAULT 'open',
    memory_state TEXT NOT NULL DEFAULT 'pending',
    created_at TEXT NOT NULL,
    finalized_at TEXT,
    meta_json TEXT NOT NULL DEFAULT '{}'
);

CREATE TABLE IF NOT EXISTS context_state (
    id INTEGER PRIMARY KEY CHECK(id = 1),
    summary TEXT NOT NULL DEFAULT '',
    summary_covered_seq INTEGER NOT NULL DEFAULT 0,
    summary_version INTEGER NOT NULL DEFAULT 0,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS user_profile (
    id INTEGER PRIMARY KEY CHECK(id = 1),
    description TEXT NOT NULL DEFAULT '',
    version INTEGER NOT NULL DEFAULT 0,
    profile_covered_seq INTEGER NOT NULL DEFAULT 0,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS dynamic_posts (
    id TEXT PRIMARY KEY,
    author_type TEXT NOT NULL CHECK(author_type IN ('user','agent','system')),
    author_id TEXT NOT NULL DEFAULT '',
    visibility TEXT NOT NULL DEFAULT 'public' CHECK(visibility IN ('public','private')),
    content TEXT NOT NULL DEFAULT '',
    image_refs TEXT NOT NULL DEFAULT '[]',
    source_type TEXT NOT NULL DEFAULT 'user_post',
    source_id TEXT,
    allow_comment INTEGER NOT NULL DEFAULT 1,
    memory_status TEXT NOT NULL DEFAULT 'pending',
    reply_status TEXT NOT NULL DEFAULT 'pending',
    reply_error TEXT,
    status TEXT NOT NULL DEFAULT 'published' CHECK(status IN ('published','deleted')),
    read_only INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE UNIQUE INDEX IF NOT EXISTS uq_dynamic_posts_source
    ON dynamic_posts(author_type, source_type, source_id)
    WHERE source_type != 'user_post' AND source_id IS NOT NULL AND status = 'published';
CREATE INDEX IF NOT EXISTS idx_dynamic_posts_created ON dynamic_posts(created_at DESC);

CREATE TABLE IF NOT EXISTS dynamic_comments (
    id TEXT PRIMARY KEY,
    dynamic_id TEXT NOT NULL REFERENCES dynamic_posts(id) ON DELETE CASCADE,
    author_type TEXT NOT NULL CHECK(author_type IN ('user','agent','system')),
    author_id TEXT NOT NULL DEFAULT '',
    parent_comment_id TEXT,
    content TEXT NOT NULL DEFAULT '',
    source_id TEXT,
    memory_status TEXT NOT NULL DEFAULT 'pending',
    reply_status TEXT NOT NULL DEFAULT 'pending',
    reply_error TEXT,
    status TEXT NOT NULL DEFAULT 'published' CHECK(status IN ('published','deleted')),
    read_only INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE UNIQUE INDEX IF NOT EXISTS uq_dynamic_comments_source
    ON dynamic_comments(author_type, source_id)
    WHERE source_id IS NOT NULL AND status = 'published';
CREATE INDEX IF NOT EXISTS idx_dynamic_comments_post ON dynamic_comments(dynamic_id, created_at);

CREATE TABLE IF NOT EXISTS dynamic_read_state (
    id INTEGER PRIMARY KEY CHECK(id = 1),
    last_read_at TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS diary_state (
    target_date TEXT PRIMARY KEY,
    status TEXT NOT NULL DEFAULT 'none',
    night_attempted INTEGER NOT NULL DEFAULT 0,
    next_day_attempted INTEGER NOT NULL DEFAULT 0,
    post_id TEXT,
    error TEXT,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS media (
    id TEXT PRIMARY KEY,
    kind TEXT NOT NULL,
    mime_type TEXT NOT NULL,
    rel_path TEXT NOT NULL,
    sha256 TEXT NOT NULL,
    size_bytes INTEGER NOT NULL,
    width INTEGER,
    height INTEGER,
    duration_ms INTEGER,
    original_name TEXT,
    status TEXT NOT NULL DEFAULT 'available',
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS call_records (
    id TEXT PRIMARY KEY,
    started_at TEXT,
    ended_at TEXT,
    duration_ms INTEGER NOT NULL DEFAULT 0,
    summary TEXT NOT NULL DEFAULT '',
    read_only INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS proactive_state (
    id INTEGER PRIMARY KEY CHECK(id = 1),
    last_user_activity_at TEXT,
    last_proactive_at TEXT,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS task_state (key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS kv (key TEXT PRIMARY KEY, value TEXT NOT NULL);
"""


class ChatDB:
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
            if current > SCHEMA_VERSION:
                raise RuntimeError(f"聊天数据库版本 {current} 高于程序支持的 {SCHEMA_VERSION}")
            if current < SCHEMA_VERSION:
                self._conn.execute(
                    "INSERT INTO meta(key,value) VALUES('schema_version',?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                    (str(SCHEMA_VERSION),),
                )
            ts = now_iso()
            self._conn.execute("INSERT OR IGNORE INTO context_state(id, updated_at) VALUES(1, ?)", (ts,))
            self._conn.execute("INSERT OR IGNORE INTO user_profile(id, updated_at) VALUES(1, ?)", (ts,))
            self._conn.execute("INSERT OR IGNORE INTO dynamic_read_state(id) VALUES(1)")
            self._conn.execute("INSERT OR IGNORE INTO proactive_state(id, updated_at) VALUES(1, ?)", (ts,))
            self._conn.execute("INSERT OR IGNORE INTO meta(key,value) VALUES('import_available','1')")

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

    def insert(self, table: str, values: dict[str, Any]) -> None:
        keys = list(values)
        self.execute(
            f"INSERT INTO {table} ({', '.join(keys)}) VALUES ({', '.join('?' for _ in keys)})",
            [values[k] for k in keys],
        )

    def update(self, table: str, values: dict[str, Any], where: str, params: Sequence[Any] = ()) -> int:
        assignments = ", ".join(f"{key}=?" for key in values)
        return self.execute(f"UPDATE {table} SET {assignments} WHERE {where}", [*values.values(), *params]).rowcount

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

    # ---------- meta / flags ----------
    def get_meta(self, key: str, default: str = "") -> str:
        row = self.query_one("SELECT value FROM meta WHERE key=?", (key,))
        return str(row["value"]) if row else default

    def set_meta(self, key: str, value: str) -> None:
        self.execute(
            "INSERT INTO meta(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (key, str(value)),
        )

    def import_available(self) -> bool:
        return self.get_meta("import_available", "1") == "1"

    def close_import(self) -> None:
        self.set_meta("import_available", "0")

    # ---------- messages ----------
    def add_message(self, **values: Any) -> dict[str, Any]:
        record = {
            "id": values.pop("id"),
            "role": values.pop("role"),
            "kind": values.pop("kind", "text"),
            "content": values.pop("content", ""),
            "model_content": values.pop("model_content", ""),
            "media_id": values.pop("media_id", None),
            "round_id": values.pop("round_id", None),
            "segment_index": values.pop("segment_index", None),
            "tone": values.pop("tone", None),
            "expression": values.pop("expression", None),
            "status": values.pop("status", "accepted"),
            "read_only": int(values.pop("read_only", 0)),
            "history_only": int(values.pop("history_only", 0)),
            "meta_json": values.pop("meta_json", "{}"),
            "created_at": values.pop("created_at", now_iso()),
        }
        if values:
            raise TypeError(f"未知消息字段：{', '.join(values)}")
        self.insert("messages", record)
        return self.get_message(record["id"]) or record

    def get_message(self, message_id: str) -> dict[str, Any] | None:
        return self.query_one("SELECT * FROM messages WHERE id=?", (message_id,))

    def update_message(self, message_id: str, **fields: Any) -> int:
        return self.update("messages", fields, "id=?", (message_id,))

    def list_messages(self, *, limit: int = 80, before_seq: int | None = None) -> list[dict[str, Any]]:
        params: list[Any] = []
        clause = ""
        if before_seq is not None:
            clause = "WHERE seq < ?"
            params.append(int(before_seq))
        params.append(max(1, min(int(limit), 500)))
        rows = self.query(f"SELECT * FROM messages {clause} ORDER BY seq DESC LIMIT ?", params)
        return rows[::-1]

    def messages_for_round(self, round_id: str) -> list[dict[str, Any]]:
        return self.query("SELECT * FROM messages WHERE round_id=? ORDER BY seq", (round_id,))

    def count_formal_messages(self, start_iso: str, end_iso: str, *, role: str | None = None) -> int:
        sql = (
            "SELECT COUNT(*) FROM messages WHERE read_only=0 AND history_only=0 AND status='displayed' "
            "AND created_at >= ? AND created_at < ?"
        )
        params: list[Any] = [start_iso, end_iso]
        if role:
            sql += " AND role=?"
            params.append(role)
        return int(self.scalar(sql, params, default=0))

    # ---------- rounds ----------
    def create_round(self, round_id: str, meta: dict[str, Any] | None = None) -> None:
        self.execute(
            "INSERT INTO rounds(id,status,memory_state,created_at,meta_json) VALUES(?, 'open','pending',?,?)",
            (round_id, now_iso(), json.dumps(meta or {}, ensure_ascii=False)),
        )

    def finalize_round(self, round_id: str, status: str) -> None:
        self.execute(
            "UPDATE rounds SET status=?, finalized_at=? WHERE id=?",
            (status, now_iso(), round_id),
        )

    def get_round(self, round_id: str) -> dict[str, Any] | None:
        return self.query_one("SELECT * FROM rounds WHERE id=?", (round_id,))

    # ---------- context / profile ----------
    def get_context(self) -> dict[str, Any]:
        return self.query_one("SELECT * FROM context_state WHERE id=1") or {
            "summary": "", "summary_covered_seq": 0, "summary_version": 0
        }

    def get_profile(self) -> dict[str, Any]:
        return self.query_one("SELECT * FROM user_profile WHERE id=1") or {
            "description": "", "version": 0, "profile_covered_seq": 0
        }

    def has_personal_data(self) -> bool:
        checks = (
            "SELECT COUNT(*) FROM messages",
            "SELECT COUNT(*) FROM dynamic_posts",
            "SELECT COUNT(*) FROM dynamic_comments",
            "SELECT COUNT(*) FROM call_records",
            "SELECT COUNT(*) FROM media",
        )
        return any(int(self.scalar(sql, default=0)) > 0 for sql in checks)

    # ---------- kv ----------
    def get_kv(self, key: str, default: str = "") -> str:
        row = self.query_one("SELECT value FROM kv WHERE key=?", (key,))
        return str(row["value"]) if row else default

    def set_kv(self, key: str, value: str) -> None:
        self.execute(
            "INSERT INTO kv(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (key, value),
        )
