"""WF-0 (14.9): build_provider(...).plans() reproduces the fixture's OpportunityPlan and five ArmDecisions.

The fixture hand-specifies the model outputs (V) and hist_move; those are injected (a stub forecaster with the
fixture's V/model ids, a moves table whose mean is 0.09, research COMPLETE with cost 0.40). Everything else --
t0/u/refresh, contract selection (K=105 at 15:45, not the 15:30 benchmark K=100), A0/B0/P0/s0, IM0, ratio, L, q,
flags, reasons, account ids and the snapshot_id -- is computed by A5 from the fixture's quotes and spot.
"""
from dataclasses import replace
from datetime import timedelta
from decimal import Decimal as D

import pandas as pd
import pytest

from desk.contracts.canonical import snapshot_id_for, to_jsonable
from desk.contracts.enums import Action, Arm, Flag, Mode, Policy
from desk.contracts.fixture import load_fixture
from desk.contracts.protocols import DecisionProvider
from desk.models.pricing import PredictResult
from desk.policy.arms import ResearchInputs
from desk.policy.fixture_port import FixtureLake
from desk.policy.provider import build_provider


@pytest.fixture(scope="module")
def fx():
    return load_fixture("WF-0")


def _stub_forecaster(plan):
    snap = plan.snapshot
    v = {k: D(str(x)) for k, x in snap.forecasts.items()}   # codec leaves the untyped dict as strings
    mid = snap.model_ids

    def f(opp, research):
        return {
            "PRICE_ONLY": PredictResult("PRICE_ONLY", mid["PRICE_ONLY"], v["PRICE_ONLY"]),
            "CHALLENGER": PredictResult("CHALLENGER", mid["CHALLENGER"], v["CHALLENGER"]),
            # G1 unknown -> research prices with the challenger fallback (NO_FEATURE_SUPPORT)
            "RESEARCH": PredictResult("RESEARCH", mid["RESEARCH"], v["RESEARCH"], flags=(Flag.NO_FEATURE_SUPPORT,)),
        }
    return f


def _provider(fx, policies=None):
    exp = fx.plans[0]
    t0 = exp.t0
    moves = pd.DataFrame({"ticker": ["WFZ"] * 4, "release_date": pd.date_range("2024-10-25", periods=4, freq="91D"),
                          "move_abs": [0.09] * 4,
                          "available_at": [pd.Timestamp(t0) - pd.Timedelta(days=30 * (i + 1)) for i in range(4)]})
    research = lambda eid, pol, t: ResearchInputs(status="COMPLETE", evidence_ids=(), cost_usd=D("0.40"))
    p = build_provider(fx.config, run_id=fx.run_id, mode=Mode.FIXTURE, lake=FixtureLake(fx), moves=moves,
                       research=research, forecaster=_stub_forecaster(exp))
    return p


def test_provider_is_a_decision_provider(fx):
    p = _provider(fx)
    assert callable(getattr(p, "plans"))
    _: DecisionProvider = p


def test_wf0_plan_matches_fixture(fx):
    exp = fx.plans[0]
    plans = _provider(fx).plans(fx.events)
    assert [(x.event_id, x.policy) for x in plans] == [("WFZ-2025Q3", Policy.RUNUP), ("WFZ-2025Q3", Policy.THROUGH)]
    got = next(x for x in plans if x.policy == Policy.THROUGH)
    for f in ("run_id", "event_id", "issuer", "policy", "partition", "t0", "u", "schedule_refresh_at", "legs", "s0",
              "p0", "a0", "eligibility_reason", "skipped_strikes", "flags", "research_cost_usd", "schedule_revised"):
        assert getattr(got, f) == getattr(exp, f), f
    assert got.schedule_refresh_at == got.t0 - timedelta(seconds=60)
    # snapshot: every field, and the A0 snapshot_id itself
    assert to_jsonable(got.snapshot) == to_jsonable(exp.snapshot)
    assert got.snapshot.snapshot_id == exp.snapshot.snapshot_id == snapshot_id_for(got.snapshot)


def test_wf0_arm_decisions_match_fixture(fx):
    exp = {d.arm: d for d in fx.plans[0].arm_decisions}
    got = next(x for x in _provider(fx).plans(fx.events) if x.policy == Policy.THROUGH)
    gd = {d.arm: d for d in got.arm_decisions}
    assert list(gd) == [Arm.CASH, Arm.ALWAYS_BUY, Arm.PRICE_ONLY, Arm.CHALLENGER, Arm.RESEARCH]
    for arm, e in exp.items():
        # the fixture leaves ArmDecision.model_id unset (model ids live in snapshot.model_ids); A5 fills it
        assert replace(gd[arm], model_id=None) == e, arm
        assert gd[arm].model_id == (fx.plans[0].snapshot.model_ids.get(arm.value))
    assert gd[Arm.ALWAYS_BUY].limit == D("8.51") and gd[Arm.ALWAYS_BUY].proposed_quantity == 4
    assert gd[Arm.CASH].action == Action.PASS


def test_wf0_runup_plan_is_well_formed(fx):
    got = next(x for x in _provider(fx).plans(fx.events) if x.policy == Policy.RUNUP)
    # no WF-0 quotes on S-3: priced nowhere, every arm passes with the eligibility reason (CASH: CASH_ACCOUNT)
    assert got.legs is None and got.snapshot is None and got.eligibility_reason is not None
    assert {d.primary_reason for d in got.arm_decisions if d.arm != Arm.CASH} == {got.eligibility_reason}
    assert all(d.action == Action.PASS for d in got.arm_decisions)


def test_wf0_plans_roundtrip_canonical_json(fx):
    import json
    from desk.contracts.canonical import canonical_json
    from desk.contracts.codec import from_dict
    from desk.contracts.types import OpportunityPlan
    for p in _provider(fx).plans(fx.events):
        assert canonical_json(from_dict(OpportunityPlan, json.loads(canonical_json(p)))) == canonical_json(p)
