"""A5 factory: build_provider(cfg, *, run_id, mode) -> DecisionProvider (AGENTS.md "Factories Workstream A must
expose"). `.plans(events)` returns one OpportunityPlan per (PlannedEvent, policy) for both policies, each with the
five funded ArmDecisions (CASH, ALWAYS_BUY, PRICE_ONLY, CHALLENGER, RESEARCH). Plans are produced for every
partition passed in (Train/Validation plans carry legs/p0/s0/u for A9's labels).

Inputs (decision side only, all <= t0): quotes/spot via the A2 lake (desk.lake) or a FixtureLake, resolved
reaction moves ($LAKE_ROOT/calendar/resolved_moves.parquet), A3 research features, A4 frozen (or point-in-time)
model artifacts. Pricing/sizing via desk.contracts.money; ids via desk.contracts.canonical.
Must not import desk.execution or desk.evaluation.
"""
from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import timedelta
from decimal import Decimal
from typing import Callable, Sequence

import pandas as pd

from desk.contracts.canonical import to_jsonable
from desk.contracts.enums import Mode, Partition, Policy
from desk.contracts.types import OpportunityPlan, PlannedEvent
from desk.models.pricing import PredictResult
from desk.policy.arms import ResearchInputs, decide
from desk.policy.config import DeskConfig, from_contract_config, lake_root
from desk.policy.event_ids import aliases
from desk.policy.snapshot import POLICIES, Opportunity, build_opportunity, load_moves

log = logging.getLogger(__name__)

# forecaster(opportunity, research) -> {arm: PredictResult} (PRICE_ONLY, CHALLENGER, RESEARCH [, PREMIUM_ONLY])
Forecaster = Callable[[Opportunity, ResearchInputs], dict]
# research_source(event_id, policy, t0) -> ResearchInputs
ResearchSource = Callable[..., ResearchInputs]


def _tuple(v) -> tuple[str, ...]:
    if v is None:
        return ()
    if isinstance(v, str):
        return tuple(x.strip() for x in v.replace(";", ",").split(",") if x.strip())
    try:
        return tuple(str(x) for x in v)
    except TypeError:
        return ()


class LakeResearch:
    """A3 research rows ($LAKE_ROOT/research/features.parquet, jobs.parquet) -> ResearchInputs (new or legacy ids)."""

    def __init__(self, features: pd.DataFrame | None = None, jobs: pd.DataFrame | None = None):
        root = lake_root() / "research"
        if features is None and (root / "features.parquet").exists():
            features = pd.read_parquet(root / "features.parquet")
        if jobs is None and (root / "jobs.parquet").exists():
            jobs = pd.read_parquet(root / "jobs.parquet")
        self.features, self.jobs = features, jobs

    def _rows(self, df, event_id, policy):
        if df is None or len(df) == 0:
            return df
        ids = aliases(event_id)
        m = df["event_id"].isin(ids)
        if "legacy_event_id" in df.columns:
            m = m | df["legacy_event_id"].isin(ids)
        r = df[m]
        if "policy" in r.columns:
            r = r[r["policy"] == str(policy)]
        return r

    def __call__(self, event_id: str, policy, t0) -> ResearchInputs:
        from desk.models.features import g1_from_frame
        r = self._rows(self.features, event_id, policy)
        if r is None or len(r) == 0:
            return ResearchInputs()
        row = r.iloc[-1].to_dict()
        g1 = g1_from_frame(r.assign(event_id=event_id), event_id, t0, str(policy))
        cost = Decimal("0")
        j = self._rows(self.jobs, event_id, policy)
        if j is not None and len(j) and "cost_usd" in j.columns:
            cost = sum((Decimal(repr(float(x))) for x in j["cost_usd"].fillna(0)), Decimal("0"))
        return ResearchInputs(status=str(row.get("research_status") or "COMPLETE"), g1=g1,
                              vetoes=_tuple(row.get("veto_codes")), evidence_ids=tuple(sorted(_tuple(row.get("evidence_ids")))),
                              cost_usd=cost)


