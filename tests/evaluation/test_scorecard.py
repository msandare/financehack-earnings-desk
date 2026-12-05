"""Scorecard from hand-built run directories: WF-0 ROI (18.5/18.6), GF-1 (Q21), Q22, Q16, Q17, Q25."""
from __future__ import annotations

import hashlib
import json
from dataclasses import replace
from datetime import date, timedelta
from decimal import Decimal as D

from desk.contracts.clock import et
from desk.contracts.enums import (
    Contamination,
    ForecastSource,
    ForecastStatus,
    LabelKind,
    PrimaryReason,
)
from desk.contracts.fixture import load_fixture
from desk.contracts.types import MoveForecast
from desk.evaluation.labels import resolved_labels
from desk.evaluation.scorecard import evaluate_run

from .conftest import build_wf0_run, drow, jrow, write_run


def acct(card, a):
    return card["accounts"][a]


def test_wf0_roi_per_account(wf0, wf0_run, wf0_labels):
    card = evaluate_run(wf0_run, wf0.config, labels=wf0_labels, forecasts=wf0.move_forecasts, events=wf0.events)
    exp = wf0.raw["expected"]["accounts"]
    for a, e in exp.items():
        assert D(acct(card, a)["trading_roi_pct"]) == D(e["trading_roi_pct"]), a
        assert D(acct(card, a)["economic_roi_pct"]) == D(e["economic_roi_pct"]), a
        assert acct(card, a)["nav_complete"] is True
    assert D(acct(card, "THROUGH:CHALLENGER")["trading_roi_pct"]) == D("0.5976")
    assert D(acct(card, "THROUGH:RESEARCH")["economic_roi_pct"]) == D("0.5968")
    assert D(acct(card, "THROUGH:ALWAYS_BUY")["economic_roi_pct"]) == D("0.5176")
    inc = wf0.raw["expected"]["incremental_roi_pp"]
    assert D(card["comparisons"]["THROUGH:CHALLENGER-PRICE_ONLY"]["point_pp"]) == D(inc["CHALLENGER_minus_PRICE_ONLY"])
    assert D(card["comparisons"]["THROUGH:RESEARCH-CHALLENGER"]["point_pp"]) == D(inc["RESEARCH_minus_CHALLENGER"])
    # paired event-level diagnostic: one event, CHALLENGER 298.80 vs PRICE_ONLY 0 on C0 50,000 = 0.5976 pp
    assert D(card["comparisons"]["THROUGH:CHALLENGER-PRICE_ONLY"]["diagnostic"]["sum_pp"]) == D("0.5976")
    # 1 closed position < 5: INCONCLUSIVE (rule 2)
    h3 = next(h for h in card["hypotheses"] if h["id"] == "H3")
    assert h3["verdict"] == "INCONCLUSIVE" and h3["rule"] == 2
    assert next(h for h in card["hypotheses"] if h["id"] == "H5")["verdict"] == "NOT PROMOTED"
    r = wf0.raw["expected"]["r_pkg"]
    for a, v in r.items():
        assert D(acct(card, a)["per_package"]["mean"]) == D(v)
        assert D(acct(card, a)["per_package"]["hit_rate"]) == 1
    assert acct(card, "THROUGH:CHALLENGER")["largest_event"]["share_of_total_pct"] == "100"
    assert acct(card, "THROUGH:CHALLENGER")["risk"]["max_concurrent_positions"] == 1
    assert acct(card, "THROUGH:CHALLENGER")["risk"]["gross_premium_deployed_cents"] == 332_560
    # funnel (WF-0 expected, THROUGH)
    f = card["funnel"]["THROUGH"]
    for k, v in wf0.raw["expected"]["funnel_through"].items():
        src = f["sensitivity"] if k == "timing_confirmed_or_inferred" else f["primary"]
        key = "timing_confirmed" if k == "timing_confirmed_or_inferred" and src is f["primary"] else k
        assert src["counts"][key] == v, k
    assert "no RUNUP opportunities" in card["funnel"]["RUNUP"]["note"]
    # forecast + reliability + files
    assert D(card["forecast"]["paired_deployable"]["mean_diff"]) == D("-0.00088")
    rel = card["reliability"]
    assert (rel["duplicate_fills"], rel["balance_difference_rows"], rel["clock_leaks"], rel["invariant_failures"]) \
        == (0, 0, 0, 0)
    for name in ("scorecard.json", "scorecard.md", "missingness.csv"):
        assert (wf0_run / name).exists()
    assert json.loads((wf0_run / "scorecard.json").read_text())["accounts"]["THROUGH:CHALLENGER"][
        "trading_roi_pct"] == "0.5976"
    assert "[unavailable" in card["conclusion"] and "___" not in card["conclusion"]
    assert "0.5976" in card["conclusion"]
    assert "FIXTURE mode" in (wf0_run / "scorecard.md").read_text()


