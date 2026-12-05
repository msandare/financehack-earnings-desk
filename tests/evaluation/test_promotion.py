"""H5 promotion criteria C1-C4 (TDD 8.5) on hand-built synthetic inputs.

Hand arithmetic (WIS per 8.4, y = realized move = 0.05 for every synthetic event):
  EXACT  quantiles (0.05 x5):                      WIS = 0
  BASE   quantiles (0.03, 0.04, 0.05, 0.06, 0.07): WIS = (0 + 0.1*0.04 + 0.25*0.02) / 2.5 = 0.0036
  WORSE  quantiles (0.08, 0.09, 0.10, 0.11, 0.12): median 0.05/2 = 0.025;
         IS_0.2 = 0.04 + 10*0.03 = 0.34 -> 0.1*0.34 = 0.034; IS_0.5 = 0.02 + 4*0.04 = 0.18 -> 0.25*0.18 = 0.045;
         WIS = 0.104 / 2.5 = 0.0416
So the paired difference (agent - baseline) is -0.0036 for EXACT and +0.0380 for WORSE.
"""
from __future__ import annotations

import argparse
import csv
import json
from datetime import date, timedelta
from decimal import Decimal as D

from desk.evaluation import promotion as P

Y = "0.05"
EXACT = ("0.05",) * 5
BASE = ("0.03", "0.04", "0.05", "0.06", "0.07")
WORSE = ("0.08", "0.09", "0.10", "0.11", "0.12")
QC = ("q10", "q25", "q50", "q75", "q90")
START = date(2026, 11, 2)


def _row(ev, rel, source, model, qs, issued):
    return {"event_id": ev, "release_date": rel, "source": source, "model_id": model, "issued_at": issued,
            "status": "OK", **dict(zip(QC, qs))}


def cohort(n, agent_qs, *, model="agent-x", start=START, release_class="AMC", issued_hour_utc=14):
    """n events on distinct release dates; agent + baseline rows issued at 09:00 ET (14:00Z) on release day."""
    fc, rz = [], []
    for i in range(n):
        rel = (start + timedelta(days=i)).isoformat()
        ev = f"E{i:02d}"
        issued = f"{rel} {issued_hour_utc:02d}:00:00+00:00"
        qs = agent_qs(i) if callable(agent_qs) else agent_qs
        fc += [_row(ev, rel, "AGENT", model, qs, issued), _row(ev, rel, "HIST_BASELINE", "HIST_BASELINE-v1", BASE,
                                                                issued)]
        rz.append({"event_id": ev, "release_date": rel, "release_class": release_class, "move_abs": Y,
                   "status": "OK"})
    return fc, rz


GOOD_C2 = [{"b_exit": "1.00", "v_challenger": "1.20", "v_challenger_agent": "1.10"},
           {"b_exit": "2.00", "v_challenger": "1.70", "v_challenger_agent": "1.90"}]   # MAE 0.25 vs 0.10
BAD_C2 = [{"b_exit": r["b_exit"], "v_challenger": r["v_challenger_agent"], "v_challenger_agent": r["v_challenger"]}
          for r in GOOD_C2]                                                         # MAE 0.10 vs 0.25
GOOD_C3 = {"capital_usd": "10000", "rows": [
    {"event_id": "E00", "agent_gated_pnl_usd": "100", "hist_gated_pnl_usd": "80", "agent_cost_usd": "5"},
    {"event_id": "E01", "agent_gated_pnl_usd": "50", "hist_gated_pnl_usd": "40", "agent_cost_usd": "5"}]}
BAD_C3 = {"capital_usd": "10000", "rows": [dict(r, agent_cost_usd="20") for r in GOOD_C3["rows"]]}


# (1) C1 / C4 on synthetic cohorts --------------------------------------------------------------------------------

def test_12_events_better_agent_c1_not_met_on_n_c4_pseudo_met():
    fc, rz = cohort(12, EXACT)
    fc.append(_row("AVGO-FY2026Q4", "2026-12-09", "AGENT", "agent-x", EXACT, "2026-12-05 20:00:00+00:00"))
    r = P.promotion_check(fc, rz, pseudo_prospective_from=START.isoformat())["models"]["agent-x"]
    c1, c4 = r["criteria"]["C1"], r["criteria"]["C4"]
    assert c1["status"] == P.NOT_MET and c1["n"] == 12
    assert D(c1["values"]["mean_wis_diff"]) == D("-0.0036")
    assert D(c1["values"]["ci80_hi"]) == D("-0.0036")      # constant differences: no resampling spread
    assert "n = 12 < 30" in c1["reason"]
    assert c4["status"] == P.MET and c4["n"] == 12
    assert c4["values"]["mode"] == "pseudo-prospective (historical, post-model-cutoff)"
    assert c4["values"]["truly_prospective"] is False
    assert D(c4["values"]["mean_wis_diff"]) == D("-0.0036")
    assert D(c4["values"]["mean_wis_agent"]) == 0 and D(c4["values"]["mean_wis_baseline"]) == D("0.0036")
    assert c4["values"]["pending_prospective"] == ["AVGO-FY2026Q4"]   # no realized move: never counted
    assert r["verdict"] == "NOT PROMOTED" and r["failing"] == ["C1"] and r["missing"] == ["C2", "C3"]


