from __future__ import annotations

import re
from datetime import UTC, date, datetime, time, timedelta
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from sqlalchemy.orm import Session

from app.models.notifications import UserSetting

DEFAULT_TIMEZONE = "Asia/Shanghai"
TIME_PATTERN = re.compile(r"^(?:[01]\d|2[0-3]):[0-5]\d$")


def utc_now() -> datetime:
    """Current time as UTC naive, the storage convention for all datetimes."""
    return datetime.now(UTC).replace(tzinfo=None)


def format_utc(value: datetime | None) -> str | None:
    """Format a stored UTC naive datetime as an ISO string ending in Z."""
    if value is None:
        return None
    if value.tzinfo is None:
        value = value.replace(tzinfo=UTC)
    return (
        value.astimezone(UTC)
        .isoformat(timespec="milliseconds")
        .replace("+00:00", "Z")
    )


def get_zone(name: str) -> ZoneInfo:
    try:
        return ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError):
        raise ValueError(f"无效的 IANA 时区：{name}") from None


def get_user_timezone(db: Session, user_id: str) -> str:
    """Return the user's IANA timezone, defaulting to Asia/Shanghai."""
    setting = db.get(UserSetting, user_id)
    name = setting.timezone if setting is not None and setting.timezone else DEFAULT_TIMEZONE
    try:
        ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError):
        return DEFAULT_TIMEZONE
    return name


def local_date(utc_naive: datetime, tz_name: str) -> date:
    """Convert a stored UTC naive datetime to the user's local calendar date."""
    tz = get_zone(tz_name)
    aware = utc_naive.replace(tzinfo=UTC) if utc_naive.tzinfo is None else utc_naive
    return aware.astimezone(tz).date()


def local_time_str(utc_naive: datetime, tz_name: str) -> str:
    tz = get_zone(tz_name)
    aware = utc_naive.replace(tzinfo=UTC) if utc_naive.tzinfo is None else utc_naive
    return aware.astimezone(tz).strftime("%H:%M")


def local_datetime(utc_naive: datetime, tz_name: str) -> datetime:
    tz = get_zone(tz_name)
    aware = utc_naive.replace(tzinfo=UTC) if utc_naive.tzinfo is None else utc_naive
    return aware.astimezone(tz)


def local_to_utc_naive(local_dt: datetime, tz_name: str) -> datetime:
    """Interpret a local wall-clock datetime in tz and return UTC naive."""
    tz = get_zone(tz_name)
    if local_dt.tzinfo is None:
        local_dt = local_dt.replace(tzinfo=tz)
    return local_dt.astimezone(UTC).replace(tzinfo=None)


def combine_local(day: date, local_time: time, tz_name: str) -> datetime:
    """Return the UTC naive instant for day + local wall-clock time."""
    local_dt = datetime.combine(day, local_time)
    return local_to_utc_naive(local_dt, tz_name)


def parse_local_time(value: str) -> time:
    if not isinstance(value, str) or not TIME_PATTERN.fullmatch(value.strip()):
        raise ValueError("时间必须是 HH:mm 格式")
    hour, minute = value.strip().split(":")
    return time(int(hour), int(minute))


def day_start_utc(day: date, tz_name: str) -> datetime:
    return combine_local(day, time(0, 0), tz_name)


def day_end_exclusive_utc(day: date, tz_name: str) -> datetime:
    return combine_local(day + timedelta(days=1), time(0, 0), tz_name)


def format_local_display(utc_naive: datetime, tz_name: str) -> str:
    return local_datetime(utc_naive, tz_name).strftime("%Y-%m-%d %H:%M")
