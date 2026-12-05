"""Builds fixtures/wf0/wf0.json and fixtures/golden/gf{1,2,3}.json (A0).

Inputs are constructed from contract dataclasses; every EXPECTED value below is a hand-computed literal
(section 10.6, 14.9), never produced by implementation code. Run: uv run python fixtures/build_fixtures.py
"""
from __future__ import annotations

import json
import sys
from dataclasses import replace
from datetime import date
from decimal import Decimal as D
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from desk.contracts.canonical import snapshot_id_for, to_jsonable  # noqa: E402
from desk.contracts.clock import et  # noqa: E402
from desk.contracts.enums import (  # noqa: E402
    Action, Arm, Contamination, Flag, ForecastSource, ForecastStatus, LegQuoteStatus, Mode, Partition, Policy,
    PrimaryReason, ReleaseClass, ResearchStatus, TimingClass,
)
from desk.contracts.types import (  # noqa: E402
    ActualRelease, ArmDecision, DecisionSnapshot, Leg, LegQuote, MoveForecast, OpportunityPlan, PlannedEvent,
    account_id_for,
)

OK = LegQuoteStatus.OK


def leg(sym: str, iid: int, right: str, strike: str, exp: date) -> Leg:
    return Leg(raw_symbol=sym, instrument_id=iid, right=right, strike=D(strike), expiration=exp, multiplier=100)


def lq(l: Leg, k, bid: str, ask: str, bs: int, as_: int, status=OK) -> LegQuote:
    return LegQuote(instrument_id=l.instrument_id, frame_end=k, bid=D(bid), ask=D(ask), bid_size=bs, ask_size=as_,
                    record_ts=k, status=status)


def snapshot(run_id, event_id, policy, t0, legs, spot, a0, b0, forecasts, model_ids, hist=None,
             research_status=ResearchStatus.COMPLETE, timing=TimingClass.CONFIRMED) -> DecisionSnapshot:
    p0 = (a0 + b0) / 2
    im0 = p0 / spot
    ratio = (hist / im0) if hist is not None else None
    s = DecisionSnapshot(snapshot_id="", run_id=run_id, mode=Mode.FIXTURE, event_id=event_id, policy=policy, t0=t0,
                         legs=legs, spot_mid=spot, a0=a0, b0=b0, p0=p0, im0=im0, hist_move=hist, ratio=ratio,
                         timing_class=timing, research_status=research_status.value, evidence_ids=(),
                         forecasts=forecasts, model_ids=model_ids)
    return replace(s, snapshot_id=snapshot_id_for(s))


def ad(policy, arm, action, v, limit, q, reason=None, flags=()) -> ArmDecision:
    return ArmDecision(account_id=account_id_for(policy, arm), arm=arm, action=action,
                       v=None if v is None else D(v), limit=None if limit is None else D(limit),
                       proposed_quantity=q, primary_reason=reason, flags=tuple(flags))


def dump(obj: dict, path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(to_jsonable(obj), indent=1, sort_keys=True, ensure_ascii=False) + "\n")


