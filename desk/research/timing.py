"""T1 release-timing evidence helpers: release class from a release's own timestamp, datelines, call times,
and advance-notice phrase parsing. Pure functions; no I/O.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date, datetime, time

import pandas as pd

ET = "America/New_York"
_MONTHS = "January|February|March|April|May|June|July|August|September|October|November|December"
DATELINE_RE = re.compile(rf"\b({_MONTHS}|Jan|Feb|Mar|Apr|Jun|Jul|Aug|Sept|Sep|Oct|Nov|Dec)\.?\s+(\d{{1,2}}),\s+(\d{{4}})")
TIME_PHRASE_RE = re.compile(
    r"(before (the )?(market|stock market|u\.s\. market)?\s*(opens?|opening)|prior to (the )?market open"
    r"|after (the )?(market|stock market)?\s*(close|closes|closing)|after the close of (normal )?trading"
    r"|following the close of (the )?market)",
    re.I,
)
CALL_TIME_RE = re.compile(
    r"(conference call|webcast|earnings call)[^.]{0,160}?\b(\d{1,2})(?::(\d{2}))?\s*([ap])\.?m\.?\s*"
    r"\(?(ET|EST|EDT|Eastern|CT|CST|CDT|Central|PT|PST|PDT|Pacific)?",
    re.I,
)
_TZ_OFFSET_TO_ET = {"ET": 0, "EST": 0, "EDT": 0, "EASTERN": 0, "CT": 1, "CST": 1, "CDT": 1, "CENTRAL": 1,
                    "PT": 3, "PST": 3, "PDT": 3, "PACIFIC": 3}


def release_class_from_instant(ts_utc: pd.Timestamp) -> str:
    """Spec 3.2: AMC if at/after 16:00 ET, BMO if strictly before 09:30 ET, INTRADAY otherwise."""
    et = pd.Timestamp(ts_utc).tz_convert(ET)
    t = et.time()
    if t >= time(16, 0):
        return "AMC"
    if t < time(9, 30):
        return "BMO"
    return "INTRADAY"


def parse_dateline(text: str, head_chars: int = 1500) -> date | None:
    m = DATELINE_RE.search(text[:head_chars])
    if not m:
        return None
    try:
        return datetime.strptime(f"{m.group(1)[:3]} {m.group(2)} {m.group(3)}", "%b %d %Y").date()
    except ValueError:
        return None


@dataclass(frozen=True)
class ReleaseTiming:
    release_date: date
    release_class: str
    basis: str        # EDGAR_ACCEPTANCE | DATELINE_PRIOR_DAY
    acceptance_utc: pd.Timestamp


def release_timing(acceptance_utc: pd.Timestamp, text: str) -> ReleaseTiming:
    """Class of a historical release from its own evidence.

    If the press-release dateline is earlier than the ET acceptance date (NXPI files the 8-K the next
    morning), the release was disseminated on the dateline date after the close: AMC on that date.
    EDGAR acceptance is then only an upper bound (DATA.md release-timing facts).
    """
    acc_et = pd.Timestamp(acceptance_utc).tz_convert(ET)
    dl = parse_dateline(text)
    if dl is not None and dl < acc_et.date() and (acc_et.date() - dl).days <= 4 and acc_et.time() < time(9, 30):
        return ReleaseTiming(dl, "AMC", "DATELINE_PRIOR_DAY", acceptance_utc)
    return ReleaseTiming(acc_et.date(), release_class_from_instant(acceptance_utc), "EDGAR_ACCEPTANCE", acceptance_utc)


def classify_time_phrase(phrase: str) -> str | None:
    p = phrase.lower()
    if "before" in p or "prior to" in p:
        return "BMO"
    if "after" in p or "following" in p:
        return "AMC"
    return None


def call_time_et(m: re.Match) -> time | None:
    h = int(m.group(2))
    mi = int(m.group(3) or 0)
    ap = m.group(4).lower()
    if h > 12 or mi > 59:
        return None
    if ap == "p" and h != 12:
        h += 12
    if ap == "a" and h == 12:
        h = 0
    tz = (m.group(5) or "ET").upper()
    h += _TZ_OFFSET_TO_ET.get(tz, 0)
    if h > 23:
        return None
    return time(h, mi)


def call_class(t: time) -> str | None:
    """INFERRED-rule call-time class (16.1 inferred_timing): >= 16:30 ET -> AMC, <= 10:00 ET -> BMO."""
    if t >= time(16, 30):
        return "AMC"
    if t <= time(10, 0):
        return "BMO"
    return None
