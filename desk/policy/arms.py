"""The five funded arms (7.4-7.7): CASH, ALWAYS_BUY, PRICE_ONLY, CHALLENGER, RESEARCH -> contract ArmDecisions.

Policy PROPOSES; the governor (Workstream B, A8) authorizes, re-sizes with real cash or denies. Proposed q uses
size_quantity(..., cash_avail=C_pos) unless the caller passes per-account cash. L, H, q, ALWAYS_BUY L and the
fee come from desk.contracts.money via desk.policy.limits. This module must not import desk.execution (14.5).
"""
from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal

from desk.contracts.canonical import intent_id as _intent_id
from desk.contracts.enums import FUNDED_ARMS, Action, Arm, Flag, ResearchStatus, Side
from desk.contracts.types import ArmDecision, DecisionSnapshot, TradeIntent, account_id_for
from desk.models.pricing import PredictResult, predict_all
from desk.policy import reasons as R
from desk.policy.config import DeskConfig
from desk.policy.limits import always_buy_limit, limit_price, size
from desk.policy.snapshot import Opportunity, make_snapshot

ARMS = tuple(a.value for a in FUNDED_ARMS)
FORECAST_ARMS = ("PRICE_ONLY", "CHALLENGER", "RESEARCH")


@dataclass(frozen=True)
class ResearchInputs:
    status: str = ResearchStatus.NOT_RUN.value   # COMPLETE, RESEARCH_LATE, SOURCE_UNAVAILABLE, NOT_RUN, ...
    g1: Decimal | None = None
    vetoes: tuple[str, ...] = ()                 # SCHEDULE_REVISED, TIMING_UNRESOLVED, INJECTION_SUSPECT
    evidence_ids: tuple[str, ...] = ()
    cost_usd: Decimal = Decimal("0")


def _flags(*groups) -> tuple[Flag, ...]:
    """Union of A0 Flag members, sorted by value (internal-only codes are dropped)."""
    out = set()
    for g in groups:
        for f in g or ():
            try:
                out.add(Flag(str(f)))
            except ValueError:
                continue
    return tuple(sorted(out, key=lambda f: f.value))


def _research_effective(res: ResearchInputs) -> tuple[Decimal | None, tuple, object | None]:
    """(g1 to use, flags, veto reason). RESEARCH_LATE / injection drop the feature; schedule vetoes block."""
    flags, g1 = [], res.g1
    if res.status != ResearchStatus.COMPLETE.value:
        g1 = None
        if res.status in (Flag.RESEARCH_LATE.value, Flag.SOURCE_UNAVAILABLE.value):
            flags.append(Flag(res.status))
    veto = None
    for v in res.vetoes:
        if v == Flag.INJECTION_SUSPECT.value:
            g1 = None
            flags.append(Flag.INJECTION_SUSPECT)
        elif v in R.VETO_REASON_MAP and veto is None:
            veto = R.VETO_REASON_MAP[v]
    return g1, tuple(flags), veto


def trade_intent(d: ArmDecision, opp: Opportunity, snap: DecisionSnapshot, run_id: str) -> TradeIntent | None:
    """The ENTRY intent an ArmDecision proposes (the replay engine builds its own; used by the CLI/tests)."""
    if d.action != Action.BUY or snap is None:
        return None
    legs = [lg.instrument_id for lg in snap.legs]
    return TradeIntent(intent_id=_intent_id(run_id, d.account_id, opp.event_id, opp.policy, legs, "ENTRY"),
                       account_id=d.account_id, snapshot_id=snap.snapshot_id, side=Side.BUY,
                       quantity=d.proposed_quantity, limit=d.limit, expires_at=opp.window.entry_deadline)


def _pass(policy, arm: str, reason, flags=(), v=None, limit=None, model_id=None) -> ArmDecision:
    return ArmDecision(account_id=account_id_for(policy, Arm(arm)), arm=Arm(arm), action=Action.PASS, v=v,
                       limit=limit, proposed_quantity=0, primary_reason=R.to_primary(reason), flags=_flags(flags),
                       model_id=model_id)


