from __future__ import annotations

import logging
from datetime import date, datetime, timedelta, timezone
from typing import Any
from zoneinfo import ZoneInfo

from .db import Database
from .timeutil import get_zone, local_now, now_iso, parse_iso

log = logging.getLogger(__name__)

SOLAR_HOLIDAYS = {
    "01-01": "元旦",
    "02-14": "情人节",
    "03-08": "妇女节",
    "03-12": "植树节",
    "05-01": "劳动节",
    "06-01": "儿童节",
    "10-01": "国庆节",
    "12-25": "圣诞节",
}


class EventStore:
    """轻量事件库：官方动态/城市漫步/节日事件，重复入库更新而非新增。"""

    def __init__(self, db: Database) -> None:
        self.db = db

    @staticmethod
    def _to_local_naive(value: str | datetime | None, tz_name: str | None) -> datetime | None:
        if value is None:
            return None
        parsed = parse_iso(value) if isinstance(value, str) else value
        if parsed is None:
            return None
        if parsed.tzinfo is None:
            # 无时区时间按配置本地时间理解（上游同为 naive 本地时间口径）
            return parsed
        return parsed.astimezone(get_zone(tz_name)).replace(tzinfo=None)

    def add_event(
        self,
        *,
        title: str,
        description: str = "",
        event_type: str = "general",
        start_datetime: str | datetime | None = None,
        end_datetime: str | datetime | None = None,
        date_mmdd: str | None = None,
        is_recurring: bool = False,
        is_personal: bool = False,
        source: str = "system",
        source_url: str | None = None,
        tz_name: str | None = None,
    ) -> tuple[int, bool]:
        """返回 (event_id, created)。同标题且日期相差 ≤2 天（或同 date_mmdd）视为同一事件更新。"""
        title_clean = (title or "").strip()[:200]
        if not title_clean:
            raise ValueError("事件标题不能为空")
        start = self._to_local_naive(start_datetime, tz_name)
        end = self._to_local_naive(end_datetime, tz_name)
        if start and not end:
            if event_type == "general":
                end = start + timedelta(days=1) - timedelta(minutes=1)
            else:
                end = start + timedelta(hours=2)
        existing = self.db.query(
            "SELECT * FROM events WHERE is_active=1 AND title=? AND source=? ORDER BY id",
            (title_clean, source),
        )
        for row in existing:
            same_md = (
                date_mmdd
                and row.get("date_mmdd") == date_mmdd
                and (start is None or row.get("start_datetime") is None or str(row["start_datetime"])[:10] == start.strftime("%Y-%m-%d"))
            )
            near = False
            if start is not None and row.get("start_datetime"):
                try:
                    old_start = datetime.fromisoformat(str(row["start_datetime"]))
                    near = abs((old_start.date() - start.date()).days) <= 2
                except ValueError:
                    near = False
            if same_md or near:
                ts = now_iso()
                self.db.execute(
                    "UPDATE events SET description=?, event_type=?, start_datetime=?, end_datetime=?, date_mmdd=?, "
                    "is_recurring=?, is_personal=?, source_url=?, updated_at=? WHERE id=?",
                    (
                        (description or row.get("description") or "")[:2000],
                        event_type or row.get("event_type") or "general",
                        start.isoformat() if start else row.get("start_datetime"),
                        end.isoformat() if end else row.get("end_datetime"),
                        date_mmdd if date_mmdd is not None else row.get("date_mmdd"),
                        1 if is_recurring else int(row.get("is_recurring") or 0),
                        1 if is_personal else int(row.get("is_personal") or 0),
                        source_url or row.get("source_url"),
                        ts,
                        row["id"],
                    ),
                )
                return int(row["id"]), False
        ts = now_iso()
        cursor = self.db.execute(
            "INSERT INTO events(title, description, event_type, start_datetime, end_datetime, date_mmdd, is_recurring, "
            "is_personal, source, source_url, is_active, created_at, updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,1,?,?)",
            (
                title_clean,
                (description or "")[:2000],
                event_type or "general",
                start.isoformat() if start else None,
                end.isoformat() if end else None,
                date_mmdd,
                1 if is_recurring else 0,
                1 if is_personal else 0,
                source,
                source_url,
                ts,
                ts,
            ),
        )
        return int(cursor.lastrowid), True

    def list_active(self, *, limit: int = 100) -> list[dict[str, Any]]:
        return self.db.query(
            "SELECT * FROM events WHERE is_active=1 ORDER BY COALESCE(start_datetime, date_mmdd) DESC LIMIT ?",
            (max(1, int(limit)),),
        )

    def purge_expired(self, *, today: date | None = None, tz_name: str | None = None) -> int:
        """软删除过期事件：非周期、非 user 来源、活跃；end<today 或（仅 start 时 start+1 天<today）。"""
        day = today or local_now(tz_name).date()
        rows = self.db.query(
            "SELECT * FROM events WHERE is_active=1 AND is_recurring=0 AND source != 'user'"
        )
        to_purge: list[int] = []
        for row in rows:
            end = parse_iso(row.get("end_datetime"))
            start = parse_iso(row.get("start_datetime"))
            end_date = self._to_local_naive(end, tz_name).date() if end else None
            start_date = self._to_local_naive(start, tz_name).date() if start else None
            if end_date is not None and end_date < day:
                to_purge.append(int(row["id"]))
            elif end_date is None and start_date is not None and start_date + timedelta(days=1) < day:
                to_purge.append(int(row["id"]))
        if not to_purge:
            return 0
        ts = now_iso()
        with self.db.transaction():
            for event_id in to_purge:
                self.db.execute("UPDATE events SET is_active=0, updated_at=? WHERE id=?", (ts, event_id))
        return len(to_purge)

    def ensure_holidays(self, year: int, *, tz_name: str | None = None) -> int:
        """种入当年公历节日；农历节日用 lunardate（若可用）计算并作为一次性事件写入。"""
        inserted = 0
        for mmdd, name in SOLAR_HOLIDAYS.items():
            month, day = int(mmdd[:2]), int(mmdd[3:])
            try:
                anchor = date(year, month, day)
            except ValueError:
                continue
            _, created = self.add_event(
                title=name,
                description=f"{name}到了，记得给重要的人送上祝福。",
                event_type="holiday",
                start_datetime=datetime.combine(anchor, datetime.min.time()),
                date_mmdd=mmdd,
                is_recurring=True,
                source="system",
                tz_name=tz_name,
            )
            inserted += int(created)
        try:
            from lunardate import LunarDate

            for lunar_month, lunar_day, name in ((1, 1, "春节"), (1, 15, "元宵节"), (5, 5, "端午节"), (8, 15, "中秋节")):
                try:
                    lunar = LunarDate(year, lunar_month, lunar_day)
                    solar = lunar.to_solar_date() if hasattr(lunar, "to_solar_date") else lunar.toSolarDate()
                except Exception:  # noqa: BLE001
                    continue
                _, created = self.add_event(
                    title=name,
                    description=f"今天是{name}，祝你和在意的人平安顺遂。",
                    event_type="holiday",
                    start_datetime=datetime.combine(solar, datetime.min.time()),
                    source="system",
                    tz_name=tz_name,
                )
                inserted += int(created)
        except ImportError:
            pass
        return inserted

    def due_events(self, *, tz_name: str | None = None, limit: int = 2) -> list[dict[str, Any]]:
        """返回今天/未来 7 天内到期且尚未通知的事件（每个事件每个触发日只通知一次）。"""
        now = local_now(tz_name)
        today = now.date()
        rows = self.db.query("SELECT * FROM events WHERE is_active=1")
        due: list[dict[str, Any]] = []
        for row in sorted(rows, key=lambda r: (r.get("start_datetime") or "", r["id"])):
            trigger_key = f"day:{today.isoformat()}"
            notified = self.db.query_one(
                "SELECT 1 AS x FROM event_notifications WHERE event_id=? AND trigger_key=?",
                (row["id"], trigger_key),
            )
            if notified:
                continue
            if row.get("date_mmdd") and row["date_mmdd"] == today.strftime("%m-%d"):
                due.append({**row, "_trigger_key": trigger_key, "_days_until": 0})
                continue
            start = parse_iso(row.get("start_datetime"))
            if not start:
                continue
            local_start = start.astimezone(get_zone(tz_name))
            delta = (local_start.date() - today).days
            if 0 <= delta <= 7:
                due.append({**row, "_trigger_key": trigger_key, "_days_until": delta})
            if len(due) >= limit:
                break
        return due

    def mark_notified(self, event_id: int, trigger_key: str) -> None:
        self.db.execute(
            "INSERT OR IGNORE INTO event_notifications(event_id, trigger_key, notified_at) VALUES(?,?,?)",
            (event_id, trigger_key, now_iso()),
        )

    def describe_due(self, event: dict[str, Any]) -> str:
        days = int(event.get("_days_until") or 0)
        when = "今天" if days == 0 else f"{days}天后的{event.get('start_datetime', '')[:10]}"
        return f"{when}是「{event['title']}」：{event.get('description') or ''}".strip()
