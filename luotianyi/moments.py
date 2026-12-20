from __future__ import annotations

import logging
import uuid
from typing import Any

from .core.db import Database
from .core.events import EventBus
from .core.timeutil import now_iso
from .memory import MemoryService

log = logging.getLogger(__name__)

AGENT_ID = "luotianyi"


class MomentError(ValueError):
    pass


def _post_view(row: dict[str, Any], *, comment_count: int = 0) -> dict[str, Any]:
    import json

    return {
        "id": row["id"],
        "author_type": row["author_type"],
        "author_id": row["author_id"],
        "visibility": row["visibility"],
        "content": row["content"],
        "image_refs": _loads_list(row.get("image_refs_json")),
        "source_type": row["source_type"],
        "source_id": row.get("source_id"),
        "allow_comment": bool(row["allow_comment"]),
        "memory_status": row["memory_status"],
        "reply_status": row["reply_status"],
        "reply_error": row.get("reply_error"),
        "status": row["status"],
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
        "comment_count": comment_count,
    }


def _loads_list(raw: str | None) -> list:
    import json

    try:
        value = json.loads(raw) if raw else []
        return value if isinstance(value, list) else []
    except ValueError:
        return []


def _comment_view(row: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": row["id"],
        "dynamic_id": row["dynamic_id"],
        "author_type": row["author_type"],
        "author_id": row["author_id"],
        "parent_comment_id": row.get("parent_comment_id"),
        "content": row["content"],
        "reply_status": row["reply_status"],
        "memory_status": row["memory_status"],
        "status": row["status"],
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
    }


