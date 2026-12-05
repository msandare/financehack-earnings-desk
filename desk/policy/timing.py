"""Timing policies (3.3), eligibility on timing/session (3.2, 3.4, 3.6) and decision-side instants (4.2).

RUNUP:   t0 = 15:45 ET on S-3, exit u = 15:45 ET on S. Holds no release.
THROUGH: t0 = 15:45 ET on S,   exit u = 10:00 ET on N. Holds through release.
Any early-close session inside a policy's window -> SESSION_UNSUPPORTED, except N (the 10:00 exit exists).
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, timezone
from functools import lru_cache
from zoneinfo import ZoneInfo

from desk.policy import reasons as R
from desk.policy.config import DeskConfig

ET = ZoneInfo("America/New_York")

# Fallback if exchange_calendars is missing (NYSE early closes 2024-2027, verified against XNYS).
_EARLY_CLOSES_FALLBACK = {
    date(2024, 7, 3), date(2024, 11, 29), date(2024, 12, 24), date(2025, 7, 3), date(2025, 11, 28),
    date(2025, 12, 24), date(2026, 11, 27), date(2026, 12, 24), date(2027, 11, 26),
}


@lru_cache(maxsize=1)
def _calendar():
    try:
        import exchange_calendars as xc
        return xc.get_calendar("XNYS")
    except Exception:  # pragma: no cover
        return None


@lru_cache(maxsize=1)
def early_closes() -> frozenset[date]:
    cal = _calendar()
    if cal is None:  # pragma: no cover
        return frozenset(_EARLY_CLOSES_FALLBACK)
    return frozenset(d.date() for d in cal.early_closes) | frozenset(_EARLY_CLOSES_FALLBACK)


def sessions_between(a: date, b: date) -> list[date]:
    """Regular sessions in [a, b] inclusive."""
    cal = _calendar()
    if cal is None:  # pragma: no cover
        out, d = [], a
        while d <= b:
            if d.weekday() < 5:
                out.append(d)
            d += timedelta(days=1)
        return out
    import pandas as pd
    return [s.date() for s in cal.sessions_in_range(pd.Timestamp(a), pd.Timestamp(b))]


def et_instant(d: date, hhmm: str) -> datetime:
    h, m = (int(x) for x in hhmm.split(":"))
    return datetime.combine(d, time(h, m), tzinfo=ET).astimezone(timezone.utc)


@dataclass(frozen=True)
class PolicyWindow:
    policy: str
    decision_session: date      # S-3 for RUNUP, S for THROUGH
    exit_session: date          # S for RUNUP, N for THROUGH
    t0: datetime                # UTC
    u: datetime                 # UTC
    entry_deadline: datetime    # min(t0 + order_validity_s, last_entry) UTC, inclusive
    reason: str | None          # SESSION_UNSUPPORTED etc., None if the window is usable
    flags: tuple[str, ...] = ()


def policy_window(policy, S: date, N: date, S_minus_3: date | None, cfg: DeskConfig = DeskConfig()) -> PolicyWindow:
    policy = str(policy)
    if policy == "RUNUP":
        if S_minus_3 is None:
            raise ValueError("RUNUP needs S_minus_3")
        dsess, xsess = S_minus_3, S
        t0 = et_instant(dsess, cfg.runup_entry_time)
        u = et_instant(xsess, cfg.runup_exit_time)
        window_sessions = sessions_between(S_minus_3, S)
    elif policy == "THROUGH":
        dsess, xsess = S, N
        t0 = et_instant(dsess, cfg.entry_time)
        u = et_instant(xsess, cfg.through_exit_time)
        window_sessions = [S]  # N early close is allowed (3.6)
    else:
        raise ValueError(f"unknown policy {policy}")
    reason = None
    if any(s in early_closes() for s in window_sessions):
        reason = R.SESSION_UNSUPPORTED
    deadline = min(t0 + timedelta(seconds=cfg.order_validity_s), et_instant(dsess, cfg.last_entry_time))
    return PolicyWindow(policy, dsess, xsess, t0, u, deadline, reason)


def timing_eligibility(planned_class: str | None, timing_class: str | None) -> tuple[str | None, tuple[str, ...]]:
    """Return (terminal reason or None, diagnostic flags) from release class and evidence class (3.2, 3.4)."""
    flags: list[str] = []
    pc = (planned_class or "").upper()
    tc = (timing_class or "").upper()
    if pc == "INTRADAY":
        return R.SESSION_UNSUPPORTED, ()
    if pc == "OFF_SESSION":
        flags.append(R.OFF_SESSION)
    if tc == "CONFIRMED":
        return None, tuple(flags)
    if tc == "INFERRED":
        flags.append(R.INFERRED_TIMING)  # sensitivity run only; primary analysis excludes it
        return None, tuple(flags)
    return R.NO_ADVANCE_SCHEDULE, tuple(flags)
