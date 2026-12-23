from __future__ import annotations

import asyncio
import json
import logging
import re
from datetime import timedelta
from typing import Any

from agentluo_lite.infrastructure.events import EventBus
from agentluo_lite.infrastructure.models.client import ModelClient, ModelNotReady
from agentluo_lite.interaction.social.moments import MomentsService
from agentluo_lite.infrastructure.platform.paths import ProfilePaths
from agentluo_lite.character.cognition.prompts import PromptLibrary
from agentluo_lite.infrastructure.models.config import ModelConfigService, build_preference_context
from agentluo_lite.infrastructure.storage.chat_db import ChatDB
from agentluo_lite.infrastructure.textutil import row_meta, strip_code_fence
from agentluo_lite.infrastructure.timeutil import BEIJING, beijing_now, local_date_of, now_iso

log = logging.getLogger(__name__)


class DynamicInteractionRunner:
    """动态互动：约每 240 秒检查待处理帖/评论；天依对原帖与评论都可回复或明确不回复。"""

    def __init__(
        self,
        db: ChatDB,
        moments: MomentsService,
        config: ModelConfigService,
        client: ModelClient,
        prompts: PromptLibrary,
        events: EventBus | None = None,
        *,
        post_limit: int = 10,
        comment_limit: int = 20,
    ) -> None:
        self.db = db
        self.moments = moments
        self.config = config
        self.client = client
        self.prompts = prompts
        self.events = events
        self.post_limit = post_limit
        self.comment_limit = comment_limit
        self._lock = asyncio.Lock()

    async def _generate_reply(self, target: dict[str, Any]) -> tuple[bool, str]:
        thread = self.moments.read_thread(target["post_id"], target_kind=target["kind"], target_id=target["target_id"])
        if not thread:
            return False, ""
        target_message = thread[-1]["content"]
        message_list = "\n".join(
            f"{'用户' if m['author_type'] == 'user' else '洛天依'}：{m['content']}" for m in thread
        )
        prefs = self.config.preferences()
        user_name = prefs.get("address") or "朋友"
        _address_instruction, preference_block = build_preference_context(prefs)
        prompt = self.prompts.render(
            "dynamic_reply_prompt",
            character_name=self.prompts.character_name,
            user_name=user_name,
            item_type="dynamic_post" if target["kind"] == "post" else "dynamic_comment",
            message_list=message_list,
            target_message=target_message,
            must_reply="false",
            preference_context=preference_block,
        )
        answer = await self.client.chat(
            "function", [{"role": "user", "content": prompt}], json_mode=True, temperature=0.7, max_tokens=500
        )
        data = json.loads(strip_code_fence(answer))
        if not isinstance(data, dict) or not isinstance(data.get("should_reply"), bool) or not isinstance(data.get("reply"), str):
            raise ValueError("动态回复格式不符合约定")
        should_reply = bool(data["should_reply"])
        reply = data["reply"].strip()
        if should_reply and not reply:
            raise ValueError("需要回复但正文为空")
        if not should_reply:
            return False, ""
        return True, reply

    async def run_once(self) -> dict[str, int]:
        async with self._lock:
            memory_counts = await self.moments.index_pending_memory(self.post_limit, self.comment_limit)
            counts = {"replied": 0, "ignored": 0, "failed": 0, "memory_written": memory_counts["written"], "memory_failed": memory_counts["failed"]}
            targets = self.moments.pending_for_reply(self.post_limit, self.comment_limit)
            if not targets:
                return counts
            if not self.config.endpoint("function").ready:
                counts["skipped"] = len(targets)
                return counts
            for target in targets:
                kind = target["kind"]
                target_id = target["target_id"]
                try:
                    if kind == "comment":
                        already = self.db.query_one(
                            "SELECT id FROM dynamic_comments WHERE author_type='agent' AND dynamic_id=? AND parent_comment_id=? AND status='published'",
                            (target["post_id"], target_id),
                        )
                    else:
                        already = self.db.query_one(
                            "SELECT id FROM dynamic_comments WHERE author_type='agent' AND dynamic_id=? AND source_id=? AND status='published'",
                            (target["post_id"], f"reply:{target['post_id']}:{target['post_id']}"),
                        )
                    if already:
                        self.moments.mark_reply(kind, target_id, "replied")
                        counts["replied"] += 1
                        continue
                    should_reply, reply = await self._generate_reply(target)
                    if not should_reply:
                        self.moments.mark_reply(kind, target_id, "ignored")
                        counts["ignored"] += 1
                        continue
                    parent_id = target_id if kind == "comment" else None
                    await self.moments.publish_agent_reply(post_id=target["post_id"], parent_comment_id=parent_id, content=reply)
                    self.moments.mark_reply(kind, target_id, "replied")
                    counts["replied"] += 1
                except ModelNotReady:
                    counts["skipped"] = counts.get("skipped", 0) + 1
                except Exception as exc:  # noqa: BLE001
                    log.warning("动态回复失败：%s", type(exc).__name__)
                    self.moments.mark_reply(kind, target_id, "failed", str(exc)[:200])
                    counts["failed"] += 1
            if self.events:
                await self.events.emit("dynamics.checked", **counts)
            return counts


