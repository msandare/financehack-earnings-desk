"""WIS (8.4), quantile validation (Q20), bootstrap determinism, and every 18.8 rubric branch."""
from __future__ import annotations

from dataclasses import replace
from decimal import Decimal as D

from desk.contracts.enums import Arm, ForecastStatus, Verdict
from desk.evaluation.bootstrap import cluster_bootstrap_ci
from desk.evaluation.forecast_card import forecast_scorecard
from desk.evaluation.verdict import forecast_verdict, h5_verdict, sign_stable, trading_rule, trading_verdict
from desk.evaluation.wis import covered, interval_score, validate_quantiles, width, wis


def test_wf0_wis(wf0, wf0_labels):
    exp = wf0.raw["expected"]["wis"]
    by = {f.source.value: f for f in wf0.move_forecasts}
    m = wf0_labels[0].m
    assert wis(by["AGENT"].quantiles, m) == D(exp["AGENT"]) == D("0.0109")
    assert wis(by["HIST_BASELINE"].quantiles, m) == D(exp["HIST_BASELINE"]) == D("0.01178")
    fc = forecast_scorecard(wf0.move_forecasts, wf0_labels, wf0.config, events=wf0.events)
    assert D(fc["AGENT_deployable"]["mean_wis"]) == D("0.0109")
    assert D(fc["HIST_BASELINE"]["mean_wis"]) == D("0.01178")
    assert fc["paired_deployable"]["mean_diff"] == D(exp["paired_diff"]) == D("-0.00088")
    assert fc["AGENT_deployable"]["median_abs_error_q50"] == D("0.015")
    assert fc["AGENT_deployable"]["coverage_50"] == 1 and fc["AGENT_deployable"]["coverage_80"] == 1
    assert fc["HIST_BASELINE"]["mean_width_80"] == D("0.082")


def test_interval_score_outside():
    assert interval_score(D("0.02"), D("0.05"), D("0.10"), D("0.2")) == D("0.03") + 10 * D("0.05")
    assert interval_score(D("0.02"), D("0.05"), D("0.00"), D("0.5")) == D("0.03") + 4 * D("0.02")
    q = {"0.10": "0.01", "0.25": "0.02", "0.50": "0.03", "0.75": "0.04", "0.90": "0.05"}
    assert covered(q, D("0.04"), 50) and not covered(q, D("0.045"), 50) and covered(q, D("0.045"), 80)
    assert width(q, 80) == D("0.04")


def test_q20_validate_quantiles_and_baseline_substitution(wf0, wf0_labels):
    good = {"0.10": D("0.01"), "0.25": D("0.02"), "0.50": D("0.03"), "0.75": D("0.04"), "0.90": D("0.05")}
    assert validate_quantiles(good)
    assert not validate_quantiles({**good, "0.50": D("0.015")})            # crossing
    assert not validate_quantiles({**good, "0.10": D("-0.01")})            # negative
    assert not validate_quantiles({**good, "0.90": D("NaN")})              # non-finite
    assert not validate_quantiles({k: v for k, v in good.items() if k != "0.90"})   # four quantiles
    agent = next(f for f in wf0.move_forecasts if f.source.value == "AGENT")
    crossing = replace(agent, quantiles={**agent.quantiles, "0.25": "0.08"})
    hist = [f for f in wf0.move_forecasts if f.source.value == "HIST_BASELINE"]
    fc = forecast_scorecard([crossing, *hist], wf0_labels, wf0.config)
    assert fc["counts"]["AGENT"]["invalid"] == 1
    assert fc["AGENT_deployable"]["mean_wis"] == fc["HIST_BASELINE"]["mean_wis"]     # baseline substituted
    assert fc["coverage_table"][0]["flags"] == ["AGENT_INVALID_BASELINE_SUBSTITUTED"]
    assert fc["AGENT_when_answered"]["n"] == 0 and fc["AGENT_when_answered"]["mean_wis"] is None
    abst = replace(agent, status=ForecastStatus.ABSTAIN)
    fc2 = forecast_scorecard([abst, *hist], wf0_labels, wf0.config)
    assert fc2["counts"]["AGENT"]["abstained"] == 1
    assert fc2["coverage_table"][0]["flags"] == ["AGENT_ABSTAIN_BASELINE_SUBSTITUTED"]


def test_forecast_scorecard_zero_predictions(wf0):
    fc = forecast_scorecard([], [], wf0.config)
    assert fc["scored_events"] == 0 and fc["HIST_BASELINE"]["mean_wis"] is None
    assert fc["h4_verdict"] == "INCONCLUSIVE" and fc["paired_deployable"]["n"] == 0


