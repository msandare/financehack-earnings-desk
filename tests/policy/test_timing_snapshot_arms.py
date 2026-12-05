"""Timing windows (3.3/3.6), eligibility, snapshot determinism (5.2), five arms and intents (7.4-7.7)."""
from dataclasses import replace
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal as D

import pandas as pd
import pytest

from desk.models.pricing import TrainingRow, fit_all
from desk.policy import reasons as R
from desk.contracts.enums import Action, Side
from desk.policy.arms import ARMS, ResearchInputs, decide, trade_intent
from desk.policy.snapshot import build_opportunity, planned_event_from_row, snapshot_hash_ok
from desk.policy.timing import et_instant, policy_window, timing_eligibility
from tests.policy.fakes import FakeLake, leg_row

EXP = date(2025, 10, 31)


def ev(**kw):
    e = dict(event_id="NXPI-2025Q3", ticker="NXPI", release_date=date(2025, 10, 27), planned_class="AMC",
             timing_class="CONFIRMED", S=date(2025, 10, 27), N=date(2025, 10, 28), S_minus_3=date(2025, 10, 22),
             partition="train")
    e.update(kw)
    return planned_event_from_row(e)


def mk_lake(cb=5.0, ca=5.2, pb=4.9, pa=5.1, spot="226.10"):
    ch = pd.DataFrame([leg_row(1, "C", 225, EXP, cb, ca), leg_row(2, "P", 225, EXP, pb, pa),
                       leg_row(3, "C", 230, EXP, 3.0, 3.2), leg_row(4, "P", 230, EXP, 7.9, 8.1)])
    return FakeLake({"NXPI": ch}, {"NXPI": spot})


MOVES = pd.DataFrame({"ticker": ["NXPI"] * 10,
                      "release_date": pd.date_range("2023-04-01", periods=10, freq="91D"),
                      "move_abs": [0.05, 0.03, 0.07, 0.02, 0.04, 0.06, 0.05, 0.08, 0.01, 0.09]})
MOVES["available_at"] = pd.to_datetime(MOVES["release_date"], utc=True) + pd.Timedelta(hours=44)


def bundle(n=12, policy="THROUGH"):
    r = [TrainingRow(f"E{i:02d}", policy, D("0.9") + D("0.02") * i, D("10"), D("0.04"), D("0.6") + D("0.1") * i,
                     None, f"L{i}", datetime(2025, 1, 2, tzinfo=timezone.utc) + timedelta(days=i)) for i in range(n)]
    return fit_all(r, policy)


# ---------------------------------------------------------------- timing

def test_through_window_utc_instants_dst():
    w = policy_window("THROUGH", date(2025, 10, 27), date(2025, 10, 28), None)
    assert w.t0 == datetime(2025, 10, 27, 19, 45, tzinfo=timezone.utc)     # EDT
    assert w.u == datetime(2025, 10, 28, 14, 0, tzinfo=timezone.utc)
    assert w.entry_deadline == w.t0 + timedelta(seconds=120)
    w2 = policy_window("THROUGH", date(2026, 11, 2), date(2026, 11, 3), None)  # after DST ends Nov 1 2026
    assert w2.t0 == datetime(2026, 11, 2, 20, 45, tzinfo=timezone.utc)


def test_runup_window():
    w = policy_window("RUNUP", date(2025, 10, 27), date(2025, 10, 28), date(2025, 10, 22))
    assert w.t0 == et_instant(date(2025, 10, 22), "15:45") and w.u == et_instant(date(2025, 10, 27), "15:45")
    assert w.reason is None


def test_early_close_session_unsupported():
    # RUNUP window S-3..S touching Nov 27 2026 early close; THROUGH with S = early close
    w = policy_window("RUNUP", date(2026, 12, 1), date(2026, 12, 2), date(2026, 11, 25))
    assert w.reason == R.SESSION_UNSUPPORTED
    assert policy_window("THROUGH", date(2026, 11, 27), date(2026, 11, 30), None).reason == R.SESSION_UNSUPPORTED
    # N early close is allowed
    assert policy_window("THROUGH", date(2026, 11, 25), date(2026, 11, 27), None).reason is None