def _gf1_run(tmp_path, *, withhold_mark=False):
    fx = load_fixture("GF-1")
    S, N = date(2025, 3, 3), date(2025, 3, 4)
    t0, k1, x1 = et(S, "15:45"), et(S, "15:46"), et(N, "10:01")
    iso = lambda t: t.strftime("%Y-%m-%dT%H:%M:%S.%fZ")  # noqa: E731
    A = "THROUGH:RESEARCH"
    ev = [
        {"kind": "OPEN_ACCOUNT", "ts": "2025-03-03T00:00:00.000000Z", "cash_delta_cents": 100_000,
         "reserved_delta_cents": 0, "quantity": 0, "price": None, "fee_cents": 0, "cash_after": 100_000,
         "reserved_after": 0},
        {"kind": "RESERVE", "ts": iso(t0), "cash_delta_cents": 0, "reserved_delta_cents": 50_100, "quantity": 1,
         "price": None, "fee_cents": 0, "cash_after": 100_000, "reserved_after": 50_100},
        {"kind": "ENTRY_FILL", "ts": iso(k1), "cash_delta_cents": -50_100, "reserved_delta_cents": -50_100,
         "quantity": 1, "price": "5.00", "fee_cents": 100, "cash_after": 49_900, "reserved_after": 0},
    ]
    if not withhold_mark:
        ev.append({"kind": "EXIT_FILL", "ts": iso(x1), "cash_delta_cents": 47_900, "reserved_delta_cents": 0,
                   "quantity": 1, "price": "4.80", "fee_cents": 100, "cash_after": 97_800, "reserved_after": 0})
    journal = [jrow(A, i, e, run_id="fixture-gf1", issuer="GFA", pos="GFA-E1|THROUGH") for i, e in enumerate(ev, 1)]
    decisions = [
        drow(A, "RESEARCH", event_id="GFA-E1", issuer="GFA", reason="FILLED_OPEN" if withhold_mark
             else "FILLED_CLOSED", limit="5.00", q=1, aq=1, entry_frame=iso(k1), entry_price="5.00",
             exit_q=0 if withhold_mark else 1, proceeds=0 if withhold_mark else 47_900, cost=50_100,
             pnl=0 if withhold_mark else -2_200, research="2", nav_complete=not withhold_mark, run_id="fixture-gf1"),
        drow(A, "RESEARCH", event_id="GFB-E1", issuer="GFB", reason="UNAFFORDABLE", action="PASS", limit="5.60",
             q=1, aq=0, research="0", run_id="fixture-gf1"),
    ]
    nav = [{"account_id": A, "ts": iso(t0), "cash_cents": 100_000, "reserved_cents": 0, "inventory_bid_cents": 0,
            "nav_cents": 100_000, "nav_complete": "true"},
           {"account_id": A, "ts": iso(x1), "cash_cents": 49_900 if withhold_mark else 97_800, "reserved_cents": 0,
            "inventory_bid_cents": 0, "nav_cents": 49_900 if withhold_mark else 97_800,
            "nav_complete": "false" if withhold_mark else "true"}]
    erows = [{"account_id": A, "arm": "RESEARCH", "policy": "THROUGH", "event_id": "GFA-E1", "issuer": "GFA",
              "release_date": "2025-03-03", "admitted": "true", "closed": "true", "quantity": 1,
              "pnl_cents": -2_200, "research_cost_cents": 200, "r_pkg": ""}]
    d = write_run(tmp_path / ("gf1-open" if withhold_mark else "gf1"), decisions=decisions, journal=journal,
                  nav=nav, event_rows=erows, plans=fx.plans, card={"run_id": "fixture-gf1", "mode": "FIXTURE"})
    return fx, d


