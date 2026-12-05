"""Opportunity construction (eligibility + selection + t0 features) and DecisionSnapshot freezing (5.2).

Input is A1's PlannedEvent (desk.contracts.types); event_id is opaque. snapshot_id = A0's
canonical.snapshot_id_for (sha256 of the canonical JSON of every field except snapshot_id).
"""
from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path

import pandas as pd

from desk.contracts.canonical import snapshot_id_for
from desk.contracts.enums import Flag, Mode, Partition, Policy, PrimaryReason, ReleaseClass, TimingClass
from desk.contracts.types import DecisionSnapshot, PlannedEvent
from desk.models.features import hist_move
from desk.policy import reasons as R
from desk.policy.config import DeskConfig, lake_root
from desk.policy.selection import Selection, select_contracts
from desk.policy.timing import PolicyWindow, policy_window, sessions_between, timing_eligibility

POLICIES = (Policy.RUNUP, Policy.THROUGH)


def load_moves(path: Path | None = None) -> pd.DataFrame | None:
    p = path or lake_root() / "calendar" / "resolved_moves.parquet"
    return pd.read_parquet(p) if Path(p).exists() else None


def _d(x) -> date | None:
    if x is None:
        return None
    try:
        if pd.isna(x):
            return None
    except (TypeError, ValueError):
        pass
    return pd.Timestamp(x).date()


def s_minus_3(S: date) -> date | None:
    """Third regular session before S on the exchange calendar (RUNUP entry session)."""
    sess = [s for s in sessions_between(S - timedelta(days=14), S) if s < S]
    return sess[-3] if len(sess) >= 3 else None


def planned_event_from_row(r: dict) -> PlannedEvent:
    """Legacy events.parquet row (A1 pre-factory schema) -> PlannedEvent. Used only when load_calendar is absent."""
    part = str(r.get("partition") or "train")
    part = {"dev": "train", "cohort": "shared"}.get(part, part)
    tc = str(r.get("timing_class") or "UNCONFIRMED")
    unsupported = []
    if r.get("runup_supported") is False:
        unsupported.append(Policy.RUNUP)
    if r.get("through_supported") is False:
        unsupported.append(Policy.THROUGH)
    return PlannedEvent(
        event_id=str(r["event_id"]), issuer=str(r.get("ticker") or r.get("issuer")),
        fiscal_period=str(r.get("fiscal_period") or ""), release_date=_d(r["release_date"]),
        planned_class=ReleaseClass(str(r.get("planned_class") or "AMC")), planned_s=_d(r["S"]), planned_n=_d(r["N"]),
        timing_class=TimingClass(tc), notice_id=None, notice_available_at=None, partition=Partition(part),
        runup_s_minus_3=_d(r.get("S_minus_3")), unsupported_policies=tuple(unsupported))


@dataclass(frozen=True)
class Opportunity:
    event_id: str
    ticker: str
    policy: Policy
    partition: Partition
    window: PolicyWindow
    timing_class: TimingClass
    reason: PrimaryReason | None            # eligibility reason (None -> priceable & funded-eligible)
    flags: tuple[Flag, ...]                 # plan-level flags (session flags, INFERRED_TIMING, OFF_SESSION)
    selection: Selection | None
    im0: Decimal | None = None
    hist_move: Decimal | None = None
    hist_n: int = 0
    hist_dates: tuple[str, ...] = ()
    ratio: Decimal | None = None
    event: PlannedEvent | None = None

    @property
    def priced(self) -> bool:
        """A package was selected (it may still be funded-ineligible on spread or timing)."""
        return self.selection is not None and self.selection.legs is not None

    @property
    def snapshot_allowed(self) -> bool:
        return self.priced and self.timing_class in (TimingClass.CONFIRMED, TimingClass.INFERRED)


def build_opportunity(ev: PlannedEvent, policy, lake, moves: pd.DataFrame | None,
                      cfg: DeskConfig = DeskConfig()) -> Opportunity:
    """Eligibility and selection for one (event, policy).

    Selection runs even when timing is UNCONFIRMED (eligibility_reason NO_ADVANCE_SCHEDULE) so that A9 can build
    Train/Validation labels from the plan's legs/p0/s0/u; such opportunities are never funded.
    """
    policy = Policy(policy)
    S, N = ev.planned_s, ev.planned_n
    S3 = ev.runup_s_minus_3 or (s_minus_3(S) if policy == Policy.RUNUP else None)
    win = policy_window(policy.value, S, N, S3, cfg)
    t_reason, t_flags = timing_eligibility(ev.planned_class, ev.timing_class)
    flags = tuple(dict.fromkeys(tuple(Flag(f) for f in ev.session_flags) + tuple(t_flags)))
    base = dict(event_id=ev.event_id, ticker=ev.issuer, policy=policy, partition=Partition(ev.partition),
                window=win,
                timing_class=TimingClass(ev.timing_class), event=ev)
    if win.reason or policy in tuple(Policy(p) for p in ev.unsupported_policies) or t_reason == R.SESSION_UNSUPPORTED:
        return Opportunity(**base, reason=R.SESSION_UNSUPPORTED, flags=flags, selection=None)
    sel = select_contracts(lake, ev.issuer, win.t0, N, cfg)
    reason = t_reason or sel.reason
    if sel.legs is None:
        return Opportunity(**base, reason=reason, flags=flags, selection=sel)
    im0 = sel.p0 / sel.spot.mid
    hm, hn, hd = hist_move(moves, ev.issuer, win.t0, cfg.hist_moves_k, cfg.hist_moves_min)
    rho = (hm / im0) if (hm is not None and im0 > 0) else None
    return Opportunity(**base, reason=reason, flags=flags, selection=sel, im0=im0, hist_move=hm, hist_n=hn,
                       hist_dates=hd, ratio=rho)


def make_snapshot(opp: Opportunity, *, run_id: str, mode, research_status: str,
                  evidence_ids: tuple[str, ...], forecasts: dict, model_ids: dict) -> DecisionSnapshot:
    if not opp.snapshot_allowed:
        raise ValueError(f"{opp.event_id}: no snapshot without a package and CONFIRMED/INFERRED timing")
    sel = opp.selection
    s = DecisionSnapshot(snapshot_id="", run_id=run_id, mode=Mode(mode), event_id=opp.event_id, policy=opp.policy,
                         t0=opp.window.t0, legs=sel.legs, spot_mid=sel.spot.mid, a0=sel.a0, b0=sel.b0, p0=sel.p0,
                         im0=opp.im0, hist_move=opp.hist_move, ratio=opp.ratio, timing_class=opp.timing_class,
                         research_status=str(research_status), evidence_ids=tuple(evidence_ids),
                         forecasts=dict(forecasts), model_ids=dict(model_ids))
    return replace(s, snapshot_id=snapshot_id_for(s))


def snapshot_hash_ok(s: DecisionSnapshot) -> bool:
    return snapshot_id_for(s) == s.snapshot_id