def decide(opp: Opportunity, bundle: dict[str, dict] | None, *, run_id: str, mode,
           research: ResearchInputs = ResearchInputs(), cash_avail: dict | Decimal | None = None,
           cfg: DeskConfig = DeskConfig(), check_label_cutoff: bool = True,
           preds: dict[str, PredictResult] | None = None,
           ) -> tuple[DecisionSnapshot | None, list[ArmDecision], dict[str, PredictResult]]:
    """Returns (snapshot or None, the five ArmDecisions, raw predictions incl. the PREMIUM_ONLY comparator).

    `preds` overrides the bundle (injected forecasts, e.g. WF-0). cash_avail None -> C_pos for every account.
    """
    def cash_for(acct):
        if isinstance(cash_avail, dict):
            return cash_avail.get(acct, cfg.position_cap_usd)
        return cfg.position_cap_usd if cash_avail is None else cash_avail

    pol = opp.policy
    sel = opp.selection
    if not opp.priced:
        return None, [_pass(pol, a, R.CASH_ACCOUNT if a == "CASH" else opp.reason) for a in ARMS], {}

    g1, rflags, veto = _research_effective(research)
    if preds is None:
        preds = {}
        if bundle is not None:
            preds = predict_all(bundle, sel.p0, opp.im0, opp.ratio, g1,
                                opp.window.t0 if check_label_cutoff else None)
    snap = None
    if opp.snapshot_allowed:
        forecasts, model_ids = {}, {}
        for arm in FORECAST_ARMS:
            pr = preds.get(arm)
            if pr is None:
                forecasts[arm] = R.INSUFFICIENT_SUPPORT.value
                continue
            forecasts[arm] = pr.value if pr.value is not None else R.to_primary(pr.reason or R.UNSUPPORTED).value
            model_ids[arm] = pr.model_id
        snap = make_snapshot(opp, run_id=run_id, mode=mode, research_status=research.status,
                             evidence_ids=research.evidence_ids, forecasts=forecasts, model_ids=model_ids)
    if opp.reason:   # EXCESS_SPREAD / NO_ADVANCE_SCHEDULE: priced for labels/diagnostics, never funded
        return snap, [_pass(pol, a, R.CASH_ACCOUNT if a == "CASH" else opp.reason) for a in ARMS], preds

    def propose(arm, L, value, model_id, extra_flags=()):
        acct = account_id_for(pol, Arm(arm))
        sz = size(L, sel.a0, cash_for(acct), cfg)
        if sz.reason:
            return _pass(pol, arm, sz.reason, tuple(extra_flags) + sz.flags, v=value, limit=L, model_id=model_id)
        return ArmDecision(account_id=acct, arm=Arm(arm), action=Action.BUY, v=value, limit=L,
                           proposed_quantity=sz.quantity, primary_reason=None,
                           flags=_flags(extra_flags, sz.flags), model_id=model_id)

    out: list[ArmDecision] = []
    for arm in ARMS:
        if arm == "CASH":
            out.append(_pass(pol, arm, R.CASH_ACCOUNT))
        elif arm == "ALWAYS_BUY":
            out.append(propose(arm, always_buy_limit(sel.a0, cfg), None, None))
        else:
            pr = preds.get(arm)
            extra = tuple(pr.flags) if pr else ()
            if arm == "RESEARCH":
                extra = extra + rflags
                if veto:
                    out.append(_pass(pol, arm, veto, extra, v=pr.value if pr else None,
                                     model_id=pr.model_id if pr else None))
                    continue
            if pr is None or pr.value is None:
                out.append(_pass(pol, arm, (pr.reason if pr else None) or R.INSUFFICIENT_SUPPORT, extra,
                                 model_id=pr.model_id if pr else None))
                continue
            out.append(propose(arm, limit_price(pr.value, sel.p0, cfg), pr.value, pr.model_id, extra))
    return snap, out, preds
