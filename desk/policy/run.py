"""Glue for the A5 commands: opportunity tables, research inputs, model bundle choice, decision records."""
from __future__ import annotations

import json
from datetime import datetime
from decimal import Decimal
from pathlib import Path

import pandas as pd

from desk.models.features import g1_from_frame
from desk.policy.arms import ArmDecision, ResearchInputs, decide
from desk.policy.canonical import to_jsonable
from desk.policy.config import DeskConfig, lake_root, partition_members
from desk.policy.snapshot import POLICIES, build_opportunity, event_row, load_events, load_moves, opportunity_record


def build_opportunities(partition: str, lake, cfg: DeskConfig = DeskConfig(), events: pd.DataFrame | None = None,
                        moves: pd.DataFrame | None = None, write: bool = True) -> pd.DataFrame:
    """t0 features for every event x policy in a partition (decision-side only; no outcomes read).

    Timing evidence is NOT required here (require_timing=False) so that labels/features exist for every
    priceable event; funded eligibility is decided again at decision time.
    """
    events = load_events() if events is None else events
    moves = load_moves() if moves is None else moves
    ev = events[events["partition"].isin(partition_members(partition))] if partition != "all" else events
    recs = []
    for e in ev.to_dict("records"):
        for pol in POLICIES:
            try:
                opp = build_opportunity(e, pol, lake, moves, cfg, require_timing=False)
                recs.append(opportunity_record(opp))
            except Exception as ex:  # keep going; record the failure
                recs.append({"event_id": e["event_id"], "ticker": e["ticker"], "policy": pol,
                             "partition": e.get("partition"), "reason": f"ERROR:{type(ex).__name__}:{ex}"})
    df = pd.DataFrame(recs)
    if write:
        p = lake_root() / "policy" / f"opportunities_{partition}.parquet"
        p.parent.mkdir(parents=True, exist_ok=True)
        df.to_parquet(p, index=False)
    return df


def _as_tuple(v) -> tuple:
    if v is None:
        return ()
    if isinstance(v, str):
        return tuple(x.strip() for x in v.replace(";", ",").split(",") if x.strip())
    if hasattr(v, "__iter__"):
        return tuple(str(x) for x in v)
    try:
        if pd.isna(v):
            return ()
    except (TypeError, ValueError):
        pass
    return (str(v),)


def research_inputs(event_id: str, t0: datetime, research: pd.DataFrame | None = None,
                    policy: str | None = None) -> ResearchInputs:
    """A3 research row for (event, policy): status, G1 (OBSERVED only), veto codes, evidence ids."""
    if research is None:
        rp = lake_root() / "research" / "features.parquet"
        if not rp.exists():
            return ResearchInputs(status="NOT_RUN")
        research = pd.read_parquet(rp)
    r = research[research["event_id"] == event_id]
    if policy is not None and "policy" in r.columns:
        r = r[r["policy"] == policy]
    if len(r) == 0:
        return ResearchInputs(status="NOT_RUN")
    row = r.iloc[-1].to_dict()
    status = str(row.get("research_status") or "COMPLETE")
    g1 = g1_from_frame(r, event_id, t0, policy)
    vetoes = _as_tuple(row.get("veto_codes", row.get("vetoes")))
    ev_ids = _as_tuple(row.get("evidence_ids"))
    return ResearchInputs(status=status, g1=g1, vetoes=vetoes, evidence_ids=tuple(sorted(ev_ids)))


def model_bundle(policy: str, t0: datetime, partition: str | None, how: str = "auto", cfg: DeskConfig = DeskConfig()):
    """'frozen' -> $LAKE_ROOT/models/FROZEN_<policy>.json; 'pit' -> refit in memory on Train labels available
    strictly before t0 (used for decisions inside Train, e.g. development cases). Returns (bundle, note)."""
    from desk.models.pricing import fit_all
    from desk.models.train import load_frozen, load_training_rows, labels_path, opportunities_path
    if how == "none":
        return None, "models disabled (--models none)"
    if how == "auto":
        how = "pit" if partition in ("train", "dev", None) else "frozen"
    if how == "frozen":
        b = load_frozen(policy)
        return b, ("frozen artifacts" if b else "no FROZEN_<policy>.json; run python -m desk.models train")
    if not labels_path().exists() or not opportunities_path("train").exists():
        return None, f"pit: missing {labels_path()} or {opportunities_path('train')}"
    rows, audit = load_training_rows(policy, t0, max_spread=cfg.funded_max_spread)
    return fit_all(rows, policy, cfg), f"pit refit on {len(rows)} Train labels available before t0; audit={audit}"


def decision_record(snap, arms: list[ArmDecision], preds: dict, opp, note: str) -> dict:
    sel = opp.selection
    return to_jsonable({
        "event_id": opp.event_id, "policy": opp.policy, "partition": opp.partition,
        "t0": opp.window.t0, "u": opp.window.u, "entry_deadline": opp.window.entry_deadline,
        "eligibility_reason": opp.reason, "flags": list(opp.flags),
        "selection": None if sel is None else {
            "expiry": sel.expiry, "spot": None if sel.spot is None else {"ts": sel.spot.ts, "mid": sel.spot.mid,
                                                                       "source": sel.spot.source},
            "legs": sel.legs, "a0": sel.a0, "b0": sel.b0, "p0": sel.p0, "s0": sel.s0,
            "funded_eligible": sel.funded_eligible, "label_eligible": sel.label_eligible,
            "skipped": list(sel.skipped)},
        "features": {"im0": opp.im0, "hist_move": opp.hist_move, "hist_n": opp.hist_n,
                     "hist_dates": list(opp.hist_dates), "ratio": opp.ratio},
        "snapshot": snap,
        "arms": [{"arm": a.arm, "account_id": a.account_id, "V": a.value, "L": a.limit, "q": a.quantity,
                  "reservation": a.reservation, "reason": a.reason, "flags": list(a.flags),
                  "model_id": a.model_id, "intent": a.intent, "detail": a.detail} for a in arms],
        "comparators": {"PREMIUM_ONLY": None if "PREMIUM_ONLY" not in preds else {
            "V": preds["PREMIUM_ONLY"].value, "reason": preds["PREMIUM_ONLY"].reason,
            "flags": list(preds["PREMIUM_ONLY"].flags), "model_id": preds["PREMIUM_ONLY"].model_id}},
        "model_note": note,
    })


def decide_event(event_id: str, policy: str, lake, *, run_id: str = "adhoc", mode: str = "HISTORICAL",
                 models: str = "auto", cfg: DeskConfig = DeskConfig(), cash: Decimal | None = None,
                 events: pd.DataFrame | None = None, moves: pd.DataFrame | None = None) -> dict:
    events = load_events() if events is None else events
    moves = load_moves() if moves is None else moves
    ev = event_row(events, event_id)
    opp = build_opportunity(ev, policy, lake, moves, cfg, require_timing=True)
    bundle, note = model_bundle(policy, opp.window.t0, opp.partition, models, cfg)
    res = research_inputs(event_id, opp.window.t0, policy=policy)
    snap, arms, preds = decide(opp, bundle, run_id=run_id, mode=mode, research=res, cash_avail=cash, cfg=cfg)
    return decision_record(snap, arms, preds, opp, note)
