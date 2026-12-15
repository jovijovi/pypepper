"""Time and timezone formatting helpers backed by Python standard library."""

from __future__ import annotations

import re
import time
from datetime import UTC, datetime, timedelta, timezone, tzinfo
from zoneinfo import ZoneInfo

# ISO 8601 is an international standard covering the worldwide exchange and communication of date and time-related data.
# ref: https://en.wikipedia.org/wiki/ISO_8601
ISO8601_WITH_TZ_OFFSET = "YYYY-MM-DDTHH:mm:ss.SSSZZ"

_FIXED_OFFSET_RE = re.compile(r"^([+-])(\d{2}):?(\d{2})$")

# Time units
TIME_MS = 0.001
TIME_SECOND = TIME_MS * 1000
TIME_MINUTE = TIME_SECOND * 60
TIME_HOUR = TIME_MINUTE * 60
TIME_DAY = TIME_HOUR * 24


def _resolve_tz(tz: str | tzinfo | None) -> tzinfo | None:
    """Resolve a timezone specifier; returns ``None`` to signal system local timezone."""
    if tz is None:
        return None
    if isinstance(tz, tzinfo):
        return tz
    normalized = tz.strip()
    if not normalized or normalized.lower() == "local":
        return None
    if normalized.upper() in ("UTC", "Z"):
        return UTC
    match = _FIXED_OFFSET_RE.match(normalized)
    if match:
        sign = 1 if match.group(1) == "+" else -1
        hours = int(match.group(2))
        minutes = int(match.group(3))
        if hours > 23 or minutes >= 60:
            raise ValueError(f"invalid timezone offset: {tz!r}")
        return timezone(timedelta(hours=sign * hours, minutes=sign * minutes))
    return ZoneInfo(normalized)


def _now_in_tz(tz: str | tzinfo | None) -> datetime:
    resolved = _resolve_tz(tz)
    if resolved is None:
        return datetime.now().astimezone()
    return datetime.now(resolved)


def _format_iso8601(dt: datetime) -> str:
    return dt.isoformat(timespec="milliseconds")


def get_datetime(tz: str | tzinfo | None = None) -> str:
    """
    Return datetime by timezone
    :param tz: timezone (optional)
    :return: datetime
    """
    return _format_iso8601(_now_in_tz(tz))


def get_local_datetime() -> str:
    """
    Return local datetime.
    :return: local datetime.
    """
    return get_datetime()


def get_utc_datetime() -> str:
    """
    Return UTC datetime
    :return: UTC datetime
    """
    return _format_iso8601(datetime.now(UTC))


def get_date(tz: str | tzinfo | None = None) -> str:
    """
    Return date by timezone.
    :param tz: timezone (optional)
    :return: date
    """
    return _now_in_tz(tz).date().isoformat()


def get_timezone() -> str:
    """
    Return local timezone name
    :return: local timezone name
    """
    return datetime.now().astimezone().tzname() or ""


def get_unix_timestamp() -> int:
    """
    Return UNIX timestamp
    :return: UNIX timestamp
    """
    return int(time.time())


def parse_unix_timestamp(
    timestamp: int | float | str,
    tz: str | tzinfo | None = None,
) -> str:
    """
    Parse unix timestamp to datetime
    :param timestamp: UNIX timestamp
    :param tz: timezone (optional)
    :return: datetime
    """
    ts = float(timestamp)
    resolved = _resolve_tz(tz)
    dt = datetime.fromtimestamp(ts).astimezone() if resolved is None else datetime.fromtimestamp(ts, tz=resolved)
    return _format_iso8601(dt)


def sleep(ms: float = 0, second: float = 0, minute: float = 0, hour: float = 0, day: float = 0) -> None:
    """
    Delay execution for a given number of ms/seconds/minutes/hours/days
    :param ms: Millisecond
    :param second: Second
    :param minute: Minute
    :param hour: Hour
    :param day: Day
    """
    time.sleep(TIME_MS * ms + TIME_SECOND * second + TIME_MINUTE * minute + TIME_HOUR * hour + TIME_DAY * day)