def test_gf1_roi_q21(tmp_path):
    fx, d = _gf1_run(tmp_path)
    card = evaluate_run(d, fx.config)
    a = acct(card, "THROUGH:RESEARCH")
    exp = fx.raw["expected"]["accounts"]["THROUGH:RESEARCH"]
    assert D(a["trading_roi_pct"]) == D(exp["trading_roi_pct"]) == D("-2.20")
    assert D(a["economic_roi_pct"]) == D(exp["economic_roi_pct"]) == D("-2.40")
    assert a["trading_pnl_cents"] == exp["trading_pnl_cents"] and a["economic_pnl_cents"] == exp["economic_pnl_cents"]
    assert D(a["return_on_committed_pct"]).quantize(D("0.01")) == D(exp["return_on_committed_pct"])
    assert a["external_cost_usd"] == "2"           # research billed once (no double count)
    assert a["reasons"] == {"FILLED_CLOSED": 1, "UNAFFORDABLE": 1}


def test_q22_withheld_mark_makes_roi_unavailable(tmp_path):
    fx, d = _gf1_run(tmp_path, withhold_mark=True)
    card = evaluate_run(d, fx.config)
    a = acct(card, "THROUGH:RESEARCH")
    assert a["nav_complete"] is False and a["trading_roi_pct"] is None and a["economic_roi_pct"] is None
    assert a["open_cost_basis_cents"] == 50_100 and a["incomplete_reasons"]
    assert "incomplete" in (d / "scorecard.md").read_text()


def test_q22_pass_only_research_cost(tmp_path):
    cfg = load_fixture("GF-1").config                  # C0 = 1,000
    A = "THROUGH:RESEARCH"
    d = write_run(tmp_path / "pass-only",
                  decisions=[drow(A, "RESEARCH", event_id="E1", action="PASS", reason="PRICE_ABOVE_LIMIT", aq=0,
                                  research="2")],
                  journal=[jrow(A, 1, {"kind": "OPEN_ACCOUNT", "ts": "2025-03-03T00:00:00.000000Z",
                                       "cash_delta_cents": 100_000, "reserved_delta_cents": 0, "quantity": 0,
                                       "price": None, "fee_cents": 0, "cash_after": 100_000, "reserved_after": 0})])
    a = acct(evaluate_run(d, cfg), A)
    assert D(a["trading_roi_pct"]) == 0 and D(a["economic_roi_pct"]) == D("-0.20")


def test_q16_permuting_future_labels(tmp_path, wf0, wf0_labels):
    lab = wf0_labels[0]
    other = replace(lab, event_id="WFZ-2025Q4", y=D("0.80"), b_exit=D("6.54"), m=D("0.01"),
                    y_available_at=lab.y_available_at + timedelta(days=90),
                    exit_frame_end=lab.exit_frame_end + timedelta(days=90),
                    m_available_at=lab.m_available_at + timedelta(days=90))
    labels = [lab, other]
    swap = lambda a, b: replace(a, y=b.y, b_exit=b.b_exit, m=b.m)  # noqa: E731
    permuted = [swap(lab, other), swap(other, lab)]
    d = build_wf0_run(tmp_path / "q16", wf0)
    before = hashlib.sha256((d / "decisions.csv").read_bytes()).hexdigest()
    for plan in wf0.plans:   # every label's u is after this decision's t0: decision-side view is identical
        for kind in (LabelKind.EXIT_BID, LabelKind.REACTION_MOVE):
            assert resolved_labels(labels, kind, plan.t0) == resolved_labels(permuted, kind, plan.t0) == []
    c1 = evaluate_run(d, wf0.config, labels=labels, forecasts=wf0.move_forecasts)
    c2 = evaluate_run(d, wf0.config, labels=permuted, forecasts=wf0.move_forecasts)
    assert hashlib.sha256((d / "decisions.csv").read_bytes()).hexdigest() == before
    assert [(p.snapshot.snapshot_id, tuple(x.limit for x in p.arm_decisions)) for p in wf0.plans] == \
        [(p.snapshot.snapshot_id, tuple(x.limit for x in p.arm_decisions)) for p in load_fixture("WF-0").plans]
    assert c1["forecast"] != c2["forecast"]
    assert c1["accounts"]["THROUGH:CHALLENGER"]["pass_quality"] != c2["accounts"]["THROUGH:CHALLENGER"]["pass_quality"]


