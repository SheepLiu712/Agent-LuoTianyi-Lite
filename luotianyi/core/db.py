from __future__ import annotations

import logging
import sqlite3
import threading
from collections.abc import Iterable, Iterator, Sequence
from contextlib import contextmanager
from pathlib import Path
from typing import Any

log = logging.getLogger(__name__)

SCHEMA_VERSION = 1

SCHEMA_V1 = """
CREATE TABLE IF NOT EXISTS schema_meta (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS messages (
    seq INTEGER PRIMARY KEY AUTOINCREMENT,
    id TEXT NOT NULL UNIQUE,
    role TEXT NOT NULL CHECK(role IN ('user','assistant','system')),
    kind TEXT NOT NULL DEFAULT 'text',
    content TEXT NOT NULL DEFAULT '',
    model_content TEXT NOT NULL DEFAULT '',
    sound_content TEXT,
    tone TEXT,
    expression TEXT,
    round_id TEXT,
    reply_to TEXT,
    media_id TEXT,
    audio_error TEXT,
    is_fallback INTEGER NOT NULL DEFAULT 0,
    history_only INTEGER NOT NULL DEFAULT 0,
    is_ephemeral INTEGER NOT NULL DEFAULT 0,
    meta_json TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_messages_round ON messages(round_id);
CREATE INDEX IF NOT EXISTS idx_messages_created ON messages(created_at);

CREATE TABLE IF NOT EXISTS chat_rounds (
    id TEXT PRIMARY KEY,
    status TEXT NOT NULL DEFAULT 'open' CHECK(status IN ('open','completed','interrupted','failed')),
    memory_state TEXT NOT NULL DEFAULT 'none' CHECK(memory_state IN ('none','pending','written','failed')),
    frozen_json TEXT,
    created_at TEXT NOT NULL,
    finalized_at TEXT
);

CREATE TABLE IF NOT EXISTS memory_items (
    id TEXT PRIMARY KEY,
    kind TEXT NOT NULL,
    speaker TEXT,
    source_key TEXT NOT NULL UNIQUE,
    source_hash TEXT NOT NULL,
    round_id TEXT,
    reply_to_id TEXT,
    title TEXT,
    content TEXT NOT NULL,
    occurred_at TEXT NOT NULL,
    created_at TEXT NOT NULL,
    history_only INTEGER NOT NULL DEFAULT 0,
    meta_json TEXT NOT NULL DEFAULT '{}'
);
CREATE INDEX IF NOT EXISTS idx_memory_items_kind ON memory_items(kind, occurred_at);
CREATE INDEX IF NOT EXISTS idx_memory_items_round ON memory_items(round_id);

CREATE TABLE IF NOT EXISTS memory_chunks (
    id TEXT PRIMARY KEY,
    memory_id TEXT NOT NULL REFERENCES memory_items(id) ON DELETE CASCADE,
    position INTEGER NOT NULL,
    chunk_text TEXT NOT NULL,
    token_count INTEGER NOT NULL DEFAULT 0,
    embedding BLOB,
    embedding_model TEXT,
    embedding_dim INTEGER,
    content_hash TEXT NOT NULL,
    index_state TEXT NOT NULL DEFAULT 'pending' CHECK(index_state IN ('pending','ready','stale','failed')),
    retry_count INTEGER NOT NULL DEFAULT 0,
    next_retry_at TEXT,
    last_error TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    UNIQUE(memory_id, position)
);
CREATE INDEX IF NOT EXISTS idx_memory_chunks_state ON memory_chunks(index_state, memory_id);

CREATE TABLE IF NOT EXISTS context_state (
    id INTEGER PRIMARY KEY CHECK(id = 1),
    summary TEXT NOT NULL DEFAULT '',
    summary_covered_seq INTEGER NOT NULL DEFAULT 0,
    summary_version INTEGER NOT NULL DEFAULT 0,
    profile_covered_seq INTEGER NOT NULL DEFAULT 0,
    profile_updated_rounds INTEGER NOT NULL DEFAULT 0,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS user_profile (
    id INTEGER PRIMARY KEY CHECK(id = 1),
    description TEXT NOT NULL DEFAULT '',
    version INTEGER NOT NULL DEFAULT 0,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS preferences (
    id INTEGER PRIMARY KEY CHECK(id = 1),
    address TEXT NOT NULL DEFAULT '',
    expression TEXT NOT NULL DEFAULT '',
    wish TEXT NOT NULL DEFAULT '',
    proposal TEXT NOT NULL DEFAULT '',
    agreement TEXT NOT NULL DEFAULT '',
    pending_proposal TEXT NOT NULL DEFAULT '',
    pending_reason TEXT NOT NULL DEFAULT '',
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS dynamic_posts (
    id TEXT PRIMARY KEY,
    author_type TEXT NOT NULL CHECK(author_type IN ('user','agent','system')),
    author_id TEXT NOT NULL DEFAULT '',
    visibility TEXT NOT NULL DEFAULT 'public' CHECK(visibility IN ('public','private')),
    content TEXT NOT NULL DEFAULT '',
    image_refs_json TEXT NOT NULL DEFAULT '[]',
    source_type TEXT NOT NULL DEFAULT 'user_post',
    source_id TEXT,
    allow_comment INTEGER NOT NULL DEFAULT 1,
    memory_policy TEXT NOT NULL DEFAULT 'candidate' CHECK(memory_policy IN ('candidate','disabled')),
    memory_status TEXT NOT NULL DEFAULT 'pending' CHECK(memory_status IN ('pending','written','failed','not_applicable')),
    reply_status TEXT NOT NULL DEFAULT 'pending' CHECK(reply_status IN ('pending','replied','ignored','failed','not_applicable')),
    reply_error TEXT,
    status TEXT NOT NULL DEFAULT 'published' CHECK(status IN ('published','deleted')),
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE UNIQUE INDEX IF NOT EXISTS uq_dynamic_posts_source
    ON dynamic_posts(author_type, author_id, source_type, source_id)
    WHERE source_type != 'user_post' AND source_id IS NOT NULL AND status = 'published';
CREATE UNIQUE INDEX IF NOT EXISTS uq_dynamic_posts_diary_source
    ON dynamic_posts(author_id, source_type, source_id)
    WHERE source_type = 'diary' AND source_id IS NOT NULL AND status = 'published';
CREATE INDEX IF NOT EXISTS idx_dynamic_posts_created ON dynamic_posts(created_at DESC);
CREATE INDEX IF NOT EXISTS idx_dynamic_posts_pending ON dynamic_posts(author_type, reply_status, memory_status);

CREATE TABLE IF NOT EXISTS dynamic_comments (
    id TEXT PRIMARY KEY,
    dynamic_id TEXT NOT NULL REFERENCES dynamic_posts(id) ON DELETE CASCADE,
    author_type TEXT NOT NULL CHECK(author_type IN ('user','agent','system')),
    author_id TEXT NOT NULL DEFAULT '',
    parent_comment_id TEXT,
    content TEXT NOT NULL DEFAULT '',
    source_id TEXT,
    memory_status TEXT NOT NULL DEFAULT 'pending' CHECK(memory_status IN ('pending','written','failed','not_applicable')),
    reply_status TEXT NOT NULL DEFAULT 'pending' CHECK(reply_status IN ('pending','replied','ignored','failed','not_applicable')),
    reply_error TEXT,
    status TEXT NOT NULL DEFAULT 'published' CHECK(status IN ('published','deleted')),
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE UNIQUE INDEX IF NOT EXISTS uq_dynamic_comments_source
    ON dynamic_comments(author_type, author_id, source_id)
    WHERE source_id IS NOT NULL AND status = 'published';
CREATE INDEX IF NOT EXISTS idx_dynamic_comments_post ON dynamic_comments(dynamic_id, created_at);
CREATE INDEX IF NOT EXISTS idx_dynamic_comments_pending ON dynamic_comments(author_type, reply_status, memory_status);

CREATE TABLE IF NOT EXISTS dynamic_read_state (
    id INTEGER PRIMARY KEY CHECK(id = 1),
    last_read_at TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    title TEXT NOT NULL,
    description TEXT NOT NULL DEFAULT '',
    event_type TEXT NOT NULL DEFAULT 'general',
    start_datetime TEXT,
    end_datetime TEXT,
    date_mmdd TEXT,
    is_recurring INTEGER NOT NULL DEFAULT 0,
    is_personal INTEGER NOT NULL DEFAULT 0,
    source TEXT NOT NULL DEFAULT 'system',
    source_url TEXT,
    is_active INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_events_active ON events(is_active, event_type, start_datetime);
CREATE INDEX IF NOT EXISTS idx_events_date_mmdd ON events(date_mmdd);

CREATE TABLE IF NOT EXISTS event_notifications (
    event_id INTEGER NOT NULL,
    trigger_key TEXT NOT NULL,
    notified_at TEXT NOT NULL,
    PRIMARY KEY(event_id, trigger_key)
);

CREATE TABLE IF NOT EXISTS world_task_runs (
    local_date TEXT NOT NULL,
    task_key TEXT NOT NULL,
    status TEXT NOT NULL CHECK(status IN ('running','success','failed')),
    attempts INTEGER NOT NULL DEFAULT 0,
    last_error TEXT,
    started_at TEXT NOT NULL,
    finished_at TEXT,
    detail_json TEXT NOT NULL DEFAULT '{}',
    outcome TEXT,
    PRIMARY KEY(local_date, task_key)
);

CREATE TABLE IF NOT EXISTS media (
    id TEXT PRIMARY KEY,
    kind TEXT NOT NULL CHECK(kind IN ('image','audio','avatar','file')),
    mime_type TEXT NOT NULL,
    path TEXT NOT NULL,
    sha256 TEXT NOT NULL,
    size_bytes INTEGER NOT NULL,
    width INTEGER,
    height INTEGER,
    duration_ms INTEGER,
    original_name TEXT,
    created_at TEXT NOT NULL,
    meta_json TEXT NOT NULL DEFAULT '{}'
);
CREATE INDEX IF NOT EXISTS idx_media_kind ON media(kind, created_at);

CREATE TABLE IF NOT EXISTS call_records (
    id TEXT PRIMARY KEY,
    started_at TEXT NOT NULL,
    ended_at TEXT,
    duration_ms INTEGER NOT NULL DEFAULT 0,
    outcome TEXT NOT NULL DEFAULT 'completed',
    summary TEXT,
    transcript_json TEXT NOT NULL DEFAULT '[]',
    error TEXT,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS knowledge_songs (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL UNIQUE,
    safe_name TEXT NOT NULL,
    uploader TEXT,
    singers_json TEXT NOT NULL DEFAULT '[]',
    introduction TEXT NOT NULL DEFAULT '',
    lyrics TEXT,
    lyric_keywords_json TEXT NOT NULL DEFAULT '[]',
    aliases_json TEXT NOT NULL DEFAULT '[]',
    input_hash TEXT,
    occurred_at TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    memory_id TEXT
);

CREATE TABLE IF NOT EXISTS proactive_state (
    id INTEGER PRIMARY KEY CHECK(id = 1),
    last_user_activity_at TEXT,
    last_proactive_at TEXT,
    welcomed INTEGER NOT NULL DEFAULT 0,
    proactive_count_date TEXT,
    proactive_count INTEGER NOT NULL DEFAULT 0,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS kv (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
"""