def test_bootstrap_deterministic_for_seed():
    rows = [{"v": D(i % 7) - 3, "c": f"2026-07-{1 + i % 9:02d}"} for i in range(40)]
    a = cluster_bootstrap_ci(rows, "v", "c", 2000, 20261205, D("0.80"))
    b = cluster_bootstrap_ci(rows, "v", "c", 2000, 20261205, D("0.80"))
    c = cluster_bootstrap_ci(rows, "v", "c", 2000, 7, D("0.80"))
    assert a == b
    assert a[0] == sum(r["v"] for r in rows) / 40
    assert a[1] <= a[0] <= a[2] and all(isinstance(x, D) for x in a)
    assert c[0] == a[0] and (c[1], c[2]) != (a[1], a[2])
    s = cluster_bootstrap_ci(rows, "v", "c", 500, 1, "0.8", statistic="sum")
    assert s[0] == sum(r["v"] for r in rows)
    assert cluster_bootstrap_ci([], "v", "c", 10, 1, "0.8") == (None, None, None)
    one = cluster_bootstrap_ci([{"v": D("0.5"), "c": "x"}], "v", "c", 10, 1, "0.8")
    assert one == (D("0.5"), D("0.5"), D("0.5"))


BASE = dict(complete=True, closed_arm=6, closed_comparator=6, point=D("0.8"), lo=D("0.6"), hi=D("1.2"),
            delta=D("0.50"), arm_economic_roi=D("1.0"), sign_stable=True, comparator=Arm.PRICE_ONLY)


def test_rubric_rule1_incomplete():
    assert trading_verdict(**{**BASE, "complete": False}) == Verdict.INCOMPLETE


def test_rubric_rule2_few_closed_and_cash_exception():
    assert trading_verdict(**{**BASE, "closed_comparator": 4}) == Verdict.INCONCLUSIVE
    assert trading_rule(**{**BASE, "closed_comparator": 4})[1] == 2
    # ALWAYS_BUY vs CASH: CASH closes none by design; count ALWAYS_BUY only
    cash = {**BASE, "closed_comparator": 0, "comparator": Arm.CASH}
    assert trading_verdict(**cash) == Verdict.EFFECT_ABOVE_DELTA
    assert trading_verdict(**{**cash, "closed_arm": 4}) == Verdict.INCONCLUSIVE


def test_rubric_rule3_no_edge():
    assert trading_verdict(**{**BASE, "hi": D("0.49"), "lo": D("-0.2"), "point": D("0.1")}) == \
        Verdict.NO_ECONOMICALLY_MEANINGFUL_EDGE


def test_rubric_rule4_effect_above_delta():
    assert trading_verdict(**BASE) == Verdict.EFFECT_ABOVE_DELTA


def test_rubric_rule5_positive_diagnostic():
    v = {**BASE, "lo": D("0.1")}
    assert trading_verdict(**v) == Verdict.POSITIVE_EFFECT_DIAGNOSTIC
    # rule 4 fails on economic ROI <= 0, rule 5 still applies
    assert trading_verdict(**{**BASE, "arm_economic_roi": D("-0.1")}) == Verdict.POSITIVE_EFFECT_DIAGNOSTIC


def test_rubric_rule6_otherwise_inconclusive():
    assert trading_verdict(**{**BASE, "sign_stable": False}) == Verdict.INCONCLUSIVE
    assert trading_verdict(**{**BASE, "lo": D("-0.1")}) == Verdict.INCONCLUSIVE
    assert trading_verdict(**{**BASE, "point": D("0.4"), "lo": D("0.1")}) == Verdict.INCONCLUSIVE
    assert trading_rule(**{**BASE, "point": D("0.4"), "lo": D("0.1")})[1] == 6


def test_forecast_and_h5_verdicts():
    assert forecast_verdict(D("-0.02"), D("-0.001")) == Verdict.EVIDENCE
    assert forecast_verdict(D("0.001"), D("0.02")) == Verdict.NO_EVIDENCE
    assert forecast_verdict(D("-0.01"), D("0.01")) == Verdict.INCONCLUSIVE
    assert forecast_verdict(None, None) == Verdict.INCONCLUSIVE
    assert h5_verdict() == Verdict.NOT_PROMOTED


def test_sign_stable():
    assert sign_stable(D("0.6"), [D("0.1"), D("2")])
    assert not sign_stable(D("0.6"), [D("0.1"), D("-0.01")])
    assert not sign_stable(D("0.6"), [])
    assert not sign_stable(D("0.6"), [None])
    assert sign_stable(D("-0.6"), [D("-0.1")])