def test_32_events_better_agent_c1_met():
    # 16 events EXACT (diff -0.0036) and 16 events agent == baseline (diff 0): mean = -0.0018
    fc, rz = cohort(32, lambda i: EXACT if i % 2 == 0 else BASE)
    c1 = P.promotion_check(fc, rz)["models"]["agent-x"]["criteria"]["C1"]
    v = c1["values"]
    assert c1["status"] == P.MET and c1["n"] == 32 and v["clusters"] == 32
    assert D(v["mean_wis_diff"]) == D("-0.0018")
    assert D(v["ci80_lo"]) <= D("-0.0018") <= D(v["ci80_hi"]) < 0
    assert v["resamples"] == 2000 and v["seed"] == 20261205


def test_32_events_worse_agent_c1_and_c4_not_met():
    fc, rz = cohort(32, WORSE, model="worse")
    r = P.promotion_check(fc, rz, pseudo_prospective_from=START.isoformat())["models"]["worse"]
    c1, c4 = r["criteria"]["C1"], r["criteria"]["C4"]
    assert c1["status"] == P.NOT_MET and c1["n"] == 32
    assert D(c1["values"]["mean_wis_diff"]) == D("0.038") and D(c1["values"]["ci80_hi"]) > 0
    assert c4["status"] == P.NOT_MET and c4["n"] == 32
    assert D(c4["values"]["mean_wis_diff"]) == D("0.038")
    assert D(c4["values"]["mean_wis_agent"]) == D("0.0416")


def test_c4_without_cutoff_is_not_evaluable_and_segment_size_counts():
    fc, rz = cohort(12, EXACT)
    c4 = P.promotion_check(fc, rz)["models"]["agent-x"]["criteria"]["C4"]
    assert c4["status"] == P.NOT_EVALUABLE and c4["n"] == 0
    # cutoff leaves only the last 9 events (< 10): direction holds but too few events
    late = (START + timedelta(days=3)).isoformat()
    c4 = P.promotion_check(fc, rz, pseudo_prospective_from=late)["models"]["agent-x"]["criteria"]["C4"]
    assert c4["status"] == P.NOT_MET and c4["n"] == 9 and "n = 9 < 10" in c4["reason"]
    c4 = P.promotion_check(fc, rz, pseudo_prospective_from=START.isoformat(),
                           segment_used_for_selection=True)["models"]["agent-x"]["criteria"]["C4"]
    assert c4["status"] == P.NOT_EVALUABLE


# (2) C2 / C3 ---------------------------------------------------------------------------------------------------

def test_c2_met_not_met_and_missing():
    c = P.criterion_2(GOOD_C2)
    assert c["status"] == P.MET and c["n"] == 2
    assert D(c["values"]["mae_challenger_usd"]) == D("0.25") and D(c["values"]["mae_challenger_agent_usd"]) == D("0.1")
    assert P.criterion_2(BAD_C2)["status"] == P.NOT_MET
    for absent in (None, []):
        c = P.criterion_2(absent)
        assert c["status"] == P.NOT_EVALUABLE and c["reason"] == "needs A4 variant forecasts on held-out execution rows"


def test_c3_met_not_met_and_missing():
    c = P.criterion_3(GOOD_C3)          # (150 - 10) / 10000 = 0.014 >= 120 / 10000 = 0.012
    assert c["status"] == P.MET and c["n"] == 2
    assert D(c["values"]["agent_gated_economic_roi"]) == D("0.014")
    assert D(c["values"]["hist_gated_economic_roi"]) == D("0.012")
    c = P.criterion_3(BAD_C3)           # (150 - 40) / 10000 = 0.011 < 0.012
    assert c["status"] == P.NOT_MET and D(c["values"]["agent_gated_economic_roi"]) == D("0.011")
    acct = {"agent_gated_roi": "0.02", "hist_gated_roi": "0.015", "agent_cost_usd": "100", "capital_usd": "10000"}
    assert P.criterion_3(acct)["status"] == P.NOT_MET                       # 0.02 - 0.01 = 0.01 < 0.015
    assert P.criterion_3(dict(acct, agent_cost_usd="50"))["status"] == P.MET  # 0.015 >= 0.015
    for absent in (None, {}):
        c = P.criterion_3(absent)
        assert c["status"] == P.NOT_EVALUABLE and c["reason"] == "needs shadow selection accounts replayed with quotes"