class DiaryService:
    """私密日记状态机（北京时间）：22 点/达标一次；未写成仅次日补试一次；发布按目标日期幂等。"""

    THRESHOLD = 50

    def __init__(
        self,
        profile: ProfilePaths,
        db: ChatDB,
        moments: MomentsService,
        memory: Any,
        config: ModelConfigService,
        client: ModelClient,
        prompts: PromptLibrary,
        events: EventBus | None = None,
        *,
        threshold: int = THRESHOLD,
        clock=None,
    ) -> None:
        self.profile = profile
        self.db = db
        self.moments = moments
        self.memory = memory
        self.config = config
        self.client = client
        self.prompts = prompts
        self.events = events
        self.threshold = threshold
        self._clock = clock or beijing_now
        self._lock = asyncio.Lock()
        self._checked_dates: set[str] = set()

    def _state(self, target_date: str) -> dict[str, Any]:
        row = self.db.query_one("SELECT * FROM diary_state WHERE target_date=?", (target_date,))
        return row or {"target_date": target_date, "status": "none", "night_attempted": 0, "next_day_attempted": 0, "post_id": None, "error": None}

    def _save_state(self, target_date: str, **fields: Any) -> None:
        current = self._state(target_date)
        current.update(fields)
        current["updated_at"] = now_iso()
        self.db.execute(
            "INSERT INTO diary_state(target_date,status,night_attempted,next_day_attempted,post_id,error,updated_at) "
            "VALUES(?,?,?,?,?,?,?) ON CONFLICT(target_date) DO UPDATE SET status=excluded.status, "
            "night_attempted=excluded.night_attempted, next_day_attempted=excluded.next_day_attempted, "
            "post_id=excluded.post_id, error=excluded.error, updated_at=excluded.updated_at",
            (
                target_date, current.get("status") or "none", int(current.get("night_attempted") or 0),
                int(current.get("next_day_attempted") or 0), current.get("post_id"), current.get("error"), current["updated_at"],
            ),
        )

    def formal_messages_for_date(self, target_date: str) -> list[dict[str, Any]]:
        rows = self.db.query(
            "SELECT * FROM messages WHERE status='displayed' AND read_only=0 AND history_only=0 ORDER BY seq"
        )
        return [r for r in rows if local_date_of(r["created_at"], BEIJING) == target_date]

    def _published_post(self, target_date: str) -> dict[str, Any] | None:
        return self.db.query_one(
            "SELECT * FROM dynamic_posts WHERE source_type='diary' AND source_id=? AND status='published'",
            (f"diary:{target_date}",),
        )

    async def _attempt(self, target_date: str, opportunity: str) -> dict[str, Any]:
        """opportunity: 'night' | 'next_day'。返回本次结果。"""
        state = self._state(target_date)
        if self._published_post(target_date):
            self._save_state(target_date, status="published", post_id=(self._published_post(target_date) or {}).get("id"))
            return {"date": target_date, "status": "already_published"}
        if opportunity == "night" and int(state.get("night_attempted") or 0):
            return {"date": target_date, "status": "already_attempted"}
        if opportunity == "next_day" and int(state.get("next_day_attempted") or 0):
            return {"date": target_date, "status": "already_attempted"}
        if opportunity == "next_day" and int(state.get("night_attempted") or 0) and state.get("status") == "published":
            return {"date": target_date, "status": "already_published"}
        rows = self.formal_messages_for_date(target_date)
        if len(rows) < self.threshold:
            return {"date": target_date, "status": "below_threshold", "count": len(rows)}
        # 冻结材料并先记录本次机会已使用（无论成败都不再重复）
        if opportunity == "night":
            self._save_state(target_date, night_attempted=1, status="attempting")
        else:
            self._save_state(target_date, next_day_attempted=1, status="attempting")
        if not self.config.endpoint("function").ready:
            self._save_state(target_date, status="failed", error="功能模型未就绪")
            return {"date": target_date, "status": "failed", "error": "功能模型未就绪"}
        # 只取目标日最后 60 条正式材料
        lines: list[str] = []
        for row in rows[-60:]:
            if row["role"] == "user":
                content = row["content"]
                if row["kind"] == "image":
                    desc = row_meta(row).get("image_description") or ""
                    content = f"[图片]{('：' + desc) if desc else '（未能识别）'}"
                lines.append(f"用户：{content}")
            elif row["kind"] in {"text", "sing"}:
                lines.append(f"我：{row['content']}")
        prefs = self.config.preferences()
        user_name = prefs.get("address") or "你"
        _address_instruction, preference_block = build_preference_context(prefs)
        prompt = self.prompts.render(
            "diary_prompt",
            character_name=self.prompts.character_name,
            character_persona=self.prompts.character_persona,
            speaking_style=self.prompts.speaking_style,
            diary_date=target_date,
            user_name=user_name,
            conversation_materials="\n".join(lines) or "今天没有特别的互动记录。",
            preference_context=preference_block,
        )
        try:
            raw = await self.client.chat(
                "function", [{"role": "user", "content": prompt}], temperature=0.7, max_tokens=600
            )
            body = self._format_diary(raw, target_date)
            if not body:
                raise ValueError("日记正文为空")
            post, _created = await self.moments.publish_diary(target_date=target_date, content=body)
            try:
                await self.memory.write_dynamic_post(self.db.query_one("SELECT * FROM dynamic_posts WHERE id=?", (post["id"],)))
            except Exception:  # noqa: BLE001
                pass
            self._save_state(target_date, status="published", post_id=post["id"], error=None)
            if self.events:
                await self.events.emit("diary.published", target_date=target_date, post_id=post["id"])
            return {"date": target_date, "status": "published", "post_id": post["id"]}
        except Exception as exc:  # noqa: BLE001
            log.warning("日记生成/发布失败：%s", type(exc).__name__)
            self._save_state(target_date, status="failed", error=f"{type(exc).__name__}")
            if self.events:
                await self.events.emit("diary.failed", target_date=target_date, error=type(exc).__name__)
            return {"date": target_date, "status": "failed", "error": type(exc).__name__}

    @staticmethod
    def _format_diary(raw: str, target_date: str) -> str:
        text = re.sub(r"<think>.*?</think>", "", raw or "", flags=re.S).strip()
        text = re.sub(r"```[a-zA-Z]*\s*|\s*```", "", text).strip()
        lines = text.splitlines()
        mood = ""
        body_lines: list[str] = []
        for line in lines:
            stripped = line.strip()
            if not stripped:
                if body_lines:
                    body_lines.append("")
                continue
            match = re.match(r"^(?:心情|情绪)\s*[:：]\s*(.+)$", stripped)
            if match and not mood and not body_lines:
                mood = match.group(1).strip()[:20]
                continue
            if not body_lines and stripped in {"正文", "日记"}:
                continue
            body_lines.append(stripped)
        body = "\n".join(body_lines).strip()
        if not body:
            return ""
        prefix = f"{target_date} · 心情: {mood}\n\n" if mood else ""
        return prefix + body[:1200]

    async def check(self, *, startup: bool = False, crossed_midnight: bool = False) -> list[dict[str, Any]]:
        """时钟检查与消息提交/启动/跨零点触发；内部单飞与幂等。"""
        async with self._lock:
            now = self._clock()
            today = now.date().isoformat()
            yesterday = (now.date() - timedelta(days=1)).isoformat()
            results: list[dict[str, Any]] = []
            # 次日补试：仅在启动或持续运行跨零点时对“昨天”补一次
            if startup or crossed_midnight:
                state_y = self._state(yesterday)
                if not self._published_post(yesterday) and not int(state_y.get("next_day_attempted") or 0):
                    if len(self.formal_messages_for_date(yesterday)) >= self.threshold:
                        results.append(await self._attempt(yesterday, "next_day"))
            # 当晚：22 点后达标即可尝试一次（晚于 22 点启动也检查）
            if now.hour >= 22:
                state_t = self._state(today)
                if not self._published_post(today) and not int(state_t.get("night_attempted") or 0):
                    if len(self.formal_messages_for_date(today)) >= self.threshold:
                        results.append(await self._attempt(today, "night"))
            return results

    async def on_startup(self) -> list[dict[str, Any]]:
        return await self.check(startup=True)

    async def on_midnight_crossed(self) -> list[dict[str, Any]]:
        return await self.check(crossed_midnight=True)

    async def on_messages_changed(self) -> list[dict[str, Any]]:
        return await self.check()
