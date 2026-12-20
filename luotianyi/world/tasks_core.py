from __future__ import annotations

import json
import logging
import re
from datetime import date, datetime, timedelta
from typing import Any

import httpx

from ..config import Config
from ..core.activity import EventStore
from ..core.db import Database
from ..core.jsonutil import parse_json
from ..core.llm import LLMError
from ..core.timeutil import get_zone, local_now, now_iso, parse_iso, to_local_iso
from ..moments import MomentsService
from ..prompts import PromptLibrary
from .scheduler import Outcome

log = logging.getLogger(__name__)

BILI_SPACE_API = "https://api.bilibili.com/x/polymer/web-dynamic/v1/feed/space"
BILI_HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/130.0 Safari/537.36",
    "Referer": "https://space.bilibili.com/",
    "Accept": "application/json, text/plain, */*",
}


class _TaskBase:
    key = ""
    title = ""

    def __init__(self, config: Config) -> None:
        self.config = config
        self.tz_name = str(config.get("world.timezone") or "Asia/Shanghai")

    def enabled(self) -> bool:
        return bool(self.config.get(f"world.tasks.{self.key}.enabled", True))

    def option(self, name: str, default: Any = None) -> Any:
        return self.config.get(f"world.tasks.{self.key}.{name}", default)


class ExpiredEventCleanupTask(_TaskBase):
    key = "expired_event_cleanup"
    title = "过期事件清理"

    def __init__(self, config: Config, events: EventStore) -> None:
        super().__init__(config)
        self.events = events

    async def run(self) -> Outcome:
        purged = self.events.purge_expired(today=local_now(self.tz_name).date(), tz_name=self.tz_name)
        return Outcome.completed(f"清理了 {purged} 条过期事件", purged=purged)


