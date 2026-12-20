from __future__ import annotations

import json
import logging
import random
from pathlib import Path
from typing import Any

from .config import Config
from .core.activity import EventStore
from .core.db import Database
from .core.events import EventBus
from .core.timeutil import local_date_str, local_now, now_iso, parse_iso

log = logging.getLogger(__name__)


class ProactiveService:
    """主动发言与到期事件提醒；由引擎轻量循环触发（非世界任务）。"""

    def __init__(
        self,
        db: Database,
        config: Config,
        chat: Any,
        events: EventBus,
        event_store: EventStore,
        *,
        rng: random.Random | None = None,
        clock_utc=None,
    ) -> None:
        self.db = db
        self.config = config
        self.chat = chat
        self.events = events
        self.event_store = event_store
        self.rng = rng or random.Random()
        self._clock = clock_utc or (lambda: local_now(self.config.get("world.timezone")))
        self._busy = False

    def _state(self) -> dict[str, Any]:
        return self.db.query_one("SELECT * FROM proactive_state WHERE id=1") or {
            "welcomed": 0,
            "proactive_count": 0,
            "proactive_count_date": "",
        }

    async def maybe_trigger(self) -> str | None:
        """检查一次是否可以主动发言；返回触发的类型（idle/event）或 None。"""
        if self._busy or getattr(self.chat, "state", "idle") != "idle":
            return None
        now = self._clock()
        today = local_date_str(self.config.get("world.timezone"), moment=now)
        state = self._state()
        # 事件提醒（每天每个事件一次）
        if bool(self.config.get("proactive.events_enabled", True)) and bool(self.config.get("conversation.proactive.enabled", True)):
            events_cfg = self.config.get("proactive", {})
            if (events_cfg.get("events_enabled", True)):
                try:
                    due = self.event_store.due_events(tz_name=self.config.get("world.timezone"), limit=1)
                except Exception:  # noqa: BLE001
                    due = []
                if due:
                    event = due[0]
                    topic = f"提醒用户：{self.event_store.describe_due(event)}。自然地提一句就好，不要生硬播报。"
                    self._busy = True
                    try:
                        self.event_store.mark_notified(event["id"], event["_trigger_key"])
                        await self.chat.proactive_speak(topic, kind="event")
                        await self._bump_count(today)
                        return "event"
                    finally:
                        self._busy = False
        if not bool(self.config.get("conversation.proactive.enabled", True)):
            return None
        max_per_day = int(self.config.get("conversation.proactive.max_per_day", 3) or 3)
        count = int(state.get("proactive_count") or 0) if state.get("proactive_count_date") == today else 0
        if count >= max_per_day:
            return None
        idle_seconds = float(self.config.get("conversation.proactive.idle_seconds", 60) or 60)
        half_life = float(self.config.get("conversation.proactive.half_life_seconds", 600) or 600)
        threshold = float(self.config.get("conversation.proactive.threshold", 0.5) or 0.5)
        last_activity = state.get("last_user_activity_at") or state.get("last_proactive_at")
        if not last_activity:
            row = self.db.query_one("SELECT created_at FROM messages WHERE role='user' ORDER BY seq DESC LIMIT 1")
            last_activity = (row or {}).get("created_at")
        if not last_activity:
            return None
        activity_dt = parse_iso(last_activity)
        if activity_dt is None:
            return None
        elapsed = (now - activity_dt).total_seconds() - idle_seconds
        if elapsed <= 0:
            return None
        heat = 0.5 ** (elapsed / max(1.0, half_life))
        if heat < threshold:
            return None
        if self.rng.random() > 0.3:
            return None
        topic = "安静了一小会儿，主动找用户聊一句轻松的话题，或者分享你自己的一个小念头。"
        self._busy = True
        try:
            await self.chat.proactive_speak(topic, kind="idle")
            await self._bump_count(today)
            return "idle"
        finally:
            self._busy = False

    async def _bump_count(self, today: str) -> None:
        state = self._state()
        count = int(state.get("proactive_count") or 0) if state.get("proactive_count_date") == today else 0
        ts = now_iso()
        self.db.execute(
            "UPDATE proactive_state SET last_proactive_at=?, proactive_count_date=?, proactive_count=?, updated_at=? WHERE id=1",
            (ts, today, count + 1, ts),
        )


class TouchService:
    """Live2D 触摸互动：返回表情与前台词；有预制语音时附带音频路径。"""

    AREA_EXPRESSIONS = {"头": "卖萌", "身体": "温柔脸", "手": "喜欢脸", "腿": "害羞", "default": "微笑脸"}
    AREA_TEXTS = {
        "头": "唔…被摸头了呢，好开心呀～",
        "身体": "诶嘿嘿，有点痒痒的啦～",
        "手": "牵、牵手吗？好呀～",
        "腿": "呀！突然碰那里会吓一跳啦！",
        "default": "嗯？怎么啦～",
    }

    def __init__(self, config: Config, prompts: Any, assets_dir: Path) -> None:
        self.config = config
        self.assets_dir = Path(assets_dir)
        self.probability = float(config.get("ui.touch_probability", 1.0) or 1.0)
        self.manifest = self._load_manifest()

    def _load_manifest(self) -> list[dict[str, Any]]:
        path = self.assets_dir / "prepared_speech" / "manifest.json"
        if not path.is_file():
            return []
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            return data if isinstance(data, list) else []
        except (OSError, ValueError):
            return []

    def react(self, area: str) -> dict[str, Any]:
        area = (area or "default").strip()
        expression = self.AREA_EXPRESSIONS.get(area, self.AREA_EXPRESSIONS["default"])
        text = self.AREA_TEXTS.get(area, self.AREA_TEXTS["default"])
        audio_path = ""
        candidates = [item for item in self.manifest if isinstance(item, dict)]
        index_base = {"头": 0, "身体": 3, "手": 5, "腿": 6}.get(area, 0)
        if candidates:
            item = candidates[index_base % len(candidates)]
            if item.get("expression"):
                expression = str(item["expression"])
            if item.get("text"):
                text = str(item["text"])
            audio = self.assets_dir / "prepared_speech" / str(item.get("audio_path") or "")
            if audio.is_file():
                audio_path = str(audio)
        return {"area": area, "expression": expression, "text": text, "audio_path": audio_path}

