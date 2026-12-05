"""Hand-made WF-0 run directory for inspector tests (A11).

The replay engine (A8) is written in parallel, so this builds the run files A8 will write for WF-0 directly from
fixtures/wf0/wf0.json: the plan, the hand-computed expected journals, fills and ROI. Columns follow
desk.contracts.env.RUN_COLUMNS exactly (Decimal -> canonical string, datetime -> canonical UTC, tuples '|'-joined,
bool -> 'true'/'false').
"""
from __future__ import annotations

import csv
import json
from pathlib import Path

from desk.contracts.canonical import broker_event_id, intent_id, make_id, parse_dt
from desk.contracts.env import RUN_COLUMNS, RUN_FILES
from desk.contracts.fixture import WF0_PATH

T0 = "2025-10-27T19:45:00.000000Z"
EXIT_FRAMES = ("2025-10-28T14:01:00.000000Z", "2025-10-28T14:02:00.000000Z")


def _write_csv(path: Path, name: str, rows: list[dict]) -> None:
    cols = RUN_COLUMNS[name]
    with open(path / name, "w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=cols)
        w.writeheader()
        for r in rows:
            assert set(r) == set(cols), (name, set(r) ^ set(cols))
            w.writerow(r)


def make_wf0_run(root: Path, *, payload: str | None = None, scorecard: bool = True,
                 move_forecasts_parquet: bool = False) -> Path:
    """Write runs/<run_id>/ for WF-0. ``payload`` is injected into issuer, a journal note and a flag."""
    raw = json.loads(WF0_PATH.read_text())
    plan = json.loads(json.dumps(raw["plans"][0]))
    exp = raw["expected"]
    run_id = raw["run_id"]
    rd = Path(root) / run_id
    rd.mkdir(parents=True, exist_ok=True)
    event_id, policy = plan["event_id"], plan["policy"]
    issuer = payload if payload else plan["issuer"]
    plan["issuer"] = issuer
    if payload:
        plan["flags"] = [*plan["flags"], payload]
    pkey = f"{event_id}|{policy}"
    leg_ids = [leg["instrument_id"] for leg in plan["legs"]]

    card = {
        "run_id": run_id, "mode": "FIXTURE", "created_at": "2026-12-05T17:00:00.000000Z", "git_sha": "0" * 40,
        "config_hash": "c" * 64, "data_manifest_hash": None,
        "model_artifact_ids": plan["snapshot"]["model_ids"],
        "adapters": {"quotes": {"impl": "fixture", "durable": False},
                     "run_files": {"impl": "run directory", "durable": True}},
        "provider_costs_usd": {"llm": "0.45"},
        "sponsors": {"mongodb": {"enabled": False, "active": False, "plan": "M10", "version": None, "usage": {}}},
        "sealed_hashes": {}, "sealed_at": None, "notes": payload or "",
    }
    (rd / RUN_FILES["run_card"]).write_text(json.dumps(card, indent=2), encoding="utf-8")
    (rd / RUN_FILES["opportunities"]).write_text(json.dumps(plan, sort_keys=True) + "\n", encoding="utf-8")

    decisions, journal, fills, nav, event_rows = [], [], [], [], []
    seq = 0
    for ad in plan["arm_decisions"]:
        acct, arm = ad["account_id"], ad["arm"]
        ea = exp["accounts"][acct]
        entry_int = intent_id(run_id, acct, event_id, policy, leg_ids, "ENTRY")
        exit_int = intent_id(run_id, acct, event_id, policy, leg_ids, "EXIT")
        entry = next((j for j in ea["journal"] if j["kind"] == "ENTRY_FILL"), None)
        exits = [j for j in ea["journal"] if j["kind"] == "EXIT_FILL"]
        exit_seq = 0
        for j in ea["journal"]:
            seq += 1
            kind, ts = j["kind"], j["ts"]
            ref, jid = "", make_id(run_id, acct, kind, ts, seq)
            if kind == "ENTRY_FILL":
                jid = ref = broker_event_id(run_id, entry_int, parse_dt(ts), 0)
                fills.append({"broker_event_id": jid, "intent_id": entry_int, "account_id": acct, "kind": "FILL",
                              "side": "BUY", "frame_end": ts, "quantity": j["quantity"], "price": j["price"],
                              "sequence": 0, "flags": ""})
            elif kind == "EXIT_FILL":
                exit_seq += 1
                jid = ref = broker_event_id(run_id, exit_int, parse_dt(ts), exit_seq)
                fills.append({"broker_event_id": jid, "intent_id": exit_int, "account_id": acct, "kind": "FILL",
                              "side": "SELL", "frame_end": ts, "quantity": j["quantity"], "price": j["price"],
                              "sequence": exit_seq, "flags": ""})
            elif kind in ("RESERVE", "RELEASE"):
                ref = entry_int
                if kind == "RELEASE" and entry is None:  # unfilled entry: the order expired at the deadline
                    fills.append({"broker_event_id": broker_event_id(run_id, entry_int, parse_dt(ts), 0),
                                  "intent_id": entry_int, "account_id": acct, "kind": "EXPIRE", "side": "BUY",
                                  "frame_end": ts, "quantity": 0, "price": "", "sequence": 0, "flags": ""})
            elif kind == "EXIT_RESERVE":
                ref = exit_int
            journal.append({
                "seq": seq, "event_id": jid, "run_id": run_id, "account_id": acct, "ts": ts, "kind": kind,
                "cash_delta_cents": j["cash_delta_cents"], "reserved_delta_cents": j["reserved_delta_cents"],
                "position_key": "" if kind == "OPEN_ACCOUNT" else pkey, "quantity": j["quantity"],
                "price": j["price"] or "", "fee_cents": j["fee_cents"], "ref": ref,
                "issuer": "" if kind == "OPEN_ACCOUNT" else issuer,
                "note": payload if (payload and kind == "OPEN_ACCOUNT") else "",
                "cash_after_cents": j["cash_after"], "reserved_after_cents": j["reserved_after"]})

        entry_cost = -entry["cash_delta_cents"] if entry else 0
        proceeds = sum(x["cash_delta_cents"] for x in exits)
        decisions.append({
            "run_id": run_id, "account_id": acct, "arm": arm, "policy": policy, "event_id": event_id,
            "issuer": issuer, "partition": plan["partition"], "snapshot_id": plan["snapshot"]["snapshot_id"],
            "v": ad["v"] or "", "limit": ad["limit"] or "", "proposed_quantity": ad["proposed_quantity"],
            "authorized_quantity": ad["proposed_quantity"] if ad["action"] == "BUY" else 0, "action": ad["action"],
            "primary_reason": ea["primary_reason"], "flags": "|".join(ea["flags"]),
            "entry_frame": entry["ts"] if entry else "", "entry_price": entry["price"] if entry else "",
            "exit_quantity": sum(x["quantity"] for x in exits), "exit_proceeds_cents": proceeds,
            "entry_cost_cents": entry_cost, "realized_pnl_cents": ea["realized_pnl_cents"],
            "research_cost_usd": plan["research_cost_usd"] if arm == "RESEARCH" else "0",
            "nav_complete": "true" if ea["nav_complete"] else "false"})

        # observed valuation grid: decision frame t0 and the two exit frames
        def cash_at(ts: str, ea: dict = ea) -> tuple[int, int]:
            cash, res = 0, 0
            for j in ea["journal"]:
                if j["ts"] <= ts:
                    cash, res = j["cash_after"], j["reserved_after"]
            return cash, res

        held_after = {EXIT_FRAMES[0]: (entry["quantity"] - exits[0]["quantity"]) if entry else 0,
                      EXIT_FRAMES[1]: 0}
        bid_at = {EXIT_FRAMES[0]: 910, EXIT_FRAMES[1]: 900}  # package bid cents/share at the exit frames
        for ts in (T0, *EXIT_FRAMES):
            cash, res = cash_at(ts)
            inv = held_after.get(ts, 0) * 100 * bid_at.get(ts, 0)
            nav.append({"account_id": acct, "ts": ts, "cash_cents": cash, "reserved_cents": res,
                        "inventory_bid_cents": inv, "nav_cents": cash + inv, "nav_complete": "true"})

        event_rows.append({
            "account_id": acct, "arm": arm, "policy": policy, "event_id": event_id, "issuer": issuer,
            "release_date": "2025-10-27", "admitted": "true" if entry else "false",
            "closed": "true" if entry else "false", "quantity": entry["quantity"] if entry else 0,
            "pnl_cents": ea["realized_pnl_cents"], "research_cost_cents": 40 if arm == "RESEARCH" else 0,
            "r_pkg": exp["r_pkg"].get(acct, "")})

    _write_csv(rd, "decisions.csv", decisions)
    _write_csv(rd, "journal.csv", journal)
    _write_csv(rd, "fills.csv", fills)
    _write_csv(rd, "nav.csv", nav)
    _write_csv(rd, "event_rows.csv", event_rows)

    if scorecard:
        realized = exp["labels"][0]["m"]
        sc = {
            # A9 shape (desk.evaluation.scorecard): funnel[policy].primary.stages / .accounts
            "funnel": {"THROUGH": {"primary": {
                "stages": [{"stage": k, "count": v, "denominator": None} for k, v in exp["funnel_through"].items()],
                "accounts": {a: {"buy": int(v["primary_reason"] != "CASH_ACCOUNT"),
                                 "filled": int(v["primary_reason"] == "FILLED_CLOSED")}
                             for a, v in exp["accounts"].items()}}},
                "RUNUP": {"note": "no RUNUP opportunities planned in this run", "primary": None}},
            "forecast_intervals": [
                {"event_id": event_id, "source": f["source"], "quantiles": f["quantiles"], "im_f": f["im_f"],
                 "m": realized} for f in raw["move_forecasts"]],
            "wis": exp["wis"],
            "accounts": {a: {"trading_roi_pct": v["trading_roi_pct"], "economic_roi_pct": v["economic_roi_pct"]}
                         for a, v in exp["accounts"].items()},
            "verdicts": {"H3": "INCONCLUSIVE"},
        }
        (rd / RUN_FILES["scorecard_json"]).write_text(json.dumps(sc, indent=2), encoding="utf-8")
    if move_forecasts_parquet:
        import pandas as pd
        rows = [{**{k: v for k, v in f.items() if k not in ("quantiles", "evidence_ids")},
                 "quantiles": json.dumps(f["quantiles"]), "evidence_ids": "|".join(f["evidence_ids"])}
                for f in raw["move_forecasts"]]
        pd.DataFrame(rows).to_parquet(rd / RUN_FILES["move_forecasts"])
    (Path(root) / "LAST").write_text(run_id + "\n", encoding="utf-8")
    return rd