def test_timing_eligibility():
    assert timing_eligibility("AMC", "CONFIRMED") == (None, ())
    assert timing_eligibility("BMO", "INFERRED") == (None, (R.INFERRED_TIMING,))
    assert timing_eligibility("AMC", "UNCONFIRMED")[0] == R.NO_ADVANCE_SCHEDULE
    assert timing_eligibility("INTRADAY", "CONFIRMED")[0] == R.SESSION_UNSUPPORTED


# ---------------------------------------------------------------- snapshot

def test_hist_move_k8_strictly_before_t0():
    opp = build_opportunity(ev(), "THROUGH", mk_lake(), MOVES)
    assert opp.hist_n == 8
    used = MOVES.sort_values("release_date", ascending=False).head(8)["move_abs"]
    assert opp.hist_move == (sum(D(repr(float(x))) for x in used) / 8).quantize(D("1e-12"))
    assert opp.ratio == opp.hist_move / opp.im0 and opp.im0 == opp.selection.p0 / opp.selection.spot.mid
    # a move becoming available exactly at t0 is NOT used
    t0 = opp.window.t0
    m2 = pd.concat([MOVES, pd.DataFrame({"ticker": ["NXPI"], "release_date": [pd.Timestamp("2025-10-20")],
                                         "move_abs": [0.5], "available_at": [pd.Timestamp(t0)]})])
    assert build_opportunity(ev(), "THROUGH", mk_lake(), m2).hist_move == opp.hist_move


def test_hist_move_min_4():
    opp = build_opportunity(ev(), "THROUGH", mk_lake(), MOVES.head(3))
    assert opp.hist_move is None and opp.ratio is None
    _, arms, _ = decide(opp, bundle(), run_id="r", mode="FIXTURE")
    assert R.NO_FEATURE_SUPPORT in {a.arm: a for a in arms}["CHALLENGER"].flags   # challenger falls back to V_base


def test_snapshot_deterministic_and_hash_verifies():
    b = bundle()
    s1, _, _ = decide(build_opportunity(ev(), "THROUGH", mk_lake(), MOVES), b, run_id="r", mode="FIXTURE")
    s2, _, _ = decide(build_opportunity(ev(), "THROUGH", mk_lake(), MOVES), b, run_id="r", mode="FIXTURE")
    assert s1.snapshot_id == s2.snapshot_id and snapshot_hash_ok(s1)
    assert s1.p0 == (s1.a0 + s1.b0) / 2 and s1.a0 == D("10.3") and s1.b0 == D("9.9")
    s3, _, _ = decide(build_opportunity(ev(), "THROUGH", mk_lake(cb=5.01), MOVES), b, run_id="r", mode="FIXTURE")
    assert s3.snapshot_id != s1.snapshot_id
    assert not snapshot_hash_ok(replace(s1, a0=D("10.4")))


# ---------------------------------------------------------------- arms

def _by_arm(arms):
    return {a.arm.value: a for a in arms}


def test_five_arms_and_intents():
    opp = build_opportunity(ev(), "THROUGH", mk_lake(), MOVES)
    snap, arms, preds = decide(opp, bundle(), run_id="r", mode="FIXTURE")
    a = _by_arm(arms)
    assert list(a) == list(ARMS)
    assert all(x.account_id == f"THROUGH:{k}" for k, x in a.items())
    assert a["CASH"].primary_reason == R.CASH_ACCOUNT and a["CASH"].action == Action.PASS
    ab = a["ALWAYS_BUY"]
    assert ab.limit == D("10.50") and ab.proposed_quantity == 3 and ab.action == Action.BUY   # 10.3*1.02=10.506
    assert trade_intent(ab, opp, snap, "r").limit == D("10.50")
    for arm in ("PRICE_ONLY", "CHALLENGER", "RESEARCH"):
        x = a[arm]
        assert x.v is not None and snap.forecasts[arm] == x.v and snap.model_ids[arm] == x.model_id
        h = max(D(5), D("0.03") * 100 * snap.p0)
        assert x.limit == ((x.v - (D("2.80") + h) / 100) / D("0.01")).to_integral_value(rounding="ROUND_FLOOR") * D("0.01")
    pi = trade_intent(a["PRICE_ONLY"], opp, snap, "r")
    if pi is not None:
        assert pi.side == Side.BUY and pi.snapshot_id == snap.snapshot_id and pi.expires_at == opp.window.entry_deadline
    assert "PREMIUM_ONLY" in preds and "PREMIUM_ONLY" not in snap.forecasts