class BiliDynamicFetcherTask(_TaskBase):
    key = "bili_dynamic_fetcher"
    title = "B站官方动态同步"

    def __init__(
        self,
        config: Config,
        db: Database,
        events: EventStore,
        llm: Any,
        prompts: PromptLibrary,
        *,
        client: httpx.AsyncClient | None = None,
        home_dir: Any | None = None,
    ) -> None:
        super().__init__(config)
        self.db = db
        self.events = events
        self.llm = llm
        self.prompts = prompts
        self.client = client
        self.home_dir = home_dir
        self._owns_client = client is None

    def _cookie_header(self) -> str | None:
        path_value = str(self.option("cookie_file", "") or "").strip()
        if not path_value:
            return None
        from pathlib import Path

        path = Path(path_value)
        if not path.is_absolute() and self.home_dir is not None:
            path = Path(self.home_dir) / path
        if not path.is_file():
            return None
        try:
            raw = path.read_text(encoding="utf-8").strip()
        except OSError:
            return None
        return raw or None

    @staticmethod
    def _extract_items(payload: dict[str, Any]) -> list[dict[str, Any]]:
        if payload.get("code") not in (0, None):
            raise LLMError(f"B站接口错误 code={payload.get('code')} message={payload.get('message')}")
        data = payload.get("data") or {}
        items = data.get("items")
        if not isinstance(items, list):
            raise LLMError("B站接口响应缺少 items")
        return items

    @staticmethod
    def _parse_item(item: dict[str, Any], tz_name: str) -> dict[str, Any] | None:
        if not isinstance(item, dict):
            return None
        dyn_id = str(item.get("id_str") or "")
        if not dyn_id:
            return None
        modules = item.get("modules") or {}
        tag = ((modules.get("module_tag") or {}).get("text")) or ""
        dynamic = modules.get("module_dynamic") or {}
        major = dynamic.get("major") or {}
        desc = ((dynamic.get("desc") or {}).get("text")) or ""
        parts: list[str] = []
        if desc:
            parts.append(desc)
        opus = major.get("opus") or {}
        if opus:
            for key in ("title", "summary", "content"):
                value = opus.get(key)
                if isinstance(value, str) and value.strip():
                    parts.append(value.strip())
        archive = major.get("archive") or {}
        if archive:
            for key in ("title", "desc"):
                value = archive.get(key)
                if isinstance(value, str) and value.strip():
                    parts.append(value.strip())
        article = major.get("article") or {}
        if article:
            for key in ("title", "desc"):
                value = article.get(key)
                if isinstance(value, str) and value.strip():
                    parts.append(value.strip())
        text = "\n".join(dict.fromkeys(p for p in parts if p)).strip()
        author = modules.get("module_author") or {}
        pub_ts = author.get("pub_ts") or item.get("pub_ts")
        if pub_ts:
            try:
                published = datetime.fromtimestamp(float(pub_ts), tz=get_zone(tz_name))
            except (TypeError, ValueError, OSError):
                published = local_now(tz_name)
        else:
            published = local_now(tz_name)
        return {
            "id": dyn_id,
            "pinned": "置顶" in tag,
            "text": text[:4000],
            "published_at": published.isoformat(),
            "source_url": f"https://www.bilibili.com/opus/{dyn_id}",
            "title": (text.splitlines()[0][:40] if text else "官方动态"),
        }

    async def _fetch(self, uid: str) -> list[dict[str, Any]]:
        headers = dict(BILI_HEADERS)
        cookie = self._cookie_header()
        if cookie:
            headers["Cookie"] = cookie
        params = {
            "host_mid": uid,
            "type": "all",
            "platform": "web",
            "features": "itemOpusStyle",
            "web_location": "333.1365",
        }
        client = self.client
        owns = False
        if client is None:
            client = httpx.AsyncClient(follow_redirects=True)
            owns = True
        try:
            response = await client.get(BILI_SPACE_API, params=params, headers=headers, timeout=20)
            if response.status_code != 200:
                raise LLMError(f"B站接口 HTTP {response.status_code}" + ("（可能需要有效的 Cookie 文件）" if not cookie else ""))
            try:
                payload = response.json()
            except ValueError as exc:
                raise LLMError("B站接口返回非 JSON 响应") from exc
        finally:
            if owns:
                await client.aclose()
        return self._extract_items(payload)

    async def _parse_events_with_llm(self, raw: dict[str, Any]) -> list[dict[str, Any]]:
        if not str(raw["text"]).strip():
            return []
        try:
            prompt = self.prompts.render(
                "bili_dynamic_fetcher_prompt",
                publish_time=to_local_iso(raw["published_at"], self.tz_name),
                content=raw["text"],
            )
            answer = await self.llm.chat(
                [{"role": "user", "content": prompt}], provider="assist", json_mode=True, temperature=0.1, max_tokens=1200
            )
            data = parse_json(answer)
            if isinstance(data, list):
                return [e for e in data if isinstance(e, dict)]
        except Exception as exc:  # noqa: BLE001
            log.info("B站动态 LLM 解析失败，改用规则解析：%s", exc)
        return self._rule_parse(raw)

    def _rule_parse(self, raw: dict[str, Any]) -> list[dict[str, Any]]:
        text = raw["text"]
        lowered = text.lower()
        if not any(word in lowered for word in ("直播", "演唱会", "巡演", "音乐会", "演出", "上线", "发布")):
            return []
        match = re.search(r"(20\d{2})[年\-/.](\d{1,2})[月\-/.](\d{1,2})", text)
        start = ""
        if match:
            try:
                start = datetime(int(match.group(1)), int(match.group(2)), int(match.group(3)), 19, 0).isoformat()
            except ValueError:
                start = ""
        if not start:
            return []
        event_type = "livestream" if "直播" in text else "concert" if ("演唱会" in text or "音乐会" in text) else "general"
        return [
            {
                "event_type": event_type,
                "title": raw["title"][:40],
                "description": text[:120].replace("\n", " "),
                "start_time": start,
                "end_time": "",
            }
        ]

    def _seen_ids(self, uid: str) -> list[str]:
        raw = self.db.scalar("SELECT value FROM kv WHERE key=?", (f"bili_seen:{uid}",), default="[]")
        try:
            value = json.loads(raw)
            return [str(x) for x in value] if isinstance(value, list) else []
        except ValueError:
            return []

    async def run(self) -> Outcome:
        uid = str(self.option("bilibili_uid", "36081646") or "36081646").strip()
        if not uid.isdigit():
            return Outcome.failed("bilibili_uid 配置非法")
        items = await self._fetch(uid)
        parsed_items = [p for p in (self._parse_item(i, self.tz_name) for i in items) if p is not None]
        seen = self._seen_ids(uid)
        seen_set = set(seen)
        fresh: list[dict[str, Any]] = []
        for raw in parsed_items:
            if raw["id"] in seen_set:
                if raw["pinned"]:
                    continue
                break
            fresh.append(raw)
        use_llm = bool(self.option("llm_enabled", True)) and self.llm.is_configured("assist", require_key=False)
        created = 0
        updated = 0
        errors: list[str] = []
        for raw in fresh:
            candidates = await self._parse_events_with_llm(raw) if use_llm else self._rule_parse(raw)
            for event in candidates:
                try:
                    title = str(event.get("title") or raw["title"]).strip()[:100]
                    event_type = str(event.get("event_type") or "general")
                    if event_type not in {"concert", "livestream", "general"}:
                        event_type = "general"
                    start_raw = str(event.get("start_time") or "").strip()
                    end_raw = str(event.get("end_time") or "").strip()
                    start_parsed = parse_iso(start_raw) if start_raw else None
                    if start_parsed is None:
                        continue
                    # 无时区的时间字符串按本地时区理解
                    if start_parsed.tzinfo is None:
                        start_parsed = start_parsed.replace(tzinfo=get_zone(self.tz_name))
                    end_parsed = parse_iso(end_raw) if end_raw else None
                    _, was_created = self.events.add_event(
                        title=title,
                        description=str(event.get("description") or ""),
                        event_type=event_type,
                        start_datetime=start_parsed,
                        end_datetime=end_parsed,
                        source="bilibili",
                        source_url=raw["source_url"],
                        tz_name=self.tz_name,
                    )
                    if was_created:
                        created += 1
                    else:
                        updated += 1
                except Exception as exc:  # noqa: BLE001
                    errors.append(f"{raw['id']}: {exc}")
        new_seen = [raw["id"] for raw in fresh] + seen
        deduped = list(dict.fromkeys(new_seen))[:200]
        with self.db.transaction():
            self.db.execute(
                "INSERT INTO kv(key, value) VALUES(?, ?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                (f"bili_seen:{uid}", json.dumps(deduped)),
            )
        if errors:
            return Outcome.failed("部分动态解析失败：" + "; ".join(errors[:3]), fetched=len(fresh), created=created, updated=updated)
        return Outcome.completed(
            f"拉取 {len(fresh)} 条新动态，新增 {created} 个事件", fetched=len(fresh), created=created, updated=updated
        )


