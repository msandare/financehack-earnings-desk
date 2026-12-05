"""Glue for the A5 commands: planned events, opportunity feature tables, decision records for the CLI."""
from __future__ import annotations

import json
import logging
from decimal import Decimal
from typing import Sequence

import pandas as pd

from desk.contracts.canonical import canonical_json, to_jsonable
from desk.contracts.enums import Partition
from desk.contracts.types import PlannedEvent
from desk.policy.arms import trade_intent
from desk.policy.config import DeskConfig, lake_root
from desk.policy.event_ids import aliases
from desk.policy.provider import Decision, ModelForecaster, build_provider
from desk.policy.snapshot import load_moves, planned_event_from_row

log = logging.getLogger(__name__)
ALL_PARTITIONS = tuple(p.value for p in Partition)


def load_events(partitions: Sequence[str] = ALL_PARTITIONS, cfg=None) -> list[PlannedEvent]:
    """PlannedEvents from A1's factory (desk.providers.events.calendar:load_calendar); if that factory is not
    available yet, from the legacy $LAKE_ROOT/calendar/events.parquet (legacy date-based ids)."""
    try:
        from desk.providers.events.calendar import load_calendar
    except ImportError:
        load_calendar = None
    if load_calendar is not None:
        from desk.contracts.config import load_config
        return list(load_calendar(cfg or load_config()).events(list(partitions)))
    log.warning("desk.providers.events.calendar:load_calendar not available; reading legacy events.parquet")
    df = pd.read_parquet(lake_root() / "calendar" / "events.parquet")
    known = {p.value for p in Partition}
    evs = [planned_event_from_row(r) for r in df.to_dict("records")
           if {"dev": "train", "cohort": "shared"}.get(str(r.get("partition")), str(r.get("partition"))) in known]
    want = {str(p) for p in partitions}
    return [e for e in evs if e.partition.value in want]


def find_event(event_id: str, events: Sequence[PlannedEvent] | None = None) -> PlannedEvent:
    events = load_events() if events is None else events
    ids = aliases(event_id)
    hit = [e for e in events if e.event_id in ids]
    if len(hit) != 1:
        raise KeyError(f"event {event_id} (aliases {sorted(ids)}): {len(hit)} matching planned events")
    return hit[0]


def opportunity_record(d: Decision) -> dict:
    """Flat row for $LAKE_ROOT/policy/opportunities_<partition>.parquet (t0 features only, no outcomes)."""
    p, opp = d.plan, d.opportunity
    legs = p.legs or (None, None)
    s = lambda x: None if x is None else str(to_jsonable(x))
    sel = opp.selection
    return {
        "event_id": p.event_id, "ticker": p.issuer, "policy": p.policy.value, "partition": p.partition.value,
        "t0": pd.Timestamp(p.t0), "u": pd.Timestamp(p.u), "timing_class": opp.timing_class.value,
        "reason": p.eligibility_reason.value if p.eligibility_reason else None,
        "flags": ",".join(f.value for f in p.flags),
        "funded_eligible": bool(sel.funded_eligible) if sel else False,
        "label_eligible": bool(sel.label_eligible) if sel else False,
        "spot_mid": s(sel.spot.mid) if sel and sel.spot else None,
        "expiry": legs[0].expiration if legs[0] else None,
        "strike": s(legs[0].strike) if legs[0] else None,
        "call_id": legs[0].instrument_id if legs[0] else None, "put_id": legs[1].instrument_id if legs[1] else None,
        "call_symbol": legs[0].raw_symbol if legs[0] else None, "put_symbol": legs[1].raw_symbol if legs[1] else None,
        "a0": s(p.a0), "b0": s(sel.b0) if sel and sel.b0 is not None else None, "p0": s(p.p0), "s0": s(p.s0),
        "im0": s(opp.im0), "hist_move": s(opp.hist_move), "hist_n": opp.hist_n, "ratio": s(opp.ratio),
        "skipped": "|".join(p.skipped_strikes),
    }