def test_q17_empty_and_all_pass_runs(tmp_path, wf0):
    empty = tmp_path / "empty"
    empty.mkdir()
    card = evaluate_run(empty, wf0.config)
    assert card["accounts"] == {} and card["forecast"]["scored_events"] == 0
    assert card["forecast"]["AGENT_deployable"]["mean_wis"] is None
    assert all(h["verdict"] in ("INCONCLUSIVE", "NOT PROMOTED") for h in card["hypotheses"])
    # no supported model / no eligible contracts / everything unaffordable
    p = wf0.plans[0]
    plans = [replace(p, event_id="E-NOSUP"), replace(p, event_id="E-SPREAD", eligibility_reason=
                                                     PrimaryReason.EXCESS_SPREAD, s0=D("0.12")),
             replace(p, event_id="E-UNAFF")]
    reasons = {"E-NOSUP": "INSUFFICIENT_SUPPORT", "E-SPREAD": "EXCESS_SPREAD", "E-UNAFF": "UNAFFORDABLE"}
    decs = []
    for eid, rs in reasons.items():
        for arm in ("PRICE_ONLY", "CHALLENGER", "ALWAYS_BUY"):
            decs.append(drow(f"THROUGH:{arm}", arm, event_id=eid, action="PASS", reason=rs, aq=0))
        decs.append(drow("THROUGH:CASH", "CASH", event_id=eid, action="PASS", reason="CASH_ACCOUNT", aq=0, q=0))
    open_ = {"kind": "OPEN_ACCOUNT", "ts": "2025-10-27T00:00:00.000000Z", "cash_delta_cents": 5_000_000,
             "reserved_delta_cents": 0, "quantity": 0, "price": None, "fee_cents": 0, "cash_after": 5_000_000,
             "reserved_after": 0}
    journal = [jrow(f"THROUGH:{a}", 1, open_) for a in ("PRICE_ONLY", "CHALLENGER", "ALWAYS_BUY", "CASH")]
    d = write_run(tmp_path / "allpass", decisions=decs, journal=journal, plans=plans)
    card = evaluate_run(d, wf0.config)
    po = acct(card, "THROUGH:PRICE_ONLY")
    assert (po["rows"], po["buys"], po["passes"], po["closed"]) == (3, 0, 3, 0)
    assert D(po["trading_roi_pct"]) == 0 and po["per_package"]["n"] == 0 and po["per_package"]["mean"] is None
    assert po["per_package"]["hit_rate"] is None and po["return_on_committed_pct"] is None
    prim = card["funnel"]["THROUGH"]["primary"]
    assert prim["counts"]["expected_releases"] == 3 and prim["counts"]["spread_ok"] == 2
    assert prim["accounts"]["THROUGH:PRICE_ONLY"] == {"eligible": 2, "affordable": 1, "model_supported": 0,
                                                       "buy": 0, "pass": 2, "filled": 0, "closed": 0, "open": 0}
    h3 = card["comparisons"]["THROUGH:CHALLENGER-PRICE_ONLY"]
    assert D(h3["point_pp"]) == 0 and h3["verdict"] == "INCONCLUSIVE"
    assert card["forecast"]["scored_events"] == 0


def _mf(eid, src, status=ForecastStatus.OK):
    q = {"0.10": D("0.01"), "0.25": D("0.02"), "0.50": D("0.04"), "0.75": D("0.06"), "0.90": D("0.08")}
    return MoveForecast(forecast_id=f"{eid}-{src}", event_id=eid, source=src, issued_at=et(date(2026, 10, 20),
                        "15:30"), quantiles=q if status == ForecastStatus.OK else {}, p_exceed=None, im_f=D("0.05"),
                        evidence_ids=(), model_id="m", prompt_hash="p", contamination=Contamination.NONE,
                        cost_usd=D("0.10") if src == ForecastSource.AGENT else D(0), status=status)


