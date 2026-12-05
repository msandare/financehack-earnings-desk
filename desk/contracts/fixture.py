"""Loader for WF-0 / GF fixtures and simple in-memory sources used by every consumer's tests (A0).

FixtureQuoteSource carry-forward (a subset of section 6.4, enough for fixtures): a leg's quote at boundary k is
the latest record with record_ts <= k in the same ET session date; a record that is not OK keeps its status
(ZERO_BID / INADMISSIBLE). Provider gaps and definition intervals are A2's responsibility in the real lake.
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field, replace
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

from desk.contracts.clock import to_et
from desk.contracts.codec import from_dict
from desk.contracts.config import REPO_ROOT, Config, load_config
from desk.contracts.types import ActualRelease, Leg, LegQuote, MoveForecast, OpportunityPlan, PlannedEvent

FIXTURE_DIR = REPO_ROOT / "fixtures"
WF0_PATH = FIXTURE_DIR / "wf0" / "wf0.json"
GOLDEN_PATHS = {
    "GF-1": FIXTURE_DIR / "golden" / "gf1.json",
    "GF-2": FIXTURE_DIR / "golden" / "gf2.json",
    "GF-3": FIXTURE_DIR / "golden" / "gf3.json",
}


class FixtureQuoteSource:
    def __init__(self, quotes: list[LegQuote]):
        self._by_leg: dict[int, list[LegQuote]] = {}
        for q in quotes:
            self._by_leg.setdefault(q.instrument_id, []).append(q)
        for v in self._by_leg.values():
            v.sort(key=lambda x: x.record_ts)

    def leg_quote(self, leg: Leg, frame_end: datetime) -> LegQuote | None:
        recs = self._by_leg.get(leg.instrument_id, [])
        best = None
        for r in recs:
            if r.record_ts <= frame_end:
                best = r
            else:
                break
        if best is None or to_et(best.record_ts).date() != to_et(frame_end).date():
            return None
        return replace(best, frame_end=frame_end)


class FixtureBarSource:
    def __init__(self, rows: list[dict]):
        self._c = {(r["issuer"], date.fromisoformat(r["session"])): Decimal(r["close"]) for r in rows}

    def close(self, issuer: str, session: date) -> Decimal | None:
        return self._c.get((issuer, session))


@dataclass
class Fixture:
    fixture_id: str
    run_id: str
    raw: dict
    config: Config
    events: list[PlannedEvent]
    actual_releases: list[ActualRelease]
    plans: list[OpportunityPlan]
    quotes: FixtureQuoteSource
    bars: FixtureBarSource
    move_forecasts: list[MoveForecast]
    expected: dict = field(default_factory=dict)

    def plans_provider(self):
        plans = self.plans

        class _P:
            def plans(self, events: Any = None) -> list[OpportunityPlan]:
                return list(plans)
        return _P()


def load_fixture(path_or_id: str | Path, config: Config | None = None) -> Fixture:
    if isinstance(path_or_id, str) and path_or_id in GOLDEN_PATHS:
        path = GOLDEN_PATHS[path_or_id]
    elif isinstance(path_or_id, str) and path_or_id.upper() in ("WF-0", "WF0"):
        path = WF0_PATH
    else:
        path = Path(path_or_id)
    raw = json.loads(Path(path).read_text())
    base = config or load_config()
    cfg = base.with_overrides(raw.get("config_overrides") or {})
    return Fixture(
        fixture_id=raw["fixture_id"], run_id=raw["run_id"], raw=raw, config=cfg,
        events=[from_dict(PlannedEvent, e) for e in raw.get("events", [])],
        actual_releases=[from_dict(ActualRelease, e) for e in raw.get("actual_releases", [])],
        plans=[from_dict(OpportunityPlan, p) for p in raw.get("plans", [])],
        quotes=FixtureQuoteSource([from_dict(LegQuote, q) for q in raw.get("leg_quotes", [])]),
        bars=FixtureBarSource(raw.get("daily_closes", [])),
        move_forecasts=[from_dict(MoveForecast, f) for f in raw.get("move_forecasts", [])],
        expected=raw.get("expected", {}),
    )


def all_fixture_ids() -> list[str]:
    return ["WF-0", *GOLDEN_PATHS.keys()]
