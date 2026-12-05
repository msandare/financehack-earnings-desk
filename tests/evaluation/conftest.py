"""Hand-built run directories (RUN_COLUMNS encoding) so A9 is tested without A7/A8."""
from __future__ import annotations

from decimal import Decimal as D
from pathlib import Path

import pytest

from desk.contracts.canonical import canonical_json, to_jsonable
from desk.contracts.env import RUN_COLUMNS
from desk.contracts.fixture import load_fixture
from desk.evaluation.labels import build_labels
from desk.evaluation.rundir import write_csv

WF0_EVENT = "WFZ-2025Q3"
WF0_POS = "WFZ-2025Q3|THROUGH"


class FakeRepo:
    """Minimal Repository (put/get/find/all) over canonical-JSON dicts."""

    def __init__(self):
        self.d: dict[str, dict[str, dict]] = {}

    def put(self, collection, key, doc, *, immutable=True):
        self.d.setdefault(collection, {})[key] = doc
        return True

    def get(self, collection, key):
        return self.d.get(collection, {}).get(key)

    def find(self, collection, **equals):
        return [v for v in self.d.get(collection, {}).values() if all(v.get(k) == x for k, x in equals.items())]

    def all(self, collection):
        return list(self.d.get(collection, {}).values())


def b(x: bool) -> str:
    return "true" if x else "false"


def jrow(acct, seq, e, run_id="fixture-wf0", issuer="WFZ", pos=WF0_POS):
    return {"seq": seq, "event_id": f"{acct}-{seq}", "run_id": run_id, "account_id": acct, "ts": e["ts"],
            "kind": e["kind"], "cash_delta_cents": e["cash_delta_cents"],
            "reserved_delta_cents": e["reserved_delta_cents"],
            "position_key": pos if e["kind"] in ("ENTRY_FILL", "EXIT_FILL", "EXIT_RESERVE") else "",
            "quantity": e["quantity"], "price": e["price"] or "", "fee_cents": e["fee_cents"], "ref": "",
            "issuer": issuer, "note": "", "cash_after_cents": e["cash_after"], "reserved_after_cents": e["reserved_after"]}


def write_run(run_dir: Path, *, decisions=(), journal=(), nav=(), event_rows=(), fills=(), plans=(), card=None):
    run_dir.mkdir(parents=True, exist_ok=True)
    write_csv(run_dir / "decisions.csv", RUN_COLUMNS["decisions.csv"], list(decisions))
    write_csv(run_dir / "journal.csv", RUN_COLUMNS["journal.csv"], list(journal))
    write_csv(run_dir / "nav.csv", RUN_COLUMNS["nav.csv"], list(nav))
    write_csv(run_dir / "event_rows.csv", RUN_COLUMNS["event_rows.csv"], list(event_rows))
    write_csv(run_dir / "fills.csv", RUN_COLUMNS["fills.csv"], list(fills))
    (run_dir / "opportunities.jsonl").write_text("".join(canonical_json(p) + "\n" for p in plans))
    if card is not None:
        import json
        (run_dir / "run.json").write_text(json.dumps(card))
    return run_dir


def drow(acct, arm, *, event_id=WF0_EVENT, issuer="WFZ", policy="THROUGH", action="BUY", reason="FILLED_CLOSED",
         v="", limit="", q=4, aq=4, flags=(), entry_frame="", entry_price="", exit_q=0, proceeds=0, cost=0, pnl=0,
         research="0", nav_complete=True, run_id="fixture-wf0", partition="fixture"):
    return {"run_id": run_id, "account_id": acct, "arm": arm, "policy": policy, "event_id": event_id,
            "issuer": issuer, "partition": partition, "snapshot_id": "", "v": v, "limit": limit,
            "proposed_quantity": q, "authorized_quantity": aq, "action": action, "primary_reason": reason,
            "flags": "|".join(flags), "entry_frame": entry_frame, "entry_price": entry_price,
            "exit_quantity": exit_q, "exit_proceeds_cents": proceeds, "entry_cost_cents": cost,
            "realized_pnl_cents": pnl, "research_cost_usd": research, "nav_complete": b(nav_complete)}


@pytest.fixture
def wf0():
    return load_fixture("WF-0")


@pytest.fixture
def wf0_labels(wf0):
    return build_labels(wf0.plans, wf0.quotes, wf0.bars, wf0.config, events=wf0.events,
                        actual_releases=wf0.actual_releases)


def build_wf0_run(run_dir: Path, fx) -> Path:
    exp = fx.raw["expected"]["accounts"]
    plan = fx.plans[0]
    decs, journal, nav, erows = [], [], [], []
    by_arm = {d.arm.value: d for d in plan.arm_decisions}
    for acct, a in exp.items():
        arm = acct.split(":")[1]
        d = by_arm[arm]
        jl = a["journal"]
        for i, e in enumerate(jl, start=1):
            journal.append(jrow(acct, i, e))
        entry = next((e for e in jl if e["kind"] == "ENTRY_FILL"), None)
        exits = [e for e in jl if e["kind"] == "EXIT_FILL"]
        research = str(plan.research_cost_usd) if arm == "RESEARCH" else "0"
        decs.append(drow(acct, arm, action=d.action.value, reason=a["primary_reason"],
                         v="" if d.v is None else str(d.v), limit="" if d.limit is None else str(d.limit),
                         q=d.proposed_quantity, aq=d.proposed_quantity if d.action.value == "BUY" else 0,
                         flags=a["flags"], entry_frame=entry["ts"] if entry else "",
                         entry_price=entry["price"] if entry else "", exit_q=sum(e["quantity"] for e in exits),
                         proceeds=sum(e["cash_delta_cents"] for e in exits),
                         cost=-entry["cash_delta_cents"] if entry else 0, pnl=a["realized_pnl_cents"],
                         research=research))
        t0 = to_jsonable(plan.t0)
        nav.append({"account_id": acct, "ts": t0, "cash_cents": 5_000_000, "reserved_cents": 0,
                    "inventory_bid_cents": 0, "nav_cents": 5_000_000, "nav_complete": "true"})
        last = jl[-1]
        nav.append({"account_id": acct, "ts": last["ts"] if last["kind"] != "OPEN_ACCOUNT" else t0,
                    "cash_cents": a["final_cash_cents"], "reserved_cents": 0, "inventory_bid_cents": 0,
                    "nav_cents": a["final_cash_cents"], "nav_complete": "true"})
        filled = entry is not None
        erows.append({"account_id": acct, "arm": arm, "policy": "THROUGH", "event_id": WF0_EVENT, "issuer": "WFZ",
                      "release_date": "2025-10-27", "admitted": b(filled), "closed": b(filled),
                      "quantity": 4 if filled else 0, "pnl_cents": a["realized_pnl_cents"],
                      "research_cost_cents": 40 if arm == "RESEARCH" else 0,
                      "r_pkg": fx.raw["expected"]["r_pkg"].get(acct, "")})
    return write_run(run_dir, decisions=decs, journal=journal, nav=nav, event_rows=erows, plans=fx.plans,
                     card={"run_id": fx.run_id, "mode": "FIXTURE", "created_at": "2026-12-05T12:00:00Z"})


@pytest.fixture
def wf0_run(tmp_path, wf0):
    return build_wf0_run(tmp_path / "wf0-run", wf0)


def dec(x):
    return None if x is None else D(str(x))