# =========================================================================== WF-0
def build_wf0() -> dict:
    run_id = "fixture-wf0"
    S, N = date(2025, 10, 27), date(2025, 10, 28)   # Monday / Tuesday, EDT (UTC-4)
    exp = date(2025, 10, 31)
    c105 = leg("WFZ   251031C00105000", 9001, "C", "105", exp)
    p105 = leg("WFZ   251031P00105000", 9002, "P", "105", exp)
    c100 = leg("WFZ   251031C00100000", 9003, "C", "100", exp)
    p100 = leg("WFZ   251031P00100000", 9004, "P", "100", exp)
    t_r, t_f, refresh, t0 = et(S, "09:30"), et(S, "15:30"), et(S, "15:44"), et(S, "15:45")
    k46, k47, k48 = et(S, "15:46"), et(S, "15:47"), et(S, "15:48")
    u, x1, x2 = et(N, "10:00"), et(N, "10:01"), et(N, "10:02")

    event = PlannedEvent(event_id="WFZ-2025Q3", issuer="WFZ", fiscal_period="Q3 2025", release_date=S,
                         planned_class=ReleaseClass.AMC, planned_s=S, planned_n=N,
                         timing_class=TimingClass.CONFIRMED, notice_id="src-wfz-notice-2025q3",
                         notice_available_at=et(date(2025, 10, 6), "08:00"), partition=Partition.FIXTURE,
                         runup_s_minus_3=date(2025, 10, 22), session_flags=(Flag.SYNTHETIC,))
    actual = ActualRelease(event_id="WFZ-2025Q3", actual_r=et(S, "16:10"), actual_class=ReleaseClass.AMC,
                           actual_n=N)
    quotes = [
        # benchmark legs at t_f (15:30): spot mid 102.40 -> nearest strike 100
        lq(c100, t_f, "4.40", "4.60", 20, 20), lq(p100, t_f, "1.90", "2.00", 20, 20),
        # execution legs; t0 frame (15:45): spot mid 102.60 -> nearest strike 105
        lq(c105, t0, "2.95", "3.10", 20, 20), lq(p105, t0, "5.05", "5.25", 20, 20),
        lq(c105, k46, "3.00", "3.15", 10, 10), lq(p105, k46, "5.05", "5.25", 8, 8),    # A = 8.40
        lq(c105, k47, "2.90", "3.05", 6, 6), lq(p105, k47, "5.10", "5.25", 5, 5),      # A = 8.30 (deadline frame)
        lq(c105, k48, "2.90", "3.00", 10, 10), lq(p105, k48, "5.10", "5.20", 10, 10),  # A = 8.20, outside window
        lq(c105, x1, "6.00", "6.20", 3, 3), lq(p105, x1, "3.10", "3.30", 10, 10),     # B = 9.10, bid size 3
        lq(c105, x2, "5.90", "6.10", 5, 5), lq(p105, x2, "3.10", "3.30", 10, 10),     # B = 9.00
    ]
    pol = Policy.THROUGH
    snap = snapshot(run_id, "WFZ-2025Q3", pol, t0, (c105, p105), D("102.60"), D("8.35"), D("8.00"),
                    forecasts={"PRICE_ONLY": D("8.50"), "CHALLENGER": D("8.60"), "RESEARCH": D("8.60")},
                    model_ids={"PRICE_ONLY": "m-price-only-wf0", "CHALLENGER": "m-challenger-wf0",
                               "RESEARCH": "m-challenger-wf0"},
                    hist=D("0.09"))
    decisions = (
        ad(pol, Arm.CASH, Action.PASS, None, None, 0, PrimaryReason.CASH_ACCOUNT),
        # ALWAYS_BUY: L = floor(8.35 * 1.02 = 8.517) = 8.51; unit 852.40; q = min(5, max(1, 4)) = 4
        ad(pol, Arm.ALWAYS_BUY, Action.BUY, None, "8.51", 4),
        # PRICE_ONLY: H = max(5, 0.03*100*8.175 = 24.525); L = floor(8.50 - 27.325/100) = 8.22; q = 4
        ad(pol, Arm.PRICE_ONLY, Action.BUY, "8.50", "8.22", 4, flags=(Flag.ASK_ABOVE_LIMIT_AT_T0,)),
        # CHALLENGER: L = floor(8.60 - 0.27325) = 8.32; unit 833.40; q = 4
        ad(pol, Arm.CHALLENGER, Action.BUY, "8.60", "8.32", 4, flags=(Flag.ASK_ABOVE_LIMIT_AT_T0,)),
        ad(pol, Arm.RESEARCH, Action.BUY, "8.60", "8.32", 4,
           flags=(Flag.ASK_ABOVE_LIMIT_AT_T0, Flag.NO_FEATURE_SUPPORT)),
    )
    plan = OpportunityPlan(run_id=run_id, event_id="WFZ-2025Q3", issuer="WFZ", policy=pol,
                           partition=Partition.FIXTURE, t0=t0, u=u, schedule_refresh_at=refresh,
                           legs=(c105, p105), s0=D("0.35") / D("8.175"), p0=D("8.175"), a0=D("8.35"),
                           snapshot=snap, arm_decisions=decisions, flags=(Flag.SYNTHETIC,),
                           research_cost_usd=D("0.40"))

    def mf(src, q, fid, cost):
        return MoveForecast(forecast_id=fid, event_id="WFZ-2025Q3", source=src, issued_at=t_f,
                            quantiles={k: D(v) for k, v in q.items()}, p_exceed=None,
                            im_f=D("6.45") / D("102.40"), evidence_ids=(), model_id="fixture",
                            prompt_hash="fixture", contamination=Contamination.NONE, cost_usd=D(cost),
                            status=ForecastStatus.OK)
    forecasts = [
        mf(ForecastSource.AGENT, {"0.10": "0.01", "0.25": "0.025", "0.50": "0.045", "0.75": "0.07", "0.90": "0.095"},
           "fc-wf0-agent", "0.05"),
        mf(ForecastSource.HIST_BASELINE,
           {"0.10": "0.008", "0.25": "0.02", "0.50": "0.04", "0.75": "0.065", "0.90": "0.09"}, "fc-wf0-hist", "0"),
    ]

    def acct(journal, cash, realized, reason, troi, eroi, flags=()):
        return {"journal": journal, "final_cash_cents": cash, "final_reserved_cents": 0,
                "realized_pnl_cents": realized, "primary_reason": reason, "flags": list(flags),
                "trading_roi_pct": troi, "economic_roi_pct": eroi, "nav_complete": True}

    # OPEN_ACCOUNT ts rule: midnight UTC of the earliest plan t0's UTC date
    open_ = {"kind": "OPEN_ACCOUNT", "ts": "2025-10-27T00:00:00.000000Z", "cash_delta_cents": 5_000_000,
             "reserved_delta_cents": 0, "quantity": 0, "price": None, "fee_cents": 0, "cash_after": 5_000_000,
             "reserved_after": 0}

    def j(kind, ts, cash, res, q, cash_after, res_after, price=None, fee=0):
        return {"kind": kind, "ts": ts, "cash_delta_cents": cash, "reserved_delta_cents": res, "quantity": q,
                "price": price, "fee_cents": fee, "cash_after": cash_after, "reserved_after": res_after}

    fill_journal = lambda reserve, fill_ts, a, cost, release: [  # noqa: E731
        open_,
        j("RESERVE", t0, 0, reserve, 4, 5_000_000, reserve),
        j("ENTRY_FILL", fill_ts, -cost, -cost, 4, 5_000_000 - cost, reserve - cost, a, 560),
        j("RELEASE", fill_ts, 0, -release, 0, 5_000_000 - cost, 0),
        j("EXIT_RESERVE", u, 0, 0, 4, 5_000_000 - cost, 0),
        j("EXIT_FILL", x1, 272_580, 0, 3, 5_000_000 - cost + 272_580, 0, "9.10", 420),
        j("EXIT_FILL", x2, 89_860, 0, 1, 5_000_000 - cost + 362_440, 0, "9.00", 140),
    ]
    expected = {
        "accounts": {
            "THROUGH:CASH": acct([open_], 5_000_000, 0, "CASH_ACCOUNT", "0", "0"),
            # entry 15:46 at 8.40: cost 4*840 + 4*1.40 = 3365.60; release 3409.60 - 3365.60 = 44.00
            "THROUGH:ALWAYS_BUY": acct(fill_journal(340_960, k46, "8.40", 336_560, 4_400), 5_025_880, 25_880,
                                       "FILLED_CLOSED", "0.5176", "0.5176"),
            # no frame in (15:45, 15:47] with A <= 8.22; 15:48 (A = 8.20) is outside the window
            "THROUGH:PRICE_ONLY": acct([open_, j("RESERVE", t0, 0, 329_360, 4, 5_000_000, 329_360),
                                        j("RELEASE", k47, 0, -329_360, 0, 5_000_000, 0)],
                                       5_000_000, 0, "LIMIT_EXPIRED", "0", "0",
                                       flags=["ASK_ABOVE_LIMIT_AT_T0"]),
            # entry at the deadline frame 15:47 at 8.30: cost 3325.60; release 3333.60 - 3325.60 = 8.00
            "THROUGH:CHALLENGER": acct(fill_journal(333_360, k47, "8.30", 332_560, 800), 5_029_880, 29_880,
                                       "FILLED_CLOSED", "0.5976", "0.5976", flags=["ASK_ABOVE_LIMIT_AT_T0"]),
            "THROUGH:RESEARCH": acct(fill_journal(333_360, k47, "8.30", 332_560, 800), 5_029_880, 29_880,
                                     "FILLED_CLOSED", "0.5976", "0.5968",
                                     flags=["ASK_ABOVE_LIMIT_AT_T0", "NO_FEATURE_SUPPORT"]),
        },
        "exit_fills": {"frames": [x1, x2], "quantities": [3, 1], "prices": ["9.10", "9.00"]},
        "realized_split_cents": {"THROUGH:CHALLENGER": [23_160, 6_720], "THROUGH:ALWAYS_BUY": [20_160, 5_720]},
        "labels": [{"event_id": "WFZ-2025Q3", "policy": "THROUGH", "b_exit": "9.10", "exit_frame_end": x1,
                    "y": "1.1131498471", "y_available_at": x1, "m": "0.06",
                    "m_available_at": et(N, "16:00"), "p0": "8.175"}],
        "r_pkg": {"THROUGH:CHALLENGER": "0.0928554246", "THROUGH:ALWAYS_BUY": "0.0798668885"},
        "incremental_roi_pp": {"CHALLENGER_minus_PRICE_ONLY": "0.5976", "RESEARCH_minus_CHALLENGER": "-0.0008"},
        "wis": {"AGENT": "0.0109", "HIST_BASELINE": "0.01178", "paired_diff": "-0.00088"},
        "im_f": "0.06298828125",
        "funnel_through": {"expected_releases": 1, "schedule_recovered": 1, "timing_confirmed_or_inferred": 1,
                           "session_supported": 1, "definitions_standard": 1, "matched_t0_frame": 1,
                           "spread_ok": 1, "affordable": 1, "model_supported": 1},
        "benchmark_strike": "100", "execution_strike": "105",
        "timestamps": {"t_r": t_r, "t_f": t_f, "schedule_refresh": refresh, "t0": t0, "entry_deadline": k47,
                       "u": u, "y_available_at": x1, "m_available_at": et(N, "16:00")},
    }
    return {
        "fixture_id": "WF-0", "synthetic": True, "run_id": run_id, "mode": "FIXTURE",
        "config_overrides": {},
        "events": [event], "actual_releases": [actual],
        "notice": {"notice_id": "src-wfz-notice-2025q3", "issuer": "WFZ",
                   "available_at": et(date(2025, 10, 6), "08:00"), "planned_class": "AMC",
                   "text": "WFZ will report third-quarter 2025 results after the close of normal trading on "
                           "Monday, October 27, 2025.", "synthetic": True},
        "spot": [{"issuer": "WFZ", "ts": t_f, "mid": "102.40"}, {"issuer": "WFZ", "ts": t0, "mid": "102.60"}],
        "legs": {"execution": [c105, p105], "benchmark": [c100, p100]},
        "leg_quotes": quotes,
        "daily_closes": [{"issuer": "WFZ", "session": S, "close": "102.50"},
                         {"issuer": "WFZ", "session": N, "close": "108.65"}],
        "plans": [plan], "move_forecasts": forecasts,
        "expected": expected,
    }


