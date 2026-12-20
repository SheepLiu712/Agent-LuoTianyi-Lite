from __future__ import annotations

from datetime import date, datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

BEIJING = "Asia/Shanghai"


def now_utc() -> datetime:
    return datetime.now(timezone.utc)


def now_iso() -> str:
    return now_utc().isoformat(timespec="seconds")


def parse_iso(value: str | None) -> datetime | None:
    if not value:
        return None
    text = str(value).strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed


def get_zone(name: str | None = None) -> ZoneInfo | timezone:
    if not name or name.lower() in {"local", "system"}:
        return datetime.now().astimezone().tzinfo or timezone.utc
    try:
        return ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError):
        return datetime.now().astimezone().tzinfo or timezone.utc


def beijing_now() -> datetime:
    return datetime.now(get_zone(BEIJING))


def beijing_date_str(moment: datetime | None = None) -> str:
    moment = moment or beijing_now()
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=get_zone(BEIJING))
    return moment.astimezone(get_zone(BEIJING)).date().isoformat()


def local_iso(value: str | datetime | None, tz: str | None = BEIJING) -> str:
    if value is None:
        return ""
    parsed = parse_iso(value) if isinstance(value, str) else value
    if parsed is None:
        return str(value)
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=get_zone(tz))
    return parsed.astimezone(get_zone(tz)).isoformat(timespec="seconds")


def local_date_of(value: str | datetime | None, tz: str | None = BEIJING) -> str:
    if value is None:
        return ""
    parsed = parse_iso(value) if isinstance(value, str) else value
    if parsed is None:
        return ""
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=get_zone(tz))
    return parsed.astimezone(get_zone(tz)).date().isoformat()


def day_bounds_utc(day: date, tz: str = BEIJING) -> tuple[datetime, datetime]:
    zone = get_zone(tz)
    start = datetime.combine(day, time.min, tzinfo=zone)
    end = start + timedelta(days=1)
    return start.astimezone(timezone.utc), end.astimezone(timezone.utc)

