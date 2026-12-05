"""Exchange-session arithmetic for section 3.2 / 3.6 (XNYS regular sessions via exchange_calendars).

All instants are timezone-aware; ET = America/New_York, persisted as UTC.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from functools import lru_cache
from zoneinfo import ZoneInfo

import exchange_calendars as xcals
import pandas as pd

ET = ZoneInfo("America/New_York")
UTC = ZoneInfo("UTC")
OPEN_ET = time(9, 30)
CLOSE_ET = time(16, 0)


@lru_cache(maxsize=1)
def xnys():
    return xcals.get_calendar("XNYS", start="2018-01-01", end="2027-12-31")


def _ts(d: date) -> pd.Timestamp:
    return pd.Timestamp(d)


def is_session(d: date) -> bool:
    return bool(xnys().is_session(_ts(d)))


def session_open(d: date) -> datetime:
    return xnys().session_open(_ts(d)).to_pydatetime().astimezone(UTC)


def session_close(d: date) -> datetime:
    return xnys().session_close(_ts(d)).to_pydatetime().astimezone(UTC)


def is_early_close(d: date) -> bool:
    """True if the regular session closes before 16:00 ET (e.g. 13:00 day after Thanksgiving)."""
    return session_close(d).astimezone(ET).time() < CLOSE_ET


def prev_session(d: date, k: int = 1) -> date:
    """k-th regular session strictly before d (d need not be a session)."""
    sessions = xnys().sessions
    idx = sessions.searchsorted(_ts(d), side="left") - k
    if idx < 0:
        raise ValueError(f"calendar exhausted before {d}")
    return sessions[idx].date()


def next_session(d: date, k: int = 1) -> date:
    sessions = xnys().sessions
    idx = sessions.searchsorted(_ts(d), side="right") + k - 1
    return sessions[idx].date()


def et_instant(d: date, t: time) -> datetime:
    """Exchange-local wall time on date d -> UTC instant (DST-aware)."""
    return datetime.combine(d, t, tzinfo=ET).astimezone(UTC)


def classify_release(r: datetime) -> str:
    """Section 3.2 release class of an instant R: AMC, BMO, INTRADAY or OFF_SESSION.

    AMC: at/after the session close (16:00 ET; the actual close on an early-close day) and before the next open.
    BMO: strictly before 09:30 ET on a session date. Exactly 09:30:00 is INTRADAY (3.6).
    """
    if r.tzinfo is None:
        raise ValueError("R must be timezone-aware")
    d = r.astimezone(ET).date()
    if not is_session(d):
        return "OFF_SESSION"
    if r < session_open(d):
        return "BMO"
    if r >= session_close(d):
        return "AMC"
    return "INTRADAY"


def decision_session(r: datetime) -> date:
    """S: the last regular session whose close is at or before R."""
    d = r.astimezone(ET).date()
    if is_session(d) and session_close(d) <= r:
        return d
    s = prev_session(d)
    while session_close(s) > r:  # defensive; prev session always closes before R's date
        s = prev_session(s)
    return s


def reaction_session(r: datetime) -> date:
    """N: the first regular session whose 09:30 open is strictly after R."""
    d = r.astimezone(ET).date()
    if is_session(d) and session_open(d) > r:
        return d
    return next_session(d)


def planned_instant(release_date: date, planned_class: str) -> datetime:
    """Representative R for a planned class when only date + class are known.

    AMC -> 16:00:00 ET on the date (boundary rule: exact 16:00 is AMC); BMO -> 08:00 ET on the date.
    Used only to derive S/N; never stored as a release time.
    """
    if planned_class == "AMC":
        if is_session(release_date) and is_early_close(release_date):
            return session_close(release_date)
        return et_instant(release_date, CLOSE_ET)
    if planned_class == "BMO":
        return et_instant(release_date, time(8, 0))
    raise ValueError(f"unsupported planned class {planned_class}")


@dataclass(frozen=True)
class Window:
    S: date
    N: date
    S_minus_3: date
    early_close_flag: bool        # any session in S-3..N is an early close
    runup_supported: bool         # no early close in S-3..S (SESSION_UNSUPPORTED otherwise)
    through_supported: bool       # S not an early close (N early close allowed)
    unsupported_reasons: str


def window_for_instant(r: datetime) -> Window:
    S = decision_session(r)
    N = reaction_session(r)
    s3 = prev_session(S, 3)
    sessions = xnys().sessions_in_range(_ts(s3), _ts(N))
    ec = [s.date() for s in sessions if is_early_close(s.date())]
    runup_sessions = [s.date() for s in xnys().sessions_in_range(_ts(s3), _ts(S))]
    runup_ok = not any(is_early_close(d) for d in runup_sessions)
    through_ok = not is_early_close(S)
    reasons = []
    if not runup_ok:
        reasons.append("RUNUP:SESSION_UNSUPPORTED")
    if not through_ok:
        reasons.append("THROUGH:SESSION_UNSUPPORTED")
    return Window(S, N, s3, bool(ec), runup_ok, through_ok, ";".join(reasons))


def window_for_planned(release_date: date, planned_class: str) -> Window:
    return window_for_instant(planned_instant(release_date, planned_class))
