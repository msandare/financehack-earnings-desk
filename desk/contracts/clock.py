"""Exchange-local time helpers shared by all tickets. All persisted instants are UTC."""
from __future__ import annotations

from datetime import date, datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo

ET = ZoneInfo("America/New_York")
UTC = timezone.utc


def et(session: date, hhmm: str) -> datetime:
    """UTC instant for an ET wall-clock time on a session date, e.g. et(date(2025,10,27), "15:45")."""
    hh, mm = hhmm.split(":")[:2]
    ss = hhmm.split(":")[2] if hhmm.count(":") == 2 else "0"
    local = datetime.combine(session, time(int(hh), int(mm), int(ss)), tzinfo=ET)
    return local.astimezone(UTC)


def to_et(dt: datetime) -> datetime:
    return dt.astimezone(ET)


def utc(y: int, mo: int, d: int, h: int = 0, mi: int = 0, s: int = 0) -> datetime:
    return datetime(y, mo, d, h, mi, s, tzinfo=UTC)


def next_minute_boundary_after(t: datetime) -> datetime:
    """First minute boundary strictly after t (frames are keyed by their interval end)."""
    base = t.astimezone(UTC).replace(second=0, microsecond=0)
    return base + timedelta(minutes=1)


def minute_boundaries(start_exclusive: datetime, end_inclusive: datetime) -> list[datetime]:
    """Minute boundaries k with start < k <= end."""
    out = []
    k = next_minute_boundary_after(start_exclusive)
    while k <= end_inclusive:
        out.append(k)
        k += timedelta(minutes=1)
    return out