class MomentsService:
    """应用内动态/评论/未读与角色动态、评论的本地持久化。"""

    def __init__(self, db: Database, events: EventBus | None = None, memory: MemoryService | None = None) -> None:
        self.db = db
        self.events = events
        self.memory = memory

    # ---------- 用户动作 ----------
    async def publish_user_post(self, content: str, image_refs: list[str] | None = None) -> dict[str, Any]:
        text = (content or "").strip()
        refs = [str(item) for item in (image_refs or []) if str(item).strip()]
        if not text and not refs:
            raise MomentError("动态内容不能为空")
        if len(text) > 5000:
            raise MomentError("动态内容过长")
        post_id = str(uuid.uuid4())
        ts = now_iso()
        with self.db.transaction():
            self.db.insert(
                "dynamic_posts",
                {
                    "id": post_id,
                    "author_type": "user",
                    "author_id": "local",
                    "visibility": "private",
                    "content": text,
                    "image_refs_json": _json(refs),
                    "source_type": "user_post",
                    "source_id": None,
                    "allow_comment": 1,
                    "memory_policy": "candidate" if text else "disabled",
                    "memory_status": "pending" if text else "not_applicable",
                    "reply_status": "pending",
                    "status": "published",
                    "created_at": ts,
                    "updated_at": ts,
                },
            )
        row = self.db.query_one("SELECT * FROM dynamic_posts WHERE id=?", (post_id,))
        if self.events:
            await self.events.emit("moments.updated", reason="user_post", post_id=post_id)
        return _post_view(row)

    async def publish_user_comment(self, post_id: str, content: str, parent_comment_id: str | None = None) -> dict[str, Any]:
        text = (content or "").strip()
        if not text:
            raise MomentError("评论内容不能为空")
        if len(text) > 2000:
            raise MomentError("评论内容过长")
        post = self.db.query_one("SELECT * FROM dynamic_posts WHERE id=? AND status='published'", (post_id,))
        if post is None:
            raise MomentError("动态不存在或已删除")
        if not post["allow_comment"]:
            raise MomentError("这条动态不允许评论")
        if parent_comment_id:
            parent = self.db.query_one(
                "SELECT * FROM dynamic_comments WHERE id=? AND dynamic_id=? AND status='published'",
                (parent_comment_id, post_id),
            )
            if parent is None:
                raise MomentError("要回复的评论不存在")
        comment_id = str(uuid.uuid4())
        ts = now_iso()
        with self.db.transaction():
            self.db.insert(
                "dynamic_comments",
                {
                    "id": comment_id,
                    "dynamic_id": post_id,
                    "author_type": "user",
                    "author_id": "local",
                    "parent_comment_id": parent_comment_id,
                    "content": text,
                    "source_id": None,
                    "memory_status": "pending" if post["source_type"] != "system" else "not_applicable",
                    "reply_status": "pending" if post["source_type"] != "system" else "not_applicable",
                    "status": "published",
                    "created_at": ts,
                    "updated_at": ts,
                },
            )
            self.db.execute("UPDATE dynamic_posts SET updated_at=? WHERE id=?", (ts, post_id))
        row = self.db.query_one("SELECT * FROM dynamic_comments WHERE id=?", (comment_id,))
        if self.events:
            await self.events.emit("moments.updated", reason="user_comment", post_id=post_id, comment_id=comment_id)
        return _comment_view(row)

    # ---------- 角色动作（幂等） ----------
    async def publish_agent_post(
        self,
        *,
        content: str,
        source_type: str,
        source_id: str,
        visibility: str = "public",
        allow_comment: bool = True,
        image_refs: list[str] | None = None,
        memory_policy: str = "candidate",
        author_id: str = AGENT_ID,
        created_at: str | None = None,
    ) -> tuple[dict[str, Any], bool]:
        text = (content or "").strip()
        if not text:
            raise MomentError("动态正文不能为空")
        existing = self.db.query_one(
            "SELECT * FROM dynamic_posts WHERE author_type='agent' AND author_id=? AND source_type=? AND source_id=? AND status='published'",
            (author_id, source_type, source_id),
        )
        if existing:
            return _post_view(existing), False
        post_id = str(uuid.uuid4())
        ts = created_at or now_iso()
        with self.db.transaction():
            self.db.insert(
                "dynamic_posts",
                {
                    "id": post_id,
                    "author_type": "agent",
                    "author_id": author_id,
                    "visibility": visibility if visibility in {"public", "private"} else "public",
                    "content": text,
                    "image_refs_json": _json(image_refs or []),
                    "source_type": source_type,
                    "source_id": source_id,
                    "allow_comment": 1 if allow_comment else 0,
                    "memory_policy": memory_policy if memory_policy in {"candidate", "disabled"} else "candidate",
                    "memory_status": "pending" if memory_policy == "candidate" else "not_applicable",
                    "reply_status": "not_applicable",
                    "status": "published",
                    "created_at": ts,
                    "updated_at": ts,
                },
            )
        row = self.db.query_one("SELECT * FROM dynamic_posts WHERE id=?", (post_id,))
        if self.events:
            await self.events.emit("moments.updated", reason="agent_post", post_id=post_id)
        return _post_view(row), True

    async def publish_agent_reply(
        self,
        *,
        post_id: str,
        content: str,
        parent_comment_id: str | None = None,
        author_id: str = AGENT_ID,
    ) -> tuple[dict[str, Any], bool]:
        text = (content or "").strip()
        if not text:
            raise MomentError("评论正文不能为空")
        post = self.db.query_one("SELECT * FROM dynamic_posts WHERE id=? AND status='published'", (post_id,))
        if post is None:
            raise MomentError("动态不存在或已删除")
        parent = parent_comment_id or post_id
        identity = str(uuid.uuid5(uuid.NAMESPACE_URL, repr((author_id, "local", post_id, parent, f"reply:{post_id}:{parent}"))))
        existing = self.db.query_one("SELECT * FROM dynamic_comments WHERE id=?", (identity,))
        if existing:
            return _comment_view(existing), False
        ts = now_iso()
        with self.db.transaction():
            self.db.insert(
                "dynamic_comments",
                {
                    "id": identity,
                    "dynamic_id": post_id,
                    "author_type": "agent",
                    "author_id": author_id,
                    "parent_comment_id": parent_comment_id,
                    "content": text,
                    "source_id": f"reply:{post_id}:{parent}",
                    "memory_status": "pending",
                    "reply_status": "not_applicable",
                    "status": "published",
                    "created_at": ts,
                    "updated_at": ts,
                },
            )
            self.db.execute("UPDATE dynamic_posts SET updated_at=? WHERE id=?", (ts, post_id))
        row = self.db.query_one("SELECT * FROM dynamic_comments WHERE id=?", (identity,))
        if self.events:
            await self.events.emit("moments.updated", reason="agent_reply", post_id=post_id, comment_id=identity)
        return _comment_view(row), True

    # ---------- 查询 ----------
    async def mark_read(self) -> dict[str, Any]:
        ts = now_iso()
        with self.db.transaction():
            self.db.execute("UPDATE dynamic_read_state SET last_read_at=? WHERE id=1", (ts,))
        if self.events:
            await self.events.emit("moments.updated", reason="read")
        return {"last_read_at": ts, "unread": 0}

    def unread_count(self) -> int:
        row = self.db.query_one("SELECT last_read_at FROM dynamic_read_state WHERE id=1")
        last_read = (row or {}).get("last_read_at") or ""
        posts = self.db.scalar(
            "SELECT COUNT(*) FROM dynamic_posts WHERE status='published' AND created_at > ? AND NOT (author_type='agent' AND source_type='diary')",
            (last_read,),
            default=0,
        )
        comments = self.db.scalar(
            "SELECT COUNT(*) FROM dynamic_comments WHERE status='published' AND created_at > ? AND author_type != 'agent'",
            (last_read,),
            default=0,
        )
        return int(posts) + int(comments)

    def list_posts(self, *, limit: int = 50, before: str | None = None) -> dict[str, Any]:
        clauses = ["status='published'"]
        params: list[Any] = []
        if before:
            clauses.append("created_at < ?")
            params.append(before)
        params.append(max(1, min(int(limit), 200)))
        rows = self.db.query(
            f"SELECT * FROM dynamic_posts WHERE {' AND '.join(clauses)} ORDER BY created_at DESC, id DESC LIMIT ?",
            params,
        )
        posts = []
        for row in rows:
            count = self.db.scalar(
                "SELECT COUNT(*) FROM dynamic_comments WHERE dynamic_id=? AND status='published'", (row["id"],), default=0
            )
            posts.append(_post_view(row, comment_count=int(count)))
        return {"posts": posts, "unread": self.unread_count(), "has_more": len(rows) >= int(limit)}

    def get_post(self, post_id: str) -> dict[str, Any] | None:
        row = self.db.query_one("SELECT * FROM dynamic_posts WHERE id=? AND status='published'", (post_id,))
        if row is None:
            return None
        comments = self.db.query(
            "SELECT * FROM dynamic_comments WHERE dynamic_id=? AND status='published' ORDER BY created_at ASC, id ASC",
            (post_id,),
        )
        view = _post_view(row, comment_count=len(comments))
        view["comments"] = [_comment_view(c) for c in comments]
        return view

    def read_thread(self, post_id: str, *, target_kind: str = "post", target_id: str | None = None) -> list[dict[str, Any]]:
        """按上游口径返回原帖 + 目标及其祖先链（按根到目标顺序），供动态回复使用。"""
        post = self.db.query_one("SELECT * FROM dynamic_posts WHERE id=? AND status='published'", (post_id,))
        if post is None:
            return []
        if not post["content"].strip() and target_kind == "post":
            return []
        messages: list[dict[str, Any]] = []
        if post["content"].strip():
            messages.append({"id": post["id"], "role": "post", "author_type": post["author_type"], "author_id": post["author_id"], "content": post["content"], "created_at": post["created_at"]})
        if target_kind == "comment" and target_id:
            chain: list[dict[str, Any]] = []
            cursor = self.db.query_one(
                "SELECT * FROM dynamic_comments WHERE id=? AND dynamic_id=? AND status='published'", (target_id, post_id)
            )
            seen: set[str] = set()
            while cursor is not None and cursor["id"] not in seen:
                seen.add(cursor["id"])
                chain.append(cursor)
                parent_id = cursor.get("parent_comment_id")
                if not parent_id:
                    break
                cursor = self.db.query_one(
                    "SELECT * FROM dynamic_comments WHERE id=? AND dynamic_id=? AND status='published'", (parent_id, post_id)
                )
            chain.reverse()
            for row in chain:
                if row["content"].strip():
                    messages.append({"id": row["id"], "role": "comment", "author_type": row["author_type"], "author_id": row["author_id"], "content": row["content"], "created_at": row["created_at"]})
        return messages

    # ---------- 动态互动队列 ----------
    def pending_for_reply(self, post_limit: int = 10, comment_limit: int = 20) -> list[dict[str, Any]]:
        targets: dict[str, dict[str, Any]] = {}
        posts = self.db.query(
            "SELECT * FROM dynamic_posts WHERE author_type='user' AND status='published' AND reply_status='pending' "
            "ORDER BY created_at ASC, id ASC LIMIT ?",
            (max(1, int(post_limit)),),
        )
        for row in posts:
            if not row["content"].strip():
                continue
            targets[row["id"]] = {"kind": "post", "post_id": row["id"], "target_id": row["id"], "created_at": row["created_at"]}
        comments = self.db.query(
            "SELECT c.* FROM dynamic_comments c JOIN dynamic_posts p ON p.id=c.dynamic_id "
            "WHERE c.author_type='user' AND c.status='published' AND c.reply_status='pending' AND p.status='published' "
            "AND (p.source_type != 'system') AND (p.visibility='public' OR p.author_type='agent' OR p.allow_comment=1) "
            "ORDER BY c.created_at ASC, c.id ASC LIMIT ?",
            (max(1, int(comment_limit)),),
        )
        for row in comments:
            if not row["content"].strip():
                continue
            targets.setdefault(row["id"], {"kind": "comment", "post_id": row["dynamic_id"], "target_id": row["id"], "created_at": row["created_at"]})
        return sorted(targets.values(), key=lambda t: (t["created_at"], 0 if t["kind"] == "post" else 1, t["target_id"]))

    def pending_for_memory(self, post_limit: int = 10, comment_limit: int = 20) -> list[dict[str, Any]]:
        posts = self.db.query(
            "SELECT * FROM dynamic_posts WHERE status='published' AND memory_policy='candidate' AND memory_status='pending' "
            "AND source_type != 'system' ORDER BY created_at ASC LIMIT ?",
            (max(1, int(post_limit)),),
        )
        result = [{"kind": "post", "post_id": row["id"], "target_id": row["id"]} for row in posts]
        comments = self.db.query(
            "SELECT c.* FROM dynamic_comments c JOIN dynamic_posts p ON p.id=c.dynamic_id "
            "WHERE c.status='published' AND c.memory_status='pending' AND p.status='published' AND p.source_type != 'system' "
            "ORDER BY c.created_at ASC LIMIT ?",
            (max(1, int(comment_limit)),),
        )
        result.extend({"kind": "comment", "post_id": row["dynamic_id"], "target_id": row["id"]} for row in comments)
        return result

    def mark_reply(self, kind: str, target_id: str, status: str, error: str | None = None) -> None:
        table = "dynamic_posts" if kind == "post" else "dynamic_comments"
        self.db.execute(
            f"UPDATE {table} SET reply_status=?, reply_error=?, updated_at=? WHERE id=?",
            (status, (error or "")[:300] or None, now_iso(), target_id),
        )

    def mark_memory(self, kind: str, target_id: str, status: str) -> None:
        table = "dynamic_posts" if kind == "post" else "dynamic_comments"
        self.db.execute(f"UPDATE {table} SET memory_status=?, updated_at=? WHERE id=?", (status, now_iso(), target_id))

    # ---------- 记忆索引 ----------
    async def index_post_memory(self, post_id: str) -> str | None:
        if self.memory is None:
            return None
        row = self.db.query_one("SELECT * FROM dynamic_posts WHERE id=?", (post_id,))
        if row is None or row["status"] != "published":
            return None
        if row["memory_policy"] != "candidate" or not row["content"].strip():
            self.mark_memory("post", post_id, "not_applicable")
            return None
        kind = "diary" if row["source_type"] == "diary" else "dynamic_post"
        try:
            item_id, _ = await self.memory.write_item(
                kind=kind,
                content=row["content"],
                speaker=row["author_type"],
                source_key=f"dynamic_post:{post_id}",
                reply_to_id=None,
                title=None,
                occurred_at=row["created_at"],
                meta={"dynamic_id": post_id, "source_type": row["source_type"], "source_id": row.get("source_id")},
            )
            self.mark_memory("post", post_id, "written")
            return item_id
        except Exception as exc:  # noqa: BLE001
            log.warning("动态记忆写入失败 %s: %s", post_id, exc)
            self.mark_memory("post", post_id, "failed")
            return None

    async def index_comment_memory(self, comment_id: str) -> str | None:
        if self.memory is None:
            return None
        row = self.db.query_one("SELECT * FROM dynamic_comments WHERE id=?", (comment_id,))
        if row is None or row["status"] != "published":
            return None
        post = self.db.query_one("SELECT * FROM dynamic_posts WHERE id=?", (row["dynamic_id"],))
        if post is None or post["source_type"] == "system":
            self.mark_memory("comment", comment_id, "not_applicable")
            return None
        meta: dict[str, Any] = {"dynamic_id": row["dynamic_id"], "parent_comment_id": row.get("parent_comment_id")}
        if row.get("parent_comment_id"):
            meta["parent_source_key"] = f"dynamic_comment:{row['parent_comment_id']}"
        try:
            item_id, _ = await self.memory.write_item(
                kind="dynamic_comment",
                content=row["content"],
                speaker=row["author_type"],
                source_key=f"dynamic_comment:{comment_id}",
                reply_to_id=row.get("parent_comment_id"),
                occurred_at=row["created_at"],
                meta=meta,
            )
            self.mark_memory("comment", comment_id, "written")
            return item_id
        except Exception as exc:  # noqa: BLE001
            log.warning("评论记忆写入失败 %s: %s", comment_id, exc)
            self.mark_memory("comment", comment_id, "failed")
            return None


def _json(value: Any) -> str:
    import json

    return json.dumps(value, ensure_ascii=False)