class DiaryTask(_TaskBase):
    key = "diary"
    title = "每日日记"

    def __init__(
        self,
        config: Config,
        db: Database,
        llm: Any,
        moments: MomentsService,
        prompts: PromptLibrary,
        preferences: Any,
    ) -> None:
        super().__init__(config)
        self.db = db
        self.llm = llm
        self.moments = moments
        self.prompts = prompts
        self.preferences = preferences

    async def run(self) -> Outcome:
        tz_name = str(self.config.get("world.tasks.diary.timezone") or self.tz_name)
        target_date = (local_now(tz_name).date() - timedelta(days=1)).isoformat()
        min_messages = int(self.option("min_daily_messages", 1) or 0)
        source_id = f"diary:luotianyi:local:{target_date}"
        existing = self.db.query_one(
            "SELECT id FROM dynamic_posts WHERE source_type='diary' AND source_id=? AND status='published'", (source_id,)
        )
        if existing:
            return Outcome.skipped(f"{target_date} 的日记已经写过了", date=target_date)
        rows = self.db.query(
            "SELECT * FROM messages WHERE is_ephemeral=0 AND history_only=0 AND role IN ('user','assistant') "
            "AND kind IN ('text','image','voice') ORDER BY seq DESC LIMIT 200"
        )
        day_rows = [r for r in rows if to_local_iso(r["created_at"], tz_name)[:10] == target_date and str(r["content"]).strip()]
        user_count = sum(1 for r in day_rows if r["role"] == "user")
        if user_count < max(1, min_messages) or not day_rows:
            return Outcome.skipped(f"{target_date} 没有足够的聊天素材", date=target_date, materials=len(day_rows))
        if not self.llm.is_configured("assist", require_key=False):
            return Outcome.failed("未配置辅助模型，无法写日记", date=target_date)
        lines = []
        for row in day_rows[-30:][::-1]:
            speaker = "用户" if row["role"] == "user" else "我"
            body = row["content"]
            if row["kind"] == "image" and row["role"] == "user":
                body = f"（发来一张图片：{row['content']}）"
            lines.append(f"{speaker}：{body}")
        address = self.preferences.effective().get("address") or "你"
        prompt = self.prompts.render(
            "diary_prompt",
            character_name=self.prompts.character_name,
            character_persona=self.prompts.character_persona,
            speaking_style=self.prompts.speaking_style,
            diary_date=target_date,
            user_name=address,
            conversation_materials="\n".join(lines),
        )
        try:
            raw = await self.llm.chat(
                [{"role": "user", "content": prompt}], provider="assist", temperature=0.7, max_tokens=600
            )
        except Exception as exc:  # noqa: BLE001
            return Outcome.failed(f"日记生成失败：{exc}", date=target_date)
        body = _parse_diary(raw)
        if not body:
            return Outcome.failed("日记模型返回空正文", date=target_date)
        header = ""
        first_line, _, rest = body.partition("\n")
        content = body
        if first_line.strip().startswith("心情"):
            header = re.sub(r"<think>.*?</think>", "", body, flags=re.S).strip()
        entry = self._format_diary(raw, target_date)
        try:
            post, created = await self.moments.publish_agent_post(
                content=entry,
                source_type="diary",
                source_id=source_id,
                visibility="private",
                allow_comment=False,
            )
        except Exception as exc:  # noqa: BLE001
            return Outcome.failed(f"日记保存失败：{exc}", date=target_date)
        await self.moments.index_post_memory(post["id"])
        return Outcome.completed(f"写好了 {target_date} 的日记", date=target_date, post_id=post["id"], created=created)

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