# =========================================================================== GF-1..GF-3
def _single(run_id, issuer, event_id, S, N, arm, a_call, a_put, b_call_ask_pairs, limit, q, overrides,
            exit_frames, research_cost="0", extra_plans=()):
    """Helper for one-event golden fixtures. exit_frames: list of (call_bid, put_bid, bid_size)."""
    exp = date(S.year, S.month, S.day) .replace(day=min(28, S.day + 4))
    c = leg(f"{issuer:<6}{exp:%y%m%d}C00050000", 100 + len(issuer), "C", "50", exp)
    p = leg(f"{issuer:<6}{exp:%y%m%d}P00050000", 200 + len(issuer), "P", "50", exp)
    t0, k1, u = et(S, "15:45"), et(S, "15:46"), et(N, "10:00")
    quotes = [lq(c, t0, b_call_ask_pairs[0], a_call, 50, 50), lq(p, t0, b_call_ask_pairs[1], a_put, 50, 50),
              lq(c, k1, b_call_ask_pairs[0], a_call, 50, 50), lq(p, k1, b_call_ask_pairs[1], a_put, 50, 50)]
    for i, (cb, pb, bs) in enumerate(exit_frames, start=1):
        k = et(N, f"10:0{i}")
        quotes += [lq(c, k, cb, str(D(cb) + D("0.20")), bs, 50), lq(p, k, pb, str(D(pb) + D("0.20")), bs, 50)]
    a0 = D(a_call) + D(a_put)
    b0 = D(b_call_ask_pairs[0]) + D(b_call_ask_pairs[1])
    pol = Policy.THROUGH
    snap = snapshot(run_id, event_id, pol, t0, (c, p), D("50"), a0, b0, forecasts={}, model_ids={})
    plan = OpportunityPlan(run_id=run_id, event_id=event_id, issuer=issuer, policy=pol, partition=Partition.FIXTURE,
                           t0=t0, u=u, schedule_refresh_at=et(S, "15:44"), legs=(c, p), s0=(a0 - b0) / ((a0 + b0) / 2),
                           p0=(a0 + b0) / 2, a0=a0, snapshot=snap,
                           arm_decisions=(ad(pol, arm, Action.BUY, None, limit, q),),
                           flags=(Flag.SYNTHETIC,), research_cost_usd=D(research_cost))
    return [plan, *extra_plans], quotes


