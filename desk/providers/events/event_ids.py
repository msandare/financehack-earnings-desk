"""A1 event ids (single source of truth; every other ticket treats event_id as opaque).

event_id      = f"{ISSUER}-{FY}Q{q}"      e.g. "NXPI-2025Q3"   (WF-0 style "WFZ-2025Q3")
fiscal_period = f"Q{q} {FY}"             e.g. "Q3 2025"
FY is the fiscal year as the issuer names it. Rules by release month (m) and calendar year (y):

  TXN, NXPI (calendar FY)          m 1-3 -> Q4 y-1 | 4-6 -> Q1 y | 7-9 -> Q2 y | 10-12 -> Q3 y
  ADI, AVGO (FY ends ~Nov 1)       m 1 -> Q4 y-1 | 2-4 -> Q1 y | 5-7 -> Q2 y | 8-10 -> Q3 y | 11-12 -> Q4 y
  WMT (FY named by ending year)    m 1-3 -> Q4 y | 4-6 -> Q1 y+1 | 7-9 -> Q2 y+1 | 10-12 -> Q3 y+1
  TGT (FY named by starting year)  m 1-4 -> Q4 y-1 | 5-7 -> Q1 y | 8-10 -> Q2 y | 11-12 -> Q3 y
  COST (FY ends ~Sep 1, ending yr) m 1 -> Q1 y | 2-4 -> Q2 y | 5-7 -> Q3 y | 8-10 -> Q4 y | 11-12 -> Q1 y+1

Any other issuer (broader cohort, fiscal calendar unknown): calendar quarter of (release_date - 25 days),
FY = that date's year, flagged FISCAL_PERIOD_APPROX. When two releases of one approximate issuer land on the
same quarter, the later one is bumped to the quarter after its predecessor (ids must be unique per issuer).

legacy_event_id = f"{ISSUER}-{YYYY-MM-DD}" (the pre-integration date-based id), kept for joins with old files.
"""
from __future__ import annotations

from datetime import date, timedelta
from typing import Iterable

FISCAL_PERIOD_APPROX = "FISCAL_PERIOD_APPROX"
KNOWN_FISCAL = ("TXN", "NXPI", "ADI", "AVGO", "WMT", "TGT", "COST")


def legacy_event_id(issuer: str, release_date: date) -> str:
    return f"{issuer}-{release_date:%Y-%m-%d}"


def _bucket(m: int, edges: list[tuple[range, int, int]]) -> tuple[int, int]:
    for months, q, dy in edges:
        if m in months:
            return q, dy
    raise ValueError(m)


_RULES: dict[str, list[tuple[range, int, int]]] = {
    "CAL": [(range(1, 4), 4, -1), (range(4, 7), 1, 0), (range(7, 10), 2, 0), (range(10, 13), 3, 0)],
    "NOV": [(range(1, 2), 4, -1), (range(2, 5), 1, 0), (range(5, 8), 2, 0), (range(8, 11), 3, 0), (range(11, 13), 4, 0)],
    "WMT": [(range(1, 4), 4, 0), (range(4, 7), 1, 1), (range(7, 10), 2, 1), (range(10, 13), 3, 1)],
    "TGT": [(range(1, 5), 4, -1), (range(5, 8), 1, 0), (range(8, 11), 2, 0), (range(11, 13), 3, 0)],
    "COST": [(range(1, 2), 1, 0), (range(2, 5), 2, 0), (range(5, 8), 3, 0), (range(8, 11), 4, 0), (range(11, 13), 1, 1)],
}
_ISSUER_RULE = {"TXN": "CAL", "NXPI": "CAL", "ADI": "NOV", "AVGO": "NOV", "WMT": "WMT", "TGT": "TGT", "COST": "COST"}


def fiscal_quarter(issuer: str, release_date: date) -> tuple[int, int, bool]:
    """(FY, q, approx) for one release, without the cohort collision bump."""
    rule = _ISSUER_RULE.get(issuer)
    if rule is not None:
        q, dy = _bucket(release_date.month, _RULES[rule])
        return release_date.year + dy, q, False
    d = release_date - timedelta(days=25)
    return d.year, (d.month - 1) // 3 + 1, True


def format_ids(issuer: str, fy: int, q: int) -> tuple[str, str]:
    return f"{issuer}-{fy}Q{q}", f"Q{q} {fy}"


def assign_event_ids(rows: Iterable[tuple[str, date]]) -> dict[tuple[str, date], dict]:
    """Map every (issuer, release_date) to {event_id, fiscal_period, legacy_event_id, approx}.

    Pass ALL releases of an issuer (history included) so the cohort collision bump is deterministic.
    Raises ValueError on a collision for an issuer with a known fiscal calendar.
    """
    by_issuer: dict[str, list[date]] = {}
    for tk, rd in set(rows):
        by_issuer.setdefault(tk, []).append(rd)
    out: dict[tuple[str, date], dict] = {}
    for tk, dates in by_issuer.items():
        prev: tuple[int, int] | None = None
        for rd in sorted(dates):
            fy, q, approx = fiscal_quarter(tk, rd)
            if prev is not None and (fy, q) <= prev:
                if not approx:
                    raise ValueError(f"fiscal-period collision for {tk} {rd}: {fy}Q{q} <= {prev}")
                fy, q = (prev[0] + 1, 1) if prev[1] == 4 else (prev[0], prev[1] + 1)
            prev = (fy, q)
            eid, fp = format_ids(tk, fy, q)
            out[(tk, rd)] = dict(event_id=eid, fiscal_period=fp, legacy_event_id=legacy_event_id(tk, rd), approx=approx)
    return out
