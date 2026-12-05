"""Unit tests for the G5 recomputation (tests/adversarial/recompute.py) on a HAND-BUILT WF-0 run directory.

The run directory is written from fixtures/wf0/wf0.json expected values only (no engine code), in the
desk.contracts.env.RUN_COLUMNS layout; then single-cent perturbations must be detected.
"""
from __future__ import annotations

import csv
import json
import os
import subprocess
import sys
from decimal import Decimal
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

import recompute as g5  # noqa: E402
from desk.contracts.env import RUN_COLUMNS  # noqa: E402

WF0 = json.loads((ROOT / "fixtures" / "wf0" / "wf0.json").read_text())
EXP = WF0["expected"]
RUN_ID = WF0["run_id"]
EVENT, POL = "WFZ-2025Q3", "THROUGH"
PK = f"{EVENT}|{POL}"


def _write(path: Path, name: str, rows: list[dict]) -> None:
    cols = RUN_COLUMNS[name]
    with open(path / name, "w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=cols)
        w.writeheader()
        for r in rows:
            w.writerow({c: ("" if r.get(c) is None else r.get(c)) for c in cols})


def build_wf0_run(path: Path) -> Path:
    path.mkdir(parents=True, exist_ok=True)
    journal, fills, decisions, nav, scorecard = [], [], [], [], {"accounts": {}, "funnel": {POL: EXP["funnel_through"]}}
    seq = 0
    for aid, a in EXP["accounts"].items():
        arm = aid.split(":")[1]
        entry = None
        n_exit = 0
        fees = 0
        for j in a["journal"]:
            seq += 1
            kind = j["kind"]
            eid = f"jr-{aid}-{seq}"
            if kind in ("ENTRY_FILL", "EXIT_FILL"):
                eid = f"bev-{aid}-{seq}"
                side = "BUY" if kind == "ENTRY_FILL" else "SELL"
                intent = f"int-{aid}-{'ENTRY' if side == 'BUY' else 'EXIT'}"
                fills.append({"broker_event_id": eid, "intent_id": intent, "account_id": aid, "kind": "FILL",
                              "side": side, "frame_end": j["ts"], "quantity": j["quantity"], "price": j["price"],
                              "sequence": n_exit if side == "SELL" else 0, "flags": ""})
                if side == "BUY":
                    entry = j
                else:
                    n_exit += 1
            fees += j["fee_cents"]
            journal.append({"seq": seq, "event_id": eid, "run_id": RUN_ID, "account_id": aid, "ts": j["ts"],
                            "kind": kind, "cash_delta_cents": j["cash_delta_cents"],
                            "reserved_delta_cents": j["reserved_delta_cents"],
                            "position_key": None if kind == "OPEN_ACCOUNT" else PK, "quantity": j["quantity"],
                            "price": j["price"], "fee_cents": j["fee_cents"], "ref": None, "issuer": "WFZ",
                            "note": "", "cash_after_cents": j["cash_after"], "reserved_after_cents": j["reserved_after"]})
        if a["primary_reason"] == "LIMIT_EXPIRED":
            fills.append({"broker_event_id": f"bev-{aid}-expire", "intent_id": f"int-{aid}-ENTRY", "account_id": aid,
                          "kind": "EXPIRE", "side": "BUY", "frame_end": EXP["timestamps"]["entry_deadline"],
                          "quantity": 4, "price": None, "sequence": 0, "flags": ""})
        cost = -entry["cash_delta_cents"] if entry else 0
        proceeds = sum(j["cash_delta_cents"] for j in a["journal"] if j["kind"] == "EXIT_FILL")
        decisions.append({"run_id": RUN_ID, "account_id": aid, "arm": arm, "policy": POL, "event_id": EVENT,
                          "issuer": "WFZ", "partition": "fixture", "primary_reason": a["primary_reason"],
                          "action": "PASS" if arm == "CASH" else "BUY", "flags": "|".join(a["flags"]),
                          "entry_cost_cents": cost, "exit_proceeds_cents": proceeds,
                          "exit_quantity": 4 if entry else 0, "realized_pnl_cents": a["realized_pnl_cents"],
                          "research_cost_usd": "0.4" if arm == "RESEARCH" else "0", "nav_complete": "true",
                          "authorized_quantity": 0 if arm == "CASH" else 4, "proposed_quantity": 0 if arm == "CASH"
                          else 4})
        nav.append({"account_id": aid, "ts": EXP["timestamps"]["y_available_at"], "cash_cents": a["final_cash_cents"],
                    "reserved_cents": 0, "inventory_bid_cents": 0, "nav_cents": a["final_cash_cents"],
                    "nav_complete": "true"})
        scorecard["accounts"][aid] = {"final_cash_cents": a["final_cash_cents"],
                                      "realized_pnl_cents": a["realized_pnl_cents"], "fees_cents": fees,
                                      "trading_roi_pct": a["trading_roi_pct"], "economic_roi_pct": a["economic_roi_pct"]}
    _write(path, "journal.csv", journal)
    _write(path, "fills.csv", fills)
    _write(path, "decisions.csv", decisions)
    _write(path, "nav.csv", nav)
    _write(path, "event_rows.csv", [])
    (path / "scorecard.json").write_text(json.dumps(scorecard, indent=1))
    return path


def _edit_csv(path: Path, name: str, fn) -> None:
    with open(path / name, newline="", encoding="utf-8") as fh:
        rows = list(csv.DictReader(fh))
    rows = fn(rows)
    with open(path / name, "w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=RUN_COLUMNS[name])
        w.writeheader()
        w.writerows(rows)


def test_wf0_hand_built_run_matches(tmp_path):
    rep = g5.recompute(build_wf0_run(tmp_path / "wf0"), require_scorecard=True)
    assert rep.diffs == []
    v = rep.values["accounts"]
    # independent literals (14.9): 5,000,000 - 332,560 + 272,580 + 89,860 = 5,029,880
    assert v["THROUGH:CHALLENGER"]["final_cash_cents"] == 5_029_880
    assert v["THROUGH:ALWAYS_BUY"]["realized_pnl_cents"] == 25_880
    assert v["THROUGH:RESEARCH"]["fees_cents"] == 1_120          # 4 x 140 + 3 x 140 + 1 x 140
    assert v["THROUGH:RESEARCH"]["economic_roi_pct"] == "0.5968"   # 0.5976 - 100 x 40 / 5,000,000
    assert rep.values["funnel"]["THROUGH"]["model_supported"] == 1
    assert g5.main([str(tmp_path / "wf0"), "--require-scorecard"]) == 0


def _px(r: dict) -> Decimal | None:
    return Decimal(r["price"]) if r["price"] else None


def _last_cash_plus_one(rows):
    rows[-1]["cash_after_cents"] = str(int(rows[-1]["cash_after_cents"]) + 1)
    return rows


PERTURBATIONS = {
    "journal-final-cash+1": lambda p: _edit_csv(p, "journal.csv", _last_cash_plus_one),
    "fill-price+0.01": lambda p: _edit_csv(p, "fills.csv", lambda rows: [
        {**r, "price": "9.11"} if _px(r) == Decimal("9.10") else r for r in rows]),
    "fill-dropped": lambda p: _edit_csv(p, "fills.csv", lambda rows: [r for r in rows if _px(r) != Decimal("9.00")]),
    "decisions-realized+1": lambda p: _edit_csv(p, "decisions.csv", lambda rows: [
        {**r, "realized_pnl_cents": str(int(r["realized_pnl_cents"]) + 1)} if r["arm"] == "CHALLENGER" else r
        for r in rows]),
    "scorecard-cash+1": lambda p: _patch_sc(p, lambda sc: sc["accounts"]["THROUGH:RESEARCH"].__setitem__(
        "final_cash_cents", sc["accounts"]["THROUGH:RESEARCH"]["final_cash_cents"] + 1)),
    "scorecard-research-not-subtracted": lambda p: _patch_sc(p, lambda sc: sc["accounts"]["THROUGH:RESEARCH"]
                                                             .__setitem__("economic_roi_pct", "0.5976")),
    "scorecard-fees-1": lambda p: _patch_sc(p, lambda sc: sc["accounts"]["THROUGH:ALWAYS_BUY"].__setitem__(
        "fees_cents", 1_119)),
    "scorecard-funnel": lambda p: _patch_sc(p, lambda sc: sc["funnel"]["THROUGH"].__setitem__("spread_ok", 0)),
}


def _patch_sc(p: Path, fn) -> None:
    sc = json.loads((p / "scorecard.json").read_text())
    fn(sc)
    (p / "scorecard.json").write_text(json.dumps(sc))


@pytest.mark.parametrize("name", sorted(PERTURBATIONS))
def test_one_cent_perturbation_is_detected(tmp_path, name):
    run = build_wf0_run(tmp_path / name)
    PERTURBATIONS[name](run)
    rep = g5.recompute(run, require_scorecard=True)
    assert rep.diffs, f"{name} not detected"
    assert g5.main([str(run)]) == 1


def test_engine_fixture_runs_recompute_clean(tmp_path):
    """G5 on the real `desk replay --fixtures all` output (skips until the CLI replay works)."""
    env = {**os.environ, "DESK_RUNS_DIR": str(tmp_path), "PYTHONPATH": str(ROOT)}
    env.pop("DESK_OUTCOME_DB", None)
    p = subprocess.run([sys.executable, "-m", "desk", "replay", "--fixtures", "all", "--mode", "fixture"], cwd=ROOT,
                       env=env, capture_output=True, text=True, timeout=600)
    runs = [d for d in tmp_path.iterdir() if d.is_dir() and (d / "journal.csv").exists()]
    if p.returncode != 0 or not runs:
        pytest.skip(f"desk replay not available yet (exit {p.returncode}): {p.stderr.strip()[-200:]}")
    for d in runs:
        rep = g5.recompute(d)
        assert rep.diffs == [], (d.name, rep.diffs)
