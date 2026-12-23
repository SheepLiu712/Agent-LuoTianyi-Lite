"""Lite 本地 SQLite 存储的共享事务与连接封装。

聊天库与记忆库使用相同的连接 PRAGMA、进程内可重入锁、显式事务和嵌套语义：
嵌套事务不创建 savepoint；内层异常若被外层吞掉，外层提交仍会包含内层写入。
"""

from __future__ import annotations

import sqlite3
import threading
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from pathlib import Path
from typing import Any


class SQLiteStore:
    SCHEMA = ""
    SCHEMA_VERSION = 0
    LABEL = "SQLite"

    def __init__(self, path: Path) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._depth = 0
        self._closed = False
        self._conn = sqlite3.connect(str(self.path), check_same_thread=False, isolation_level=None)
        self._conn.row_factory = sqlite3.Row
        try:
            with self._lock:
                # 先只读检查版本/结构，避免在执行任何 PRAGMA 或 DDL 前改动未知或更新版本的数据库
                current = self._read_schema_version()
                if current > self.SCHEMA_VERSION:
                    raise RuntimeError(f"{self.LABEL}数据库版本 {current} 高于程序支持的 {self.SCHEMA_VERSION}")
                self._preflight_schema(current)
                if current < self.SCHEMA_VERSION:
                    self._before_schema_mutation(current)
                self._conn.execute("PRAGMA journal_mode=WAL")
                self._conn.execute("PRAGMA synchronous=NORMAL")
                self._conn.execute("PRAGMA foreign_keys=ON")
                self._conn.execute("PRAGMA busy_timeout=5000")
                self._conn.executescript(self.SCHEMA)
                if current < self.SCHEMA_VERSION:
                    self._migrate_schema(current)
                self._initialize()
        except BaseException:
            try:
                self._conn.close()
            except sqlite3.Error:
                pass
            raise

    def _read_schema_version(self) -> int:
        row = self._conn.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='meta'").fetchone()
        if row is None:
            return 0
        row = self._conn.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()
        if row is None:
            return 0
        try:
            return int(row[0])
        except (TypeError, ValueError) as exc:
            raise RuntimeError(f"{self.LABEL}数据库版本值非法") from exc

    def _existing_tables(self) -> set[str]:
        rows = self._conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"
        ).fetchall()
        return {str(row[0]) for row in rows}

    def _table_columns(self, table: str) -> set[str]:
        return {str(row[1]) for row in self._conn.execute(f'PRAGMA table_info("{table}")').fetchall()}

    def _preflight_schema(self, current: int) -> None:
        """只读结构预检；不一致或未知结构在改动数据库前拒绝。"""

    def _before_schema_mutation(self, current: int) -> None:
        """在执行 PRAGMA/DDL 前完成迁移所需的只读快照等准备工作。"""

    def _migrate_schema(self, current: int) -> None:
        """版本初始化默认路径；需要兼容迁移的子类覆盖此方法。"""
        self._write_schema_version(self.SCHEMA_VERSION)

    def _write_schema_version(self, version: int) -> None:
        self._conn.execute(
            "INSERT INTO meta(key,value) VALUES('schema_version',?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (str(version),),
        )

    def _initialize(self) -> None:
        """子类在 schema 版本初始化后写入必要的单行状态。"""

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