def build_gf1() -> dict:
    S, N = date(2025, 3, 3), date(2025, 3, 4)   # EST (UTC-5)
    overrides = {"mandate": {"starting_equity_usd": 1000, "position_cap_fraction": "0.501",
                             "target_premium_usd": 501, "fee_per_contract_side_usd": "0.50"}}
    plans, quotes = _single("fixture-gf1", "GFA", "GFA-E1", S, N, Arm.RESEARCH, "2.40", "2.60", ("2.30", "2.50"),
                            "5.00", 1, overrides, exit_frames=[("2.30", "2.50", 50)], research_cost="2")
    # A second event decided at the same t0 while the first is open: reservation 561 > available 499
    c2 = leg("GFB   250307C00060000", 301, "C", "60", date(2025, 3, 7))
    p2 = leg("GFB   250307P00060000", 302, "P", "60", date(2025, 3, 7))
    t0 = et(S, "15:45")
    quotes += [lq(c2, t0, "2.70", "2.80", 50, 50), lq(p2, t0, "2.70", "2.80", 50, 50),
               lq(c2, et(S, "15:46"), "2.70", "2.80", 50, 50), lq(p2, et(S, "15:46"), "2.70", "2.80", 50, 50)]
    snap2 = snapshot("fixture-gf1", "GFB-E1", Policy.THROUGH, t0, (c2, p2), D("60"), D("5.60"), D("5.40"),
                     forecasts={}, model_ids={})
    plans.append(OpportunityPlan(
        run_id="fixture-gf1", event_id="GFB-E1", issuer="GFB", policy=Policy.THROUGH, partition=Partition.FIXTURE,
        t0=t0, u=et(N, "10:00"), schedule_refresh_at=et(S, "15:44"), legs=(c2, p2), s0=D("0.2") / D("5.5"),
        p0=D("5.5"), a0=D("5.60"), snapshot=snap2,
        arm_decisions=(ad(Policy.THROUGH, Arm.RESEARCH, Action.BUY, None, "5.60", 1),), flags=(Flag.SYNTHETIC,)))
    return {
        "fixture_id": "GF-1", "synthetic": True, "run_id": "fixture-gf1", "mode": "FIXTURE",
        "config_overrides": overrides, "events": [], "actual_releases": [], "plans": plans, "leg_quotes": quotes,
        "daily_closes": [], "move_forecasts": [],
        "expected": {"accounts": {"THROUGH:RESEARCH": {
            "cash_path_cents": [100_000, 49_900, 97_800], "final_cash_cents": 97_800, "final_reserved_cents": 0,
            "realized_pnl_cents": -2_200, "trading_pnl_cents": -2_200, "economic_pnl_cents": -2_400,
            "trading_roi_pct": "-2.20", "economic_roi_pct": "-2.40", "return_on_committed_pct": "-4.39",
            "rows": {"GFA-E1": "FILLED_CLOSED", "GFB-E1": "UNAFFORDABLE"}, "nav_complete": True}},
            "duplicate_fill_replay_changes_nothing": True},
    }


