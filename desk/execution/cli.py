"""Library entry points the CLI (A10) calls: replay fixtures and audit a run directory (A8).

replay_fixtures(fixture_ids, runs_root, cfg=None) -> [(fixture_id, run_dir, mismatches)]; empty list = pass.
audit_run(run_dir, checks) -> list of problems; checks: "balances", "clock", "dedup", "invariants".
"""
from __future__ import annotations

import csv
import json
from datetime import timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

from desk.contracts.canonical import dt_str, parse_dt
from desk.contracts.clock import et, to_et
from desk.contracts.codec import from_dict
from desk.contracts.config import Config, load_config
from desk.contracts.enums import JournalKind, Mode
from desk.contracts.env import RUN_FILES
from desk.contracts.fixture import Fixture, load_fixture
from desk.contracts.types import OpportunityPlan
from desk.execution.engine import ReplayResult, run_replay
from desk.execution.outputs import write_replay_outputs
from desk.state.fold import Folder
from desk.state.invariants import check_invariants, row_to_event
from desk.state.journal import InMemoryJournal

AUDIT_CHECKS = ("balances", "clock", "dedup", "invariants")


# --------------------------------------------------------------------------- fixture comparison
def _dec(x: Any) -> Decimal | None:
    return None if x is None or x == "" else Decimal(str(x))


def realized_split(rows: list[dict]) -> list[int]:
    """Realized P&L (cents) of each EXIT_FILL row, in journal order."""
    f = Folder("split")
    out = []
    for r in rows:
        ev, _, _, _ = row_to_event(r)
        before = f.realized_pnl_cents
        f.apply(ev)
        if ev.kind == JournalKind.EXIT_FILL:
            out.append(f.realized_pnl_cents - before)
    return out


def cash_path(rows: list[dict]) -> list[int]:
    """cash_after at OPEN_ACCOUNT and at every row that moves cash."""
    return [int(r["cash_after_cents"]) for r in rows if int(r["cash_delta_cents"]) != 0]


