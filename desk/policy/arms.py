"""The five arms (7.4-7.7): CASH, ALWAYS_BUY, PRICE_ONLY, CHALLENGER, RESEARCH.

Policy PROPOSES TradeIntents; the governor (Workstream B, A8) authorizes, downsizes or denies.
This module must not import desk.execution (14.5).
"""
from __future__ import annotations

from dataclasses import dataclass, field
from decimal import Decimal

from desk.contracts import DecisionSnapshot, TradeIntent
from desk.models.pricing import PredictResult, predict_all
from desk.policy import reasons as R
from desk.policy.canonical import sha256_hex
from desk.policy.config import DeskConfig
from desk.policy.limits import Sizing, always_buy_limit, hurdle, limit_price, size
from desk.policy.snapshot import Opportunity, make_snapshot

ARMS = ("CASH", "ALWAYS_BUY", "PRICE_ONLY", "CHALLENGER", "RESEARCH")
FORECAST_ARMS = ("PRICE_ONLY", "CHALLENGER", "RESEARCH")


@dataclass(frozen=True)
class ResearchInputs:
    status: str = "NOT_RUN"                 # COMPLETE, RESEARCH_LATE, SOURCE_UNAVAILABLE, NOT_RUN, ...
    g1: Decimal | None = None
    vetoes: tuple[str, ...] = ()            # SCHEDULE_REVISED, TIMING_UNRESOLVED, INJECTION_SUSPECT
    evidence_ids: tuple[str, ...] = ()


@dataclass(frozen=True)
class ArmDecision:
    arm: str
    account_id: str
    value: Decimal | None                   # V (forecast arms) or None
    limit: Decimal | None
    quantity: int
    reservation: Decimal
    reason: str | None                      # primary terminal reason; None -> intent proposed
    flags: tuple[str, ...]
    model_id: str | None
    intent: TradeIntent | None
    detail: dict = field(default_factory=dict)


def account_id_for(arm: str, policy: str) -> str:
    return f"{policy}:{arm}"


def intent_id(run_id: str, account_id: str, event_id: str, policy: str, leg_ids: tuple[int, int], kind: str = "ENTRY") -> str:
    return sha256_hex([run_id, account_id, event_id, policy, list(leg_ids), kind])


def _research_effective(res: ResearchInputs) -> tuple[Decimal | None, tuple[str, ...], str | None]:
    """(g1 to use, flags, veto reason). RESEARCH_LATE / injection drop the feature; schedule vetoes block."""
    flags, g1 = [], res.g1
    if res.status != "COMPLETE":
        g1 = None
        if res.status in (R.RESEARCH_LATE, R.SOURCE_UNAVAILABLE):
            flags.append(res.status)
    veto = None
    for v in res.vetoes:
        if v in (R.INJECTION_SUSPECT,):
            g1 = None
            flags.append(R.INJECTION_SUSPECT)
        elif v in R.VETO_REASON_MAP and veto is None:
            veto = R.VETO_REASON_MAP[v]
    return g1, tuple(flags), veto


def decide(opp: Opportunity, bundle: dict[str, dict] | None, *, run_id: str, mode: str,
           research: ResearchInputs = ResearchInputs(), cash_avail: dict[str, Decimal] | Decimal | None = None,
           cfg: DeskConfig = DeskConfig(), check_label_cutoff: bool = True
           ) -> tuple[DecisionSnapshot | None, list[ArmDecision], dict[str, PredictResult]]:
    """Returns (snapshot or None if no package, per-arm decisions, raw predictions incl. PREMIUM_ONLY)."""

    def cash_for(acct):
        if cash_avail is None:
            return cfg.starting_equity_usd
        if isinstance(cash_avail, dict):
            return cash_avail.get(acct, cfg.starting_equity_usd)
        return cash_avail

    pol = opp.policy
    out: list[ArmDecision] = []
    if not opp.priced:
        for arm in ARMS:
            reason = R.CASH_ACCOUNT if arm == "CASH" else opp.reason
            out.append(ArmDecision(arm, account_id_for(arm, pol), None, None, 0, Decimal(0), reason, opp.flags,
                                   None, None))
        return None, out, {}

    sel = opp.selection
    g1, rflags, veto = _research_effective(research)
    preds: dict[str, PredictResult] = {}
    if bundle is not None:
        preds = predict_all(bundle, sel.p0, opp.im0, opp.ratio, g1, opp.window.t0 if check_label_cutoff else None)
    forecasts, model_ids = {}, {}
    for arm in FORECAST_ARMS:
        pr = preds.get(arm)
        if pr is None:
            forecasts[arm] = {"unsupported": R.INSUFFICIENT_SUPPORT}
            continue
        forecasts[arm] = str(pr.value) if pr.value is not None else {"unsupported": pr.reason}
        model_ids[arm] = pr.model_id
    snap = make_snapshot(opp, run_id=run_id, mode=mode, research_status=research.status,
                         evidence_ids=research.evidence_ids, forecasts=forecasts, model_ids=model_ids)
    legs = (sel.legs[0].instrument_id, sel.legs[1].instrument_id)
    h = hurdle(sel.p0, cfg)

    def propose(arm, L, value, model_id, extra_flags=(), detail=None):
        acct = account_id_for(arm, pol)
        flags = tuple(opp.flags) + tuple(extra_flags)
        if opp.reason:   # EXCESS_SPREAD or timing reason: priced for labels/diagnostics, never funded
            return ArmDecision(arm, acct, value, L, 0, Decimal(0), opp.reason, flags, model_id, None, detail or {})
        sz: Sizing = size(L, sel.a0, cash_for(acct), cfg, h)
        flags = flags + sz.flags
        if sz.reason:
            return ArmDecision(arm, acct, value, L, 0, Decimal(0), sz.reason, flags, model_id, None, detail or {})
        ti = TradeIntent(intent_id=intent_id(run_id, acct, opp.event_id, pol, legs), account_id=acct,
                         snapshot_id=snap.snapshot_id, side="BUY", quantity=sz.quantity, limit=L,
                         expires_at=opp.window.entry_deadline,
                         expires_at_note="frames ending in (t0, expires_at], deadline inclusive; no entry after 15:50 ET")
        return ArmDecision(arm, acct, value, L, sz.quantity, sz.reservation, None, flags, model_id, ti, detail or {})

    for arm in ARMS:
        if arm == "CASH":
            out.append(ArmDecision(arm, account_id_for(arm, pol), None, None, 0, Decimal(0), R.CASH_ACCOUNT,
                                   opp.flags, None, None))
        elif arm == "ALWAYS_BUY":
            out.append(propose(arm, always_buy_limit(sel.a0, cfg), None, None))
        else:
            pr = preds.get(arm)
            extra = tuple(pr.flags) if pr else ()
            if arm == "RESEARCH":
                extra = tuple(sorted(set(extra) | set(rflags)))
                if veto:
                    out.append(ArmDecision(arm, account_id_for(arm, pol), pr.value if pr else None, None, 0,
                                           Decimal(0), veto, tuple(opp.flags) + extra,
                                           pr.model_id if pr else None, None))
                    continue
            if pr is None or pr.value is None:
                reason = (pr.reason if pr else None) or R.INSUFFICIENT_SUPPORT
                out.append(ArmDecision(arm, account_id_for(arm, pol), None, None, 0, Decimal(0), reason,
                                       tuple(opp.flags) + extra, pr.model_id if pr else None, None))
                continue
            L = limit_price(pr.value, sel.p0, cfg)
            out.append(propose(arm, L, pr.value, pr.model_id, extra, pr.detail))
    return snap, out, preds
