from __future__ import annotations

from datetime import date, datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError


def now_utc() -> datetime:
    return datetime.now(timezone.utc)


def now_iso() -> str:
    """UTC ISO 时间戳，秒级精度；全库统一使用。"""
    return now_utc().isoformat(timespec="seconds")


def parse_iso(value: str | None) -> datetime | None:
    if not value:
        return None
    text = value.strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed


def get_zone(name: str | None) -> ZoneInfo | timezone:
    if not name or name.lower() in {"local", "system"}:
        return datetime.now().astimezone().tzinfo or timezone.utc
    try:
        return ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError):
        return datetime.now().astimezone().tzinfo or timezone.utc


def local_now(tz_name: str | None = None) -> datetime:
    return datetime.now(get_zone(tz_name))


def local_date_str(tz_name: str | None = None, *, moment: datetime | None = None) -> str:
    moment = moment or local_now(tz_name)
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=get_zone(tz_name))
    return moment.astimezone(get_zone(tz_name)).date().isoformat()


def local_day_bounds_utc(day: date, tz_name: str | None = None) -> tuple[datetime, datetime]:
    zone = get_zone(tz_name)
    start = datetime.combine(day, time.min, tzinfo=zone)
    end = start + timedelta(days=1)
    return start.astimezone(timezone.utc), end.astimezone(timezone.utc)


def to_local_iso(value: str | None, tz_name: str | None = None) -> str:
    parsed = parse_iso(value)
    if parsed is None:
        return value or ""
    return parsed.astimezone(get_zone(tz_name)).isoformat(timespec="seconds")


def human_time(value: str | None, tz_name: str | None = None) -> str:
    parsed = parse_iso(value)
    if parsed is None:
        return value or ""
    local = parsed.astimezone(get_zone(tz_name))
    if local.date() == local_now(tz_name).date():
        return local.strftime("%H:%M")
    return local.strftime("%m-%d %H:%M")


def ms_between(start_iso: str | None, end_iso: str | None) -> int:
    start, end = parse_iso(start_iso), parse_iso(end_iso)
    if not start or not end:
        return 0
    return max(0, int((end - start).total_seconds() * 1000))