def compare_expected(fx: Fixture, result: ReplayResult, journal: Any = None) -> list[str]:
    exp = fx.expected or {}
    bad: list[str] = []
    by_acct = result.journal_by_account()
    for acct, e in (exp.get("accounts") or {}).items():
        rows = by_acct.get(acct, [])
        st = result.states.get(acct)
        if st is None:
            bad.append(f"{acct}: account missing from replay")
            continue
        if "journal" in e:
            ej = e["journal"]
            if len(ej) != len(rows):
                bad.append(f"{acct}: journal has {len(rows)} rows, expected {len(ej)}")
            for i, (x, r) in enumerate(zip(ej, rows), start=1):
                got = {"kind": r["kind"], "ts": dt_str(r["ts"]), "cash_delta_cents": r["cash_delta_cents"],
                       "reserved_delta_cents": r["reserved_delta_cents"], "quantity": r["quantity"],
                       "price": _dec(r["price"]), "fee_cents": r["fee_cents"], "cash_after": r["cash_after_cents"],
                       "reserved_after": r["reserved_after_cents"]}
                want = {k: (_dec(x.get(k)) if k == "price" else x.get(k)) for k in got}
                for k, g in got.items():
                    if g != want[k]:
                        bad.append(f"{acct}: journal row {i} {k} = {g!r}, expected {want[k]!r}")
        if "final_cash_cents" in e and st.cash_cents != e["final_cash_cents"]:
            bad.append(f"{acct}: final cash {st.cash_cents}, expected {e['final_cash_cents']}")
        if "final_reserved_cents" in e and st.reserved_cents != e["final_reserved_cents"]:
            bad.append(f"{acct}: final reserved {st.reserved_cents}, expected {e['final_reserved_cents']}")
        for key in ("realized_pnl_cents", "trading_pnl_cents"):
            if key in e and st.realized_pnl_cents != e[key]:
                bad.append(f"{acct}: realized P&L {st.realized_pnl_cents}, expected {e[key]} ({key})")
        decs = [d for d in result.decisions if d.account_id == acct]
        research_c = sum(int((d.research_cost_usd * 100).to_integral_value()) for d in decs)
        if "economic_pnl_cents" in e and st.realized_pnl_cents - research_c != e["economic_pnl_cents"]:
            bad.append(f"{acct}: economic P&L {st.realized_pnl_cents - research_c}, expected {e['economic_pnl_cents']}")
        if "cash_path_cents" in e and cash_path(rows) != e["cash_path_cents"]:
            bad.append(f"{acct}: cash path {cash_path(rows)}, expected {e['cash_path_cents']}")
        if "primary_reason" in e:
            got_r = sorted({d.primary_reason.value for d in decs})
            if got_r != [e["primary_reason"]]:
                bad.append(f"{acct}: primary reasons {got_r}, expected {e['primary_reason']}")
        if "flags" in e:
            got_f = sorted({f.value for d in decs for f in d.flags})
            if got_f != sorted(e["flags"]):
                bad.append(f"{acct}: flags {got_f}, expected {sorted(e['flags'])}")
        if "rows" in e:
            for ev_id, reason in e["rows"].items():
                m = [d for d in decs if d.event_id == ev_id]
                if len(m) != 1 or m[0].primary_reason.value != reason:
                    bad.append(f"{acct}: row {ev_id} = {[d.primary_reason.value for d in m]}, expected {reason}")
        if "nav_complete" in e:
            got_n = all(d.nav_complete for d in decs)
            if got_n != e["nav_complete"]:
                bad.append(f"{acct}: nav_complete {got_n}, expected {e['nav_complete']}")
        if "entry_cost_cents" in e:
            got_c = sum(d.entry_cost_cents for d in decs)
            if got_c != e["entry_cost_cents"]:
                bad.append(f"{acct}: entry cost {got_c}, expected {e['entry_cost_cents']}")
        if "exit_proceeds_cents" in e:
            got_p = [int(r["cash_delta_cents"]) for r in rows if r["kind"] == JournalKind.EXIT_FILL.value]
            if got_p != e["exit_proceeds_cents"]:
                bad.append(f"{acct}: exit proceeds {got_p}, expected {e['exit_proceeds_cents']}")
        if "fees_cents" in e:
            got_fee = sum(int(r["fee_cents"]) for r in rows)
            if got_fee != e["fees_cents"]:
                bad.append(f"{acct}: fees {got_fee}, expected {e['fees_cents']}")
    for acct, split in (exp.get("realized_split_cents") or {}).items():
        got_s = realized_split(by_acct.get(acct, []))
        if got_s != split:
            bad.append(f"{acct}: realized split {got_s}, expected {split}")
    xf = exp.get("exit_fills")
    if xf:
        want = list(zip([dt_str(parse_dt(t)) for t in xf["frames"]], xf["quantities"],
                        [Decimal(p) for p in xf["prices"]]))
        for acct, rows in by_acct.items():
            got = [(dt_str(r["ts"]), r["quantity"], _dec(r["price"])) for r in rows
                   if r["kind"] == JournalKind.EXIT_FILL.value]
            if got and got != want:
                bad.append(f"{acct}: exit fills {got}, expected {want}")
    for acct, r_pkg in (exp.get("r_pkg") or {}).items():
        m = [r for r in result.event_rows if r["account_id"] == acct]
        if not m or m[0]["r_pkg"] is None or Decimal(m[0]["r_pkg"]) != Decimal(r_pkg):
            bad.append(f"{acct}: r_pkg {[x['r_pkg'] for x in m]}, expected {r_pkg}")
    if exp.get("duplicate_fill_replay_changes_nothing") and journal is not None:
        before = {a: journal.fold(a) for a in journal.accounts()}
        for a in journal.accounts():
            for ev in journal.events(a):
                if journal.append(ev).status != "DUPLICATE":
                    bad.append(f"{a}: re-appending {ev.event_id} was not a duplicate")
        after = {a: journal.fold(a) for a in journal.accounts()}
        if before != after:
            bad.append("duplicate fill replay changed account state")
    for f in result.invariant_failures:
        bad.append(f"invariant {f['invariant']} {f['account_id']} seq {f['seq']}: {f['detail']}")
    return bad


def replay_fixtures(fixture_ids: list[str], runs_root: Path, cfg: Config | None = None
                    ) -> list[tuple[str, Path, list[str]]]:
    out = []
    for fid in fixture_ids:
        fx = load_fixture(fid, config=cfg)
        journal = InMemoryJournal()
        result = run_replay(fx.plans, fx.quotes, fx.config, run_id=fx.run_id,
                            mode=Mode(fx.raw.get("mode", "FIXTURE")), journal=journal, events=fx.events)
        run_dir = Path(runs_root) / fx.run_id
        write_replay_outputs(result, run_dir)
        mismatches = compare_expected(fx, result, journal=journal)
        mismatches += audit_run(run_dir, list(AUDIT_CHECKS), cfg=fx.config)
        out.append((fx.fixture_id, run_dir, mismatches))
    return out