class Database:
    """单 SQLite 连接的线程安全同步门面；所有写操作串行化，读操作共享锁。"""

    def __init__(self, path: Path) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._tx_depth = 0
        self._closed = False
        self._conn = sqlite3.connect(str(self.path), check_same_thread=False, isolation_level=None)
        self._conn.row_factory = sqlite3.Row
        with self._lock:
            self._conn.execute("PRAGMA journal_mode=WAL")
            self._conn.execute("PRAGMA synchronous=NORMAL")
            self._conn.execute("PRAGMA foreign_keys=ON")
            self._conn.execute("PRAGMA busy_timeout=5000")
            self._migrate()

    def _migrate(self) -> None:
        self._conn.executescript(SCHEMA_V1)
        row = self._conn.execute("SELECT value FROM schema_meta WHERE key='schema_version'").fetchone()
        current = int(row["value"]) if row else 0
        if current > SCHEMA_VERSION:
            raise RuntimeError(f"数据库版本 {current} 高于本程序支持的 {SCHEMA_VERSION}")
        if current < SCHEMA_VERSION:
            self._conn.execute(
                "INSERT INTO schema_meta(key, value) VALUES('schema_version', ?) "
                "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                (str(SCHEMA_VERSION),),
            )

    @contextmanager
    def transaction(self) -> Iterator[None]:
        with self._lock:
            if self._tx_depth > 0:
                self._tx_depth += 1
                try:
                    yield
                finally:
                    self._tx_depth -= 1
                return
            self._conn.execute("BEGIN IMMEDIATE")
            self._tx_depth = 1
            try:
                yield
            except BaseException:
                self._conn.execute("ROLLBACK")
                raise
            else:
                self._conn.execute("COMMIT")
            finally:
                self._tx_depth = 0

    def execute(self, sql: str, params: Sequence[Any] | dict[str, Any] = ()) -> sqlite3.Cursor:
        with self._lock:
            return self._conn.execute(sql, params)

    def executemany(self, sql: str, seq_of_params: Iterable[Sequence[Any] | dict[str, Any]]) -> sqlite3.Cursor:
        with self._lock:
            return self._conn.executemany(sql, seq_of_params)

    def query(self, sql: str, params: Sequence[Any] | dict[str, Any] = ()) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(sql, params).fetchall()
        return [dict(row) for row in rows]

    def query_one(self, sql: str, params: Sequence[Any] | dict[str, Any] = ()) -> dict[str, Any] | None:
        with self._lock:
            row = self._conn.execute(sql, params).fetchone()
        return dict(row) if row is not None else None

    def scalar(self, sql: str, params: Sequence[Any] | dict[str, Any] = (), default: Any = None) -> Any:
        with self._lock:
            row = self._conn.execute(sql, params).fetchone()
        if row is None:
            return default
        value = row[0]
        return default if value is None else value

    def insert(self, table: str, values: dict[str, Any]) -> None:
        keys = list(values)
        columns = ", ".join(keys)
        placeholders = ", ".join("?" for _ in keys)
        self.execute(
            f"INSERT INTO {table} ({columns}) VALUES ({placeholders})",
            [values[key] for key in keys],
        )

    def update(self, table: str, values: dict[str, Any], where: str, params: Sequence[Any] = ()) -> int:
        assignments = ", ".join(f"{key} = ?" for key in values)
        cursor = self.execute(
            f"UPDATE {table} SET {assignments} WHERE {where}",
            [*values.values(), *params],
        )
        return cursor.rowcount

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

    def __enter__(self) -> "Database":
        return self

    def __exit__(self, *_: object) -> None:
        self.close()