# (3) overall -------------------------------------------------------------------------------------------------

def test_promoted_only_when_all_four_met():
    fc, rz = cohort(32, EXACT)
    kw = {"pseudo_prospective_from": START.isoformat()}
    r = P.promotion_check(fc, rz, exit_bid_rows={"agent-x": GOOD_C2}, shadow={"agent-x": GOOD_C3}, **kw)
    r = r["models"]["agent-x"]
    assert [r["criteria"][c]["status"] for c in P.CRITERIA] == [P.MET] * 4
    assert r["verdict"] == "PROMOTED" and r["failing"] == [] and r["missing"] == []
    r = P.promotion_check(fc, rz, exit_bid_rows={"agent-x": BAD_C2}, shadow={"agent-x": GOOD_C3}, **kw)
    assert r["models"]["agent-x"]["verdict"] == "NOT PROMOTED" and r["models"]["agent-x"]["failing"] == ["C2"]
    r = P.promotion_check(fc, rz, exit_bid_rows={"agent-x": GOOD_C2}, **kw)["models"]["agent-x"]
    assert r["verdict"] == "NOT PROMOTED" and r["missing"] == ["C3"]
    r = P.promotion_check(fc, rz, exit_bid_rows={"agent-x": GOOD_C2}, shadow={"agent-x": GOOD_C3})["models"]["agent-x"]
    assert r["verdict"] == "NOT PROMOTED" and r["missing"] == ["C4"]       # no cutoff: C4 not evaluable
    met = {"status": P.MET}
    for c in P.CRITERIA:
        for other in (P.NOT_MET, P.NOT_EVALUABLE):
            crit = {k: ({"status": other} if k == c else met) for k in P.CRITERIA}
            assert P.overall(crit)["verdict"] == "NOT PROMOTED"


# (4) pseudo-prospective rejects post-release issuance -------------------------------------------------------

def test_pseudo_prospective_rejects_forecast_issued_after_release():
    fc, rz = cohort(12, EXACT)
    # AMC release 16:00 ET = 21:00Z in November; one baseline row issued at 21:30Z
    late = next(r for r in fc if r["event_id"] == "E05" and r["source"] == "HIST_BASELINE")
    late["issued_at"] = f"{late['release_date']} 21:30:00+00:00"
    c4 = P.promotion_check(fc, rz, pseudo_prospective_from=START.isoformat())["models"]["agent-x"]["criteria"]["C4"]
    assert c4["status"] == P.NOT_EVALUABLE and "segment rejected" in c4["reason"]
    assert len(c4["values"]["violations"]) == 1 and c4["values"]["violations"][0].startswith("E05/HIST_BASELINE")
    # the same row before the cutoff does not touch the segment
    c4 = P.promotion_check(fc, rz, pseudo_prospective_from=(START + timedelta(days=6)).isoformat()
                           )["models"]["agent-x"]["criteria"]["C4"]
    assert c4["status"] == P.NOT_MET and c4["n"] == 6 and "violations" not in c4["values"]


def test_pseudo_prospective_bmo_same_day_issuance_is_after_release():
    fc, rz = cohort(12, EXACT, release_class="BMO")   # issued 09:00 ET on a BMO release day
    c4 = P.promotion_check(fc, rz, pseudo_prospective_from=START.isoformat())["models"]["agent-x"]["criteria"]["C4"]
    assert c4["status"] == P.NOT_EVALUABLE and len(c4["values"]["violations"]) == 24


# CLI ---------------------------------------------------------------------------------------------------------

def _write(path, rows):
    with open(path, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0]))
        w.writeheader()
        w.writerows(rows)


def test_cli_writes_json_and_markdown(tmp_path, capsys):
    fc, rz = cohort(12, EXACT)
    _write(tmp_path / "f.csv", fc)
    _write(tmp_path / "r.csv", rz)
    ns = argparse.Namespace(forecasts=str(tmp_path / "f.csv"), realized=str(tmp_path / "r.csv"),
                            pseudo_prospective_from=START.isoformat(), out=str(tmp_path / "out"),
                            runs_dir=tmp_path / "runs")
    assert P.cli(ns, None) == 0
    doc = json.loads((tmp_path / "out" / "promotion.json").read_text())
    assert doc["c4_mode"] == P.PSEUDO_MODE
    assert doc["models"]["agent-x"]["criteria"]["C4"]["status"] == P.MET
    md = (tmp_path / "out" / "promotion.md").read_text()
    assert "pseudo-prospective (historical, post-model-cutoff)" in md and "never truly prospective" in md
    assert "| agent-x |" in capsys.readouterr().out
    ns.out = None
    assert P.cli(ns, None) == 0
    assert len(list((tmp_path / "runs").glob("promotion-*/promotion.json"))) == 1