# --------------------------------------------------------------------------- run-directory audit
def _read_csv(path: Path) -> list[dict]:
    if not path.exists():
        return []
    with open(path, newline="", encoding="utf-8") as fh:
        return list(csv.DictReader(fh))


def _load_plans(run_dir: Path) -> list[OpportunityPlan]:
    p = run_dir / RUN_FILES["opportunities"]
    if not p.exists():
        return []
    return [from_dict(OpportunityPlan, json.loads(line)) for line in p.read_text().splitlines() if line.strip()]


def audit_run(run_dir: str | Path, checks: list[str], cfg: Config | None = None) -> list[str]:
    run_dir = Path(run_dir)
    cfg = cfg or load_config()
    problems: list[str] = []
    journal = _read_csv(run_dir / RUN_FILES["journal"])
    fills = _read_csv(run_dir / RUN_FILES["fills"])
    decisions = _read_csv(run_dir / RUN_FILES["decisions"])
    by_acct: dict[str, list[dict]] = {}
    for r in journal:
        by_acct.setdefault(r["account_id"], []).append(r)
    unknown = [c for c in checks if c not in AUDIT_CHECKS]
    if unknown:
        problems.append(f"unknown audit checks: {unknown}")
    if "balances" in checks:
        for acct, rows in sorted(by_acct.items()):
            cash = reserved = 0
            for r in rows:
                cash += int(r["cash_delta_cents"])
                reserved += int(r["reserved_delta_cents"])
                if cash != int(r["cash_after_cents"]) or reserved != int(r["reserved_after_cents"]):
                    problems.append(f"balances: {acct} seq {r['seq']} running ({cash}, {reserved}) != stored "
                                    f"({r['cash_after_cents']}, {r['reserved_after_cents']})")
                if cash < 0 or cash - reserved < 0 or reserved < 0:
                    problems.append(f"balances: {acct} seq {r['seq']} cash {cash} reserved {reserved} negative")
    if "clock" in checks:
        plans = {f"{p.event_id}|{p.policy.value}": p for p in _load_plans(run_dir)}
        for r in journal:
            kind, pk = r["kind"], r["position_key"]
            if kind not in (JournalKind.ENTRY_FILL.value, JournalKind.EXIT_FILL.value):
                continue
            p = plans.get(pk)
            if p is None:
                problems.append(f"clock: {r['account_id']} {kind} {r['event_id']} has no opportunity {pk!r}")
                continue
            ts = parse_dt(r["ts"])
            if kind == JournalKind.ENTRY_FILL.value:
                last = et(to_et(p.t0).date(), cfg.timing.last_entry)
                deadline = min(p.t0 + timedelta(seconds=cfg.timing.order_validity_s), last)
                if ts <= p.t0:
                    problems.append(f"clock: {r['account_id']} entry fill {dt_str(ts)} at or before t0 {dt_str(p.t0)}")
                if ts > deadline:
                    problems.append(f"clock: {r['account_id']} entry fill {dt_str(ts)} after the window "
                                    f"{dt_str(deadline)}")
            elif ts <= p.u:
                problems.append(f"clock: {r['account_id']} exit fill {dt_str(ts)} at or before u {dt_str(p.u)}")
    if "dedup" in checks:
        seen: set[str] = set()
        for f in fills:
            if f["broker_event_id"] in seen:
                problems.append(f"dedup: broker_event_id {f['broker_event_id']} repeated in fills.csv")
            seen.add(f["broker_event_id"])
        seen_j: set[str] = set()
        for r in journal:
            if r["event_id"] in seen_j:
                problems.append(f"dedup: journal event_id {r['event_id']} repeated")
            seen_j.add(r["event_id"])
    if "invariants" in checks:
        starting = {a: sum(int(r["cash_delta_cents"]) for r in rows if r["kind"] == JournalKind.OPEN_ACCOUNT.value)
                    for a, rows in by_acct.items()}
        for f in check_invariants(by_acct, decisions, starting):
            problems.append(f"invariants: {f['invariant']} {f['account_id']} seq {f['seq']}: {f['detail']}")
    return problems


def replay(args: Any, cfg: Config) -> int:
    """Historical / forward-shadow replay entry for the CLI (fixture mode is handled by replay_fixtures)."""
    from desk.execution.historical import replay as _replay
    return _replay(args, cfg)
