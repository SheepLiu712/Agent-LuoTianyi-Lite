"""个人记忆的派生向量索引。名称由构建返回，后续读写必须绑定同一代。"""
from __future__ import annotations

import sqlite3
import threading
import uuid
from contextlib import closing, contextmanager
from pathlib import Path
from typing import Any, Iterator, Protocol

import numpy as np


class IndexCorrupt(ValueError):
    """已打开但不能信任其中的数据，调用方需要提示重建。"""


class VectorIndex(Protocol):
    def reset(self, name: str) -> str: ...
    def upsert(self, name: str, ids: list[str], vectors: list[list[float]]) -> None: ...
    def query(self, name: str, vector: list[float], limit: int) -> list[str]: ...
    def count(self, name: str) -> int: ...
    def delete(self, name: str, ids: list[str]) -> None: ...
    def close(self) -> None: ...


class ChromaVectorIndex:
    """桌面端保留已有 Chroma 集合名、持久化目录和余弦距离。"""

    def __init__(self, index_root: Path):
        self._directory = index_root / "chroma"
        self._client: Any = None
        self._lock = threading.Lock()

    def _open(self):
        with self._lock:
            if self._client is None:
                import chromadb
                from chromadb.config import Settings

                self._directory.mkdir(parents=True, exist_ok=True)
                self._client = chromadb.PersistentClient(
                    path=str(self._directory),
                    settings=Settings(anonymized_telemetry=False, allow_reset=False),
                )
            return self._client

    def reset(self, name: str) -> str:
        client = self._open()
        if any(c.name == name for c in client.list_collections()):
            client.delete_collection(name)
        client.create_collection(name=name, metadata={"hnsw:space": "cosine"})
        return name

    def upsert(self, name: str, ids: list[str], vectors: list[list[float]]) -> None:
        self._open().get_collection(name).upsert(ids=ids, embeddings=vectors)

    def query(self, name: str, vector: list[float], limit: int) -> list[str]:
        result = self._open().get_collection(name).query(
            query_embeddings=[vector], n_results=limit, include=["distances"]
        )
        return result["ids"][0]

    def count(self, name: str) -> int:
        return int(self._open().get_collection(name).count())

    def delete(self, name: str, ids: list[str]) -> None:
        self._open().get_collection(name).delete(ids=ids)

    def close(self) -> None:
        with self._lock:
            if self._client is not None:
                # 早期 Chroma 1.x 客户端没有公开 close。
                if hasattr(self._client, "close"):
                    self._client.close()
                self._client = None


def _unit(vector: list[float]) -> np.ndarray:
    data = np.asarray(vector, dtype=np.float64)
    if data.ndim != 1 or not data.size:
        raise ValueError("向量必须是一维非空数组")
    norm = np.linalg.norm(data)
    if not np.isfinite(norm) or norm == 0:
        raise ValueError("向量范数无效")
    return (data / norm).astype("<f4")


class SQLiteVectorIndex:
    """每个档案独用一个派生库。每次操作在同一工作线程内开闭连接。"""

    def __init__(self, index_root: Path):
        self._path = index_root / "vectors.sqlite"
        self._lock = threading.Lock()

    def reset(self, name: str) -> str:
        generation = f"{name}_{uuid.uuid4().hex}"
        with self._lock:
            # 只在用户已确认的显式重建中替换旧库，包括无法打开的损坏库。
            self._path.parent.mkdir(parents=True, exist_ok=True)
            self._path.unlink(missing_ok=True)
            with closing(sqlite3.connect(self._path)) as db, db:
                db.execute("CREATE TABLE metadata (generation TEXT NOT NULL, dimensions INTEGER)")
                db.execute("INSERT INTO metadata VALUES (?, NULL)", (generation,))
                db.execute("CREATE TABLE vectors (id TEXT PRIMARY KEY, data BLOB NOT NULL) WITHOUT ROWID")
        return generation

    @contextmanager
    def _open(self, name: str) -> Iterator[tuple[sqlite3.Connection, int | None]]:
        # mode=rw 保证缺失的索引不能被隐式创建成空结果。
        with self._lock, closing(sqlite3.connect(self._path.resolve().as_uri() + "?mode=rw", uri=True)) as db, db:
            generation, dimensions = db.execute("SELECT generation, dimensions FROM metadata").fetchone()
            if generation != name:
                raise ValueError("向量索引代次不匹配")
            yield db, dimensions

    def upsert(self, name: str, ids: list[str], vectors: list[list[float]]) -> None:
        if not ids or len(ids) != len(vectors):
            raise ValueError("分块与向量数量不一致")
        rows = [_unit(v) for v in vectors]
        with self._open(name) as (db, dimensions):
            if dimensions is None:
                dimensions = rows[0].size
                db.execute("UPDATE metadata SET dimensions=?", (dimensions,))
            if any(row.size != dimensions for row in rows):
                raise ValueError("索引写入维度不匹配")
            db.executemany("INSERT OR REPLACE INTO vectors VALUES (?, ?)",
                           ((key, row.tobytes()) for key, row in zip(ids, rows)))

    def query(self, name: str, vector: list[float], limit: int) -> list[str]:
        query = _unit(vector)
        top: list[tuple[float, str]] = []
        with self._open(name) as (db, dimensions):
            if dimensions is not None and dimensions != query.size:
                raise ValueError("查询向量维度不匹配")
            cursor = db.execute("SELECT id, data FROM vectors")
            while rows := cursor.fetchmany(256):
                if dimensions is None or any(len(blob) != query.nbytes for _, blob in rows):
                    raise IndexCorrupt("索引中的向量长度无效")
                block = np.frombuffer(b"".join(blob for _, blob in rows), dtype="<f4").reshape(len(rows), dimensions)
                norms = np.einsum("ij,ij->i", block, block)
                if not np.allclose(norms, 1, atol=1e-5):
                    raise IndexCorrupt("索引中的向量损坏")
                scores = np.einsum("ij,j->i", block, query, dtype=np.float64)
                top.extend((-float(score), row[0]) for row, score in zip(rows, scores))
                top.sort()
                del top[limit:]
        return [key for _, key in top]

    def count(self, name: str) -> int:
        with self._open(name) as (db, _):
            return db.execute("SELECT COUNT(*) FROM vectors").fetchone()[0]

    def delete(self, name: str, ids: list[str]) -> None:
        with self._open(name) as (db, _):
            db.executemany("DELETE FROM vectors WHERE id=?", ((key,) for key in ids))

    def close(self) -> None:
        """连接随操作关闭，等待并发扫描结束。"""
        with self._lock:
            pass
