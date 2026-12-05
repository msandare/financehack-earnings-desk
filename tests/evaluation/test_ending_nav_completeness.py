"""18.5: ROI uses the ending NAV; a mark missing only at an intermediate grid point must not void it."""
from __future__ import annotations

import csv

from desk.contracts.fixture import load_fixture
from desk.evaluation.scorecard import evaluate_run
from desk.execution.engine import run_replay
from desk.execution.outputs import write_replay_outputs


def test_intermediate_missing_mark_keeps_roi(tmp_path):
    fx = load_fixture("WF-0")
    res = run_replay(fx.plans, fx.quotes, fx.config, run_id=fx.run_id, mode="FIXTURE", events=fx.events)
    write_replay_outputs(res, tmp_path)
    nav = tmp_path / "nav.csv"
    rows = list(csv.DictReader(nav.open()))
    acct = "THROUGH:CHALLENGER"
    mine = [i for i, r in enumerate(rows) if r["account_id"] == acct]
    assert len(mine) >= 2
    rows[mine[0]]["nav_complete"] = "false"               # intermediate point only
    with nav.open("w", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=list(rows[0].keys()))
        w.writeheader()
        w.writerows(rows)
    card = evaluate_run(tmp_path, fx.config, events=fx.events)
    a = card["accounts"][acct]
    assert a["nav_complete"] is True and a["intermediate_marks_missing"] == 1
    assert str(a["trading_roi_pct"]) == "0.5976"