def test_q25_shadow_accounts_reconcile_with_two_abstentions(tmp_path, wf0):
    events = [f"SH-{i}" for i in range(6)]
    abstain = {"SH-1", "SH-4"}
    fcs = [_mf(e, ForecastSource.AGENT, ForecastStatus.ABSTAIN if e in abstain else ForecastStatus.OK)
           for e in events] + [_mf(e, ForecastSource.HIST_BASELINE) for e in events]
    decs = []
    for e in events:
        decs.append(drow("THROUGH:ALWAYS_BUY_SHARED", "ALWAYS_BUY_SHARED", event_id=e, reason="FILLED_CLOSED"))
        hist_buy = e in ("SH-0", "SH-1", "SH-2")
        decs.append(drow("THROUGH:HIST_GATED", "HIST_GATED", event_id=e, action="BUY" if hist_buy else "PASS",
                         reason="FILLED_CLOSED" if hist_buy else "PRICE_ABOVE_LIMIT"))
        ag_buy = e in ("SH-0", "SH-2", "SH-3")
        decs.append(drow("THROUGH:AGENT_GATED", "AGENT_GATED", event_id=e, action="BUY" if ag_buy else "PASS",
                         reason="FILLED_CLOSED" if ag_buy else ("INSUFFICIENT_SUPPORT" if e in abstain
                                                                else "PRICE_ABOVE_LIMIT")))
    d = write_run(tmp_path / "shadow", decisions=decs)
    card = evaluate_run(d, wf0.config, forecasts=fcs)
    sh = card["shadow"]
    assert sh["agent_abstentions"] == 2 and sh["AGENT_GATED"]["skipped_abstained_or_invalid"] == 2
    assert sh["ALWAYS_BUY_SHARED"]["events"] == sh["HIST_GATED"]["events"] == sh["AGENT_GATED"]["events"] == 6
    assert sh["AGENT_GATED"]["buys"] + sh["AGENT_GATED"]["passes"] == 6 and sh["reconciles"] is True
    # AGENT_GATED pays the agent inference cost of its events, abstentions included (8.5 criterion 3)
    assert D(acct(card, "THROUGH:AGENT_GATED")["external_cost_usd"]) == D("0.60")
    bad = decs + [drow("THROUGH:AGENT_GATED", "AGENT_GATED", event_id="SH-1", action="BUY")]
    bad = [r for r in bad if not (r["account_id"] == "THROUGH:AGENT_GATED" and r["event_id"] == "SH-1"
                                  and r["action"] == "PASS")]
    d2 = write_run(tmp_path / "shadow-bad", decisions=bad)
    assert evaluate_run(d2, wf0.config, forecasts=fcs)["shadow"]["reconciles"] is False


def test_q36_premium_only_matching_challenger_is_not_credited(tmp_path, wf0, wf0_labels):
    p = wf0.plans[0]
    same = replace(p.snapshot, forecasts={**p.snapshot.forecasts, "PREMIUM_ONLY": p.snapshot.forecasts["CHALLENGER"]})
    better = replace(p.snapshot, forecasts={**p.snapshot.forecasts, "PREMIUM_ONLY": D("9.50")})
    c1 = evaluate_run(write_run(tmp_path / "q36a", plans=[replace(p, snapshot=same)]), wf0.config, labels=wf0_labels)
    mae = next(h for h in c1["hypotheses"] if h["id"] == "H3")["secondary_exit_mae"]
    assert D(mae["CHALLENGER"]["mae_usd_per_share"]) == D("0.5") == D(mae["PREMIUM_ONLY"]["mae_usd_per_share"])
    assert mae["history_signal_credited"] is False and "not credited" in mae["note"]
    c2 = evaluate_run(write_run(tmp_path / "q36b", plans=[replace(p, snapshot=better)]), wf0.config,
                      labels=wf0_labels)
    assert next(h for h in c2["hypotheses"] if h["id"] == "H3")["secondary_exit_mae"]["history_signal_credited"] is False
    c3 = evaluate_run(write_run(tmp_path / "q36c", plans=[p]), wf0.config, labels=wf0_labels)
    assert "unavailable" in next(h for h in c3["hypotheses"] if h["id"] == "H3")["secondary_exit_mae"]["note"]


def test_research_changed_decisions_and_break_even(tmp_path, wf0):
    decs = [drow("THROUGH:CHALLENGER", "CHALLENGER", limit="8.32", pnl=29_880, entry_price="8.30"),
            drow("THROUGH:RESEARCH", "RESEARCH", action="PASS", reason="VETO_SCHEDULE_REVISED", limit="8.32", aq=0,
                 research="0.40")]
    card = evaluate_run(write_run(tmp_path / "res", decisions=decs), wf0.config)
    r = card["research"]["THROUGH"]
    assert r["decisions_changed"] == 1 and r["changed"][0]["research_reason"] == "VETO_SCHEDULE_REVISED"
    assert r["pnl_of_changed_cents"] == -29_880 and r["researched_events"] == 1
    assert D(r["break_even_research_cost_usd"]) == D("0")   # both trading P&L 0 here (no journal): 0 / 1 event
    assert card["research"]["claims"]["note"].startswith("extraction_eval.csv absent")