def test_unsupported_models_pass():
    opp = build_opportunity(ev(), "THROUGH", mk_lake(), MOVES)
    _, arms, _ = decide(opp, bundle(n=5), run_id="r", mode="FIXTURE")
    a = _by_arm(arms)
    assert a["PRICE_ONLY"].primary_reason == R.INSUFFICIENT_SUPPORT and a["PRICE_ONLY"].action == Action.PASS
    assert a["CHALLENGER"].primary_reason == R.INSUFFICIENT_SUPPORT and R.NO_FEATURE_SUPPORT in a["CHALLENGER"].flags
    assert a["ALWAYS_BUY"].action == Action.BUY
    _, arms, _ = decide(opp, None, run_id="r", mode="FIXTURE")
    assert _by_arm(arms)["RESEARCH"].primary_reason == R.INSUFFICIENT_SUPPORT


def test_excess_spread_priced_but_not_funded():
    opp = build_opportunity(ev(), "THROUGH", mk_lake(cb=4.6, ca=5.4, pb=4.6, pa=5.4), MOVES)
    assert opp.reason == R.EXCESS_SPREAD and opp.priced
    snap, arms, _ = decide(opp, bundle(), run_id="r", mode="FIXTURE")
    assert snap is not None
    assert all(x.action == Action.PASS for x in arms)
    assert all(x.primary_reason in (R.EXCESS_SPREAD, R.CASH_ACCOUNT) for x in arms)


def test_ineligible_event_all_arms_pass():
    opp = build_opportunity(ev(timing_class="UNCONFIRMED"), "THROUGH", mk_lake(), MOVES)
    assert opp.priced                     # still priced, so A9 can label Train/Validation events
    snap, arms, _ = decide(opp, bundle(), run_id="r", mode="FIXTURE")
    assert snap is None
    assert {x.primary_reason for x in arms} == {R.NO_ADVANCE_SCHEDULE, R.CASH_ACCOUNT}


def test_research_vetoes_and_late():
    opp = build_opportunity(ev(), "THROUGH", mk_lake(), MOVES)
    _, arms, _ = decide(opp, bundle(), run_id="r", mode="FIXTURE",
                        research=ResearchInputs("COMPLETE", D("0.05"), ("SCHEDULE_REVISED",)))
    a = _by_arm(arms)
    assert a["RESEARCH"].primary_reason == R.VETO_SCHEDULE_REVISED and a["RESEARCH"].action == Action.PASS
    assert a["CHALLENGER"].primary_reason != R.VETO_SCHEDULE_REVISED
    _, arms, _ = decide(opp, bundle(), run_id="r", mode="FIXTURE",
                        research=ResearchInputs("RESEARCH_LATE", D("0.05")))
    a = _by_arm(arms)
    assert a["RESEARCH"].v == a["CHALLENGER"].v and R.RESEARCH_LATE in a["RESEARCH"].flags


def test_cash_limits_quantity_per_account():
    opp = build_opportunity(ev(), "THROUGH", mk_lake(), MOVES)
    _, arms, _ = decide(opp, bundle(), run_id="r", mode="FIXTURE", cash_avail={"THROUGH:ALWAYS_BUY": D("1000")})
    assert _by_arm(arms)["ALWAYS_BUY"].primary_reason == R.UNAFFORDABLE


def test_intent_ids_distinct_per_account_and_stable():
    opp = build_opportunity(ev(), "THROUGH", mk_lake(), MOVES)
    s1, a1, _ = decide(opp, bundle(), run_id="r", mode="FIXTURE")
    s2, a2, _ = decide(opp, bundle(), run_id="r", mode="FIXTURE")
    ids1 = [trade_intent(x, opp, s1, "r").intent_id for x in a1 if x.action == Action.BUY]
    ids2 = [trade_intent(x, opp, s2, "r").intent_id for x in a2 if x.action == Action.BUY]
    assert ids1 == ids2 and len(set(ids1)) == len(ids1) and ids1