def build_opportunities(partition: str, lake, cfg: DeskConfig = DeskConfig(), events: list | None = None,
                        moves: pd.DataFrame | None = None, write: bool = True, run_id: str = "features") -> pd.DataFrame:
    """t0 features for every event x policy of a partition (decision side only; models not consulted)."""
    events = load_events((partition,)) if events is None else [e for e in events if e.partition.value == partition]
    prov = build_provider(cfg, run_id=run_id, mode="HISTORICAL", lake=lake,
                          moves=load_moves() if moves is None else moves, models="none")
    recs = []
    for e in events:
        for pol in prov.policies:
            try:
                recs.append(opportunity_record(prov.decide(e, pol)))
            except Exception as ex:  # keep going; record the failure
                recs.append({"event_id": e.event_id, "ticker": e.issuer, "policy": pol.value,
                             "partition": e.partition.value, "reason": f"ERROR:{type(ex).__name__}:{ex}"})
    df = pd.DataFrame(recs)
    if write:
        p = lake_root() / "policy" / f"opportunities_{partition}.parquet"
        p.parent.mkdir(parents=True, exist_ok=True)
        df.to_parquet(p, index=False)
    return df


def decision_record(d: Decision, note: str = "") -> dict:
    p, opp = d.plan, d.opportunity
    sel = opp.selection
    snap = p.snapshot
    arms = []
    for a in p.arm_decisions:
        ti = trade_intent(a, opp, snap, p.run_id)
        arms.append({"arm": a.arm, "account_id": a.account_id, "action": a.action, "V": a.v, "L": a.limit,
                     "q": a.proposed_quantity, "reason": a.primary_reason, "flags": list(a.flags),
                     "model_id": a.model_id, "intent": ti})
    prem = d.predictions.get("PREMIUM_ONLY")
    return json.loads(canonical_json({
        "event_id": p.event_id, "policy": p.policy, "partition": p.partition, "t0": p.t0, "u": p.u,
        "entry_deadline": opp.window.entry_deadline, "eligibility_reason": p.eligibility_reason,
        "flags": list(p.flags), "skipped_strikes": list(p.skipped_strikes),
        "selection": None if sel is None else {
            "spot": None if sel.spot is None else {"ts": sel.spot.ts, "mid": sel.spot.mid, "feed": sel.spot.feed},
            "legs": sel.legs, "a0": sel.a0, "b0": sel.b0, "p0": sel.p0, "s0": sel.s0,
            "funded_eligible": sel.funded_eligible, "label_eligible": sel.label_eligible},
        "features": {"im0": opp.im0, "hist_move": opp.hist_move, "hist_n": opp.hist_n,
                     "hist_dates": list(opp.hist_dates), "ratio": opp.ratio},
        "research": {"status": d.research.status, "g1": d.research.g1, "vetoes": list(d.research.vetoes),
                     "cost_usd": d.research.cost_usd},
        "snapshot": snap,
        "arms": arms,
        "comparators": {"PREMIUM_ONLY": None if prem is None else {
            "V": prem.value, "reason": prem.reason, "flags": list(prem.flags), "model_id": prem.model_id}},
        "model_note": note,
    }))


def decide_event(event_id: str, policy: str, lake, *, run_id: str = "adhoc", mode: str = "HISTORICAL",
                 models: str = "auto", cfg: DeskConfig = DeskConfig(), cash: Decimal | None = None,
                 events: list | None = None, moves: pd.DataFrame | None = None) -> dict:
    ev = find_event(event_id, events)
    fc = ModelForecaster(models, cfg)
    prov = build_provider(cfg, run_id=run_id, mode=mode, lake=lake, moves=moves, forecaster=fc)
    d = prov.decide(ev, policy)
    if cash is not None:   # what-if: re-size proposals with a given available cash (governor still decides)
        from desk.policy.arms import decide
        _, arms, _ = decide(d.opportunity, None, run_id=run_id, mode=mode, research=d.research, cfg=cfg,
                            preds=d.predictions, cash_avail=cash)
        from dataclasses import replace
        d = Decision(replace(d.plan, arm_decisions=tuple(arms)), d.opportunity, d.predictions, d.research)
    return decision_record(d, fc.notes.get((ev.event_id, d.plan.policy), ""))