def build_gf2() -> dict:
    S, N = date(2025, 4, 7), date(2025, 4, 8)   # EDT
    plans, quotes = _single("fixture-gf2", "GFC", "GFC-E1", S, N, Arm.RESEARCH, "17.40", "17.60",
                            ("17.20", "17.40"), "35.00", 1, {}, exit_frames=[("20.00", "14.80", 50)],
                            research_cost="3")
    return {
        "fixture_id": "GF-2", "synthetic": True, "run_id": "fixture-gf2", "mode": "FIXTURE", "config_overrides": {},
        "events": [], "actual_releases": [], "plans": plans, "leg_quotes": quotes, "daily_closes": [],
        "move_forecasts": [],
        "expected": {"accounts": {"THROUGH:RESEARCH": {
            "cash_path_cents": [5_000_000, 4_649_860, 4_997_720], "final_cash_cents": 4_997_720,
            "final_reserved_cents": 0, "realized_pnl_cents": -2_280, "trading_pnl_cents": -2_280,
            "economic_pnl_cents": -2_580, "trading_roi_pct": "-0.0456", "economic_roi_pct": "-0.0516",
            "rows": {"GFC-E1": "FILLED_CLOSED"}, "nav_complete": True}}},
    }


def build_gf3() -> dict:
    S, N = date(2025, 5, 5), date(2025, 5, 6)   # EDT
    # exit frame 1: bids 7.00 + 6.00 = 13.00 with bid size 2; frame 2: 6.90 + 6.00 = 12.90
    plans, quotes = _single("fixture-gf3", "GFD", "GFD-E1", S, N, Arm.CHALLENGER, "6.10", "6.00",
                            ("5.90", "5.80"), "12.10", 3, {},
                            exit_frames=[("7.00", "6.00", 2), ("6.90", "6.00", 50)])
    return {
        "fixture_id": "GF-3", "synthetic": True, "run_id": "fixture-gf3", "mode": "FIXTURE", "config_overrides": {},
        "events": [], "actual_releases": [], "plans": plans, "leg_quotes": quotes, "daily_closes": [],
        "move_forecasts": [],
        "expected": {"accounts": {"THROUGH:CHALLENGER": {
            "cash_path_cents": [5_000_000, 4_636_580, 4_896_300, 5_025_160], "entry_cost_cents": 363_420,
            "exit_proceeds_cents": [259_720, 128_860], "final_cash_cents": 5_025_160, "final_reserved_cents": 0,
            "realized_pnl_cents": 25_160, "trading_pnl_cents": 25_160, "fees_cents": 840,
            "rows": {"GFD-E1": "FILLED_CLOSED"}, "nav_complete": True}}},
    }


if __name__ == "__main__":
    dump(build_wf0(), ROOT / "fixtures" / "wf0" / "wf0.json")
    dump(build_gf1(), ROOT / "fixtures" / "golden" / "gf1.json")
    dump(build_gf2(), ROOT / "fixtures" / "golden" / "gf2.json")
    dump(build_gf3(), ROOT / "fixtures" / "golden" / "gf3.json")
    print("fixtures written")