class ModelForecaster:
    """A4 artifacts: 'frozen' -> FROZEN_<policy>.json; 'pit' -> refit on released Train labels available strictly
    before t0 (decisions inside Train); 'auto' -> pit for Train, frozen otherwise; 'none' -> no models."""

    def __init__(self, how: str = "auto", cfg: DeskConfig = DeskConfig()):
        self.how, self.cfg = how, cfg
        self._frozen: dict = {}
        self.notes: dict = {}

    def bundle(self, opp: Opportunity):
        from desk.models.pricing import fit_all
        from desk.models.train import load_frozen, load_training_rows
        how = self.how
        if how == "none":
            return None, "models disabled"
        if how == "auto":
            how = "pit" if opp.partition == Partition.TRAIN else "frozen"
        if how == "frozen":
            if opp.policy not in self._frozen:
                self._frozen[opp.policy] = load_frozen(opp.policy.value)
            b = self._frozen[opp.policy]
            return b, ("frozen artifacts" if b else "no FROZEN_<policy>.json; run python -m desk.models train")
        try:
            rows, audit = load_training_rows(opp.policy.value, opp.window.t0, max_spread=self.cfg.funded_max_spread)
        except (FileNotFoundError, RuntimeError, SystemExit) as e:
            return None, f"pit: no training labels ({e})"
        return fit_all(rows, opp.policy.value, self.cfg), f"pit refit on {len(rows)} labels before t0; audit={audit}"

    def __call__(self, opp: Opportunity, research: ResearchInputs) -> dict | None:
        from desk.models.pricing import predict_all
        from desk.policy.arms import _research_effective
        b, note = self.bundle(opp)
        self.notes[(opp.event_id, opp.policy)] = note
        if b is None or not opp.priced:
            return {}
        g1, _, _ = _research_effective(research)
        return predict_all(b, opp.selection.p0, opp.im0, opp.ratio, g1, opp.window.t0)


@dataclass
class Decision:
    """Full decision-side record of one (event, policy) (plan + the internals the CLI prints)."""
    plan: OpportunityPlan
    opportunity: Opportunity
    predictions: dict = field(default_factory=dict)
    research: ResearchInputs = field(default_factory=ResearchInputs)


class PolicyProvider:
    def __init__(self, cfg: DeskConfig, *, run_id: str, mode: Mode, lake, moves: pd.DataFrame | None,
                 research: ResearchSource, forecaster: Forecaster, policies: Sequence[Policy] = POLICIES):
        self.cfg, self.run_id, self.mode, self.lake = cfg, run_id, Mode(mode), lake
        self.moves, self.research, self.forecaster, self.policies = moves, research, forecaster, tuple(policies)

    def decide(self, ev: PlannedEvent, policy) -> Decision:
        policy = Policy(policy)
        opp = build_opportunity(ev, policy, self.lake, self.moves, self.cfg)
        res = self.research(ev.event_id, policy, opp.window.t0) if opp.priced else ResearchInputs()
        preds = self.forecaster(opp, res) if opp.priced else {}
        snap, arms, preds = decide(opp, None, run_id=self.run_id, mode=self.mode, research=res, cfg=self.cfg,
                                   preds=preds or {})
        sel = opp.selection
        priced = opp.priced
        skipped = tuple(f"{to_jsonable(k.strike)}:{k.reason}" + (f":{k.detail}" if k.detail else "")
                        for k in (sel.skipped if sel else ()))
        plan = OpportunityPlan(
            run_id=self.run_id, event_id=ev.event_id, issuer=ev.issuer, policy=policy, partition=opp.partition,
            release_date=ev.release_date,
            t0=opp.window.t0, u=opp.window.u,
            schedule_refresh_at=opp.window.t0 - timedelta(seconds=self.cfg.schedule_refresh_before_t0_s),
            legs=sel.legs if priced else None, s0=sel.s0 if priced else None, p0=sel.p0 if priced else None,
            a0=sel.a0 if priced else None, snapshot=snap, arm_decisions=tuple(arms),
            eligibility_reason=opp.reason, skipped_strikes=skipped, flags=tuple(opp.flags),
            research_cost_usd=res.cost_usd,
            schedule_revised=any(v in ("SCHEDULE_REVISED", "VETO_SCHEDULE_REVISED") for v in res.vetoes))
        return Decision(plan, opp, preds, res)

    def plans(self, events: Sequence[PlannedEvent]) -> list[OpportunityPlan]:
        out = []
        for ev in events:
            for pol in self.policies:
                out.append(self.decide(ev, pol).plan)
        return out


def build_provider(cfg, *, run_id: str, mode, lake=None, moves: pd.DataFrame | None = None,
                   research: ResearchSource | None = None, forecaster: Forecaster | None = None,
                   models: str = "auto") -> PolicyProvider:
    """Factory used by `desk replay --mode historical` (AGENTS.md).

    cfg: A0 Config (desk.contracts.config.load_config()) or a DeskConfig. Defaults: the A2 lake (desk.lake),
    resolved moves and A3 research from $LAKE_ROOT, A4 models (`models`: auto|frozen|pit|none).
    Tests inject `lake` (e.g. desk.policy.fixture_port.FixtureLake), `moves`, `research`, `forecaster`.
    """
    dcfg = cfg if isinstance(cfg, DeskConfig) else from_contract_config(cfg)
    if lake is None:
        from desk.policy.lake_port import get_lake
        lake = get_lake()
    if moves is None:
        moves = load_moves()
    return PolicyProvider(dcfg, run_id=run_id, mode=Mode(mode), lake=lake, moves=moves,
                          research=research or LakeResearch(), forecaster=forecaster or ModelForecaster(models, dcfg))
