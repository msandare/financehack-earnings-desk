"""Opportunity construction (eligibility + selection + t0 features) and DecisionSnapshot freezing (5.2).

snapshot_id = sha256 of the canonical JSON of every DecisionSnapshot field except snapshot_id itself.
"""
from __future__ import annotations

import dataclasses
import json
from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path

import pandas as pd

from desk.contracts.types import DecisionSnapshot
from desk.models.features import hist_move, q12, ratio as ratio_of
from desk.policy import reasons as R
from desk.policy.canonical import sha256_hex, to_jsonable
from desk.policy.config import DeskConfig, lake_root
from desk.policy.selection import Selection, select_contracts
from desk.policy.timing import PolicyWindow, policy_window, timing_eligibility

POLICIES = ("RUNUP", "THROUGH")


def _d(x) -> date | None:
    if x is None:
        return None
    try:
        if pd.isna(x):
            return None
    except (TypeError, ValueError):
        pass
    return pd.Timestamp(x).date()


def load_events(path: Path | None = None) -> pd.DataFrame:
    return pd.read_parquet(path or lake_root() / "calendar" / "events.parquet")


def load_moves(path: Path | None = None) -> pd.DataFrame | None:
    p = path or lake_root() / "calendar" / "resolved_moves.parquet"
    return pd.read_parquet(p) if Path(p).exists() else None


def event_row(events: pd.DataFrame, event_id: str) -> dict:
    r = events[events["event_id"] == event_id]
    if len(r) != 1:
        raise KeyError(f"event {event_id}: {len(r)} rows in events.parquet")
    return r.iloc[0].to_dict()


@dataclass(frozen=True)
class Opportunity:
    event_id: str
    ticker: str
    policy: str
    partition: str | None
    window: PolicyWindow
    timing_class: str | None
    reason: str | None                      # terminal eligibility reason (None -> priceable & funded-eligible)
    flags: tuple[str, ...]
    selection: Selection | None
    im0: Decimal | None = None
    hist_move: Decimal | None = None
    hist_n: int = 0
    hist_dates: tuple[str, ...] = ()
    ratio: Decimal | None = None

    @property
    def priced(self) -> bool:
        """A package was selected (it may still be funded-ineligible on spread)."""
        return self.selection is not None and self.selection.legs is not None


def build_opportunity(ev: dict, policy: str, lake, moves: pd.DataFrame | None, cfg: DeskConfig = DeskConfig(),
                      require_timing: bool = True) -> Opportunity:
    S, N, S3 = _d(ev["S"]), _d(ev["N"]), _d(ev.get("S_minus_3"))
    win = policy_window(policy, S, N, S3, cfg)
    t_reason, flags = timing_eligibility(ev.get("planned_class"), ev.get("timing_class"))
    base = dict(event_id=ev["event_id"], ticker=ev["ticker"], policy=policy, partition=ev.get("partition"),
                window=win, timing_class=ev.get("timing_class"))
    if win.reason:
        return Opportunity(**base, reason=win.reason, flags=flags, selection=None)
    if t_reason and (require_timing or t_reason == R.SESSION_UNSUPPORTED):
        return Opportunity(**base, reason=t_reason, flags=flags, selection=None)
    sel = select_contracts(lake, ev["ticker"], win.t0, N, cfg)
    flags = flags + sel.flags
    if sel.legs is None:
        return Opportunity(**base, reason=sel.reason, flags=flags, selection=sel)
    im0 = q12(sel.p0 / sel.spot.mid)
    hm, hn, hd = hist_move(moves, ev["ticker"], win.t0, cfg.hist_moves_k, cfg.hist_moves_min)
    rho = ratio_of(hm, im0)
    if rho is None:
        flags = flags + (R.NO_FEATURE_SUPPORT,)
    reason = sel.reason if sel.reason else (t_reason if require_timing else None)
    return Opportunity(**base, reason=reason, flags=flags, selection=sel, im0=im0, hist_move=hm, hist_n=hn,
                       hist_dates=hd, ratio=rho)


def make_snapshot(opp: Opportunity, *, run_id: str, mode: str, research_status: str,
                  evidence_ids: tuple[str, ...], forecasts: dict, model_ids: dict) -> DecisionSnapshot:
    sel = opp.selection
    if opp.timing_class not in ("CONFIRMED", "INFERRED"):
        raise ValueError(f"{opp.event_id}: no snapshot without CONFIRMED/INFERRED timing (got {opp.timing_class})")
    tc = opp.timing_class
    fields = dict(run_id=run_id, mode=mode, event_id=opp.event_id, policy=opp.policy, t0=opp.window.t0,
                  legs=sel.legs, spot_mid=sel.spot.mid, a0=sel.a0, b0=sel.b0, p0=sel.p0, im0=opp.im0,
                  hist_move=opp.hist_move, ratio=opp.ratio, timing_class=tc, research_status=research_status,
                  evidence_ids=tuple(evidence_ids), forecasts=dict(forecasts), model_ids=dict(model_ids))
    sid = sha256_hex(fields)
    return DecisionSnapshot(snapshot_id=sid, **fields)


def snapshot_hash_ok(s: DecisionSnapshot) -> bool:
    d = {f.name: getattr(s, f.name) for f in dataclasses.fields(s) if f.name != "snapshot_id"}
    return sha256_hex(d) == s.snapshot_id


def opportunity_record(opp: Opportunity) -> dict:
    """Flat row for $LAKE_ROOT/policy/opportunities_<partition>.parquet (features only, no outcomes)."""
    sel = opp.selection
    legs = sel.legs if sel is not None and sel.legs else (None, None)
    s = lambda x: None if x is None else str(x)
    return {
        "event_id": opp.event_id, "ticker": opp.ticker, "policy": opp.policy, "partition": opp.partition,
        "t0": opp.window.t0, "u": opp.window.u, "timing_class": opp.timing_class,
        "reason": opp.reason, "flags": ",".join(opp.flags),
        "funded_eligible": bool(sel.funded_eligible) if sel else False,
        "label_eligible": bool(sel.label_eligible) if sel else False,
        "spot_mid": s(sel.spot.mid) if sel and sel.spot else None,
        "expiry": sel.expiry if sel else None,
        "strike": s(legs[0].strike) if legs[0] else None,
        "call_id": legs[0].instrument_id if legs[0] else None, "put_id": legs[1].instrument_id if legs[1] else None,
        "call_symbol": legs[0].raw_symbol if legs[0] else None, "put_symbol": legs[1].raw_symbol if legs[1] else None,
        "a0": s(sel.a0) if sel else None, "b0": s(sel.b0) if sel else None, "p0": s(sel.p0) if sel else None,
        "s0": s(sel.s0) if sel else None, "im0": s(opp.im0), "hist_move": s(opp.hist_move),
        "hist_n": opp.hist_n, "ratio": s(opp.ratio),
        "skipped": json.dumps([to_jsonable(k) for k in sel.skipped]) if sel else "[]",
    }