def _parse_diary(raw: str) -> str:
    return DiaryTask._format_diary(raw, "")


class DynamicInteractionTask(_TaskBase):
    key = "dynamic_interaction"
    title = "动态互动"

    def __init__(
        self,
        config: Config,
        moments: MomentsService,
        llm: Any,
        prompts: PromptLibrary,
        preferences: Any,
    ) -> None:
        super().__init__(config)
        self.moments = moments
        self.llm = llm
        self.prompts = prompts
        self.preferences = preferences

    async def _memory_phase(self) -> dict[str, int]:
        counts = {"written": 0, "failed": 0}
        targets = self.moments.pending_for_memory(
            post_limit=int(self.option("memory_post_limit", 10)),
            comment_limit=int(self.option("memory_comment_limit", 20)),
        )
        for target in targets:
            if target["kind"] == "post":
                result = await self.moments.index_post_memory(target["post_id"])
            else:
                result = await self.moments.index_comment_memory(target["target_id"])
            if result:
                counts["written"] += 1
            else:
                counts["failed"] += 1
        return counts

    async def _generate_reply(self, target: dict[str, Any]) -> tuple[bool, str]:
        thread = self.moments.read_thread(
            target["post_id"], target_kind=target["kind"], target_id=target["target_id"]
        )
        if not thread:
            return False, ""
        target_message = thread[-1]["content"] if thread else ""
        post = self.moments.db.query_one("SELECT author_type FROM dynamic_posts WHERE id=?", (target["post_id"],))
        if post and post["author_type"] == "agent":
            # 角色自己的动态下，只考虑回复角色尚未回应的用户评论
            pass
        user_name = self.preferences.effective().get("address") or "朋友"
        message_list = "\n".join(
            f"{'用户' if m['author_type'] == 'user' else '洛天依'}：{m['content']}" for m in thread
        )
        must_reply = target["kind"] == "post"
        prompt = self.prompts.render(
            "dynamic_reply_prompt",
            character_name=self.prompts.character_name,
            user_name=user_name,
            item_type="dynamic_post" if target["kind"] == "post" else "dynamic_comment",
            message_list=message_list,
            target_message=target_message,
            must_reply="true" if must_reply else "false",
        )
        answer = await self.llm.chat(
            [{"role": "user", "content": prompt}], provider="assist", json_mode=True, temperature=0.7, max_tokens=500
        )
        data = parse_json(answer)
        if not isinstance(data, dict) or not isinstance(data.get("should_reply"), bool) or not isinstance(data.get("reply"), str):
            raise ValueError("动态回复格式不符合约定")
        should_reply = data["should_reply"] or must_reply
        reply = data["reply"].strip()
        if should_reply and not reply:
            raise ValueError("需要回复但正文为空")
        if not should_reply:
            return False, ""
        return True, reply

    async def _reply_phase(self) -> dict[str, int]:
        counts = {"replied": 0, "ignored": 0, "failed": 0}
        targets = self.moments.pending_for_reply(
            post_limit=int(self.option("reply_post_limit", 10)),
            comment_limit=int(self.option("reply_comment_limit", 20)),
        )
        if not targets:
            return counts
        if not self.llm.is_configured("assist", require_key=False):
            for target in targets:
                counts["failed"] += 1
            return counts
        for target in targets:
            kind = target["kind"]
            target_id = target["target_id"]
            try:
                # 已回复过（例如上次写库成功但状态未更新）则直接标记
                if kind == "comment":
                    already = self.moments.db.query_one(
                        "SELECT id FROM dynamic_comments WHERE author_type='agent' AND dynamic_id=? AND parent_comment_id=? AND status='published'",
                        (target["post_id"], target_id),
                    )
                else:
                    already = self.moments.db.query_one(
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
                comment, created = await self.moments.publish_agent_reply(
                    post_id=target["post_id"], parent_comment_id=parent_id, content=reply
                )
                self.moments.mark_reply(kind, target_id, "replied")
                if created:
                    await self.moments.index_comment_memory(comment["id"])
                counts["replied"] += 1
            except Exception as exc:  # noqa: BLE001
                log.warning("动态回复失败 target=%s: %s", target_id, exc)
                self.moments.mark_reply(kind, target_id, "failed", str(exc))
                counts["failed"] += 1
        return counts

    async def run(self) -> Outcome:
        memory_counts = await self._memory_phase()
        reply_counts = await self._reply_phase()
        detail = {"memory": memory_counts, "reply": reply_counts}
        pending_left = self.moments.pending_for_reply(
            post_limit=int(self.option("reply_post_limit", 10)),
            comment_limit=int(self.option("reply_comment_limit", 20)),
        )
        if reply_counts["failed"] > 0:
            if not self.llm.is_configured("assist", require_key=False):
                return Outcome.failed("未配置辅助模型，无法回复动态", **detail)
            return Outcome.failed(f"{reply_counts['failed']} 条动态回复失败", **detail)
        if not self.llm.is_configured("assist", require_key=False) and pending_left:
            return Outcome.failed("未配置辅助模型，无法回复动态", **detail)
        if (
            memory_counts["written"] == 0
            and memory_counts["failed"] == 0
            and reply_counts["replied"] == 0
            and reply_counts["ignored"] == 0
        ):
            return Outcome.skipped("没有待处理的动态或评论", **detail)
        return Outcome.completed(
            f"动态回复 {reply_counts['replied']} 条，忽略 {reply_counts['ignored']} 条，记忆 {memory_counts['written']} 条",
            **detail,
        )
