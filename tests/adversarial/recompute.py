"""G5 independent recomputation (TDD 19.7, 17.4 step 2, 10.5, 18.5, 18.6). Owner: A13.

Given a run directory (desk.contracts.env.RUN_COLUMNS files), recompute from fills.csv alone each account's final
cash, realized P&L, fees, trading ROI and economic ROI, plus the population-funnel denominators from decisions.csv,
and diff them against journal.csv, decisions.csv and scorecard.json. Any 1-cent difference exits non-zero.

This file deliberately uses no desk money/state/evaluation code: only the config loader (C0, F_side) and the
fixture registry (to find the mandate of a fixture run). Arithmetic is integer cents:
    BUY  fill: cash -= q x (100 x A) + q x F_side          SELL fill: cash += q x (100 x B) - q x F_side
    realized(position) = proceeds - cost x sold / bought  (cost per package is exact: 100 A + F_side)
    trading ROI % = 100 x (ending NAV - C0) / C0           economic ROI % = trading - 100 x research / C0

Usage:
    uv run python tests/adversarial/recompute.py RUN_DIR [RUN_DIR ...] [--require-scorecard] [--overrides JSON]
    uv run python tests/adversarial/recompute.py --all runs/          # every run directory under runs/
"""
from __future__ import annotations

import argparse
import csv
import json
import sys
from collections import defaultdict
from dataclasses import dataclass, field
from decimal import ROUND_HALF_EVEN, Decimal
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from desk.contracts.config import Config, load_config  # noqa: E402

FUNDED = ("CASH", "ALWAYS_BUY", "PRICE_ONLY", "CHALLENGER", "RESEARCH")
FORECASTING = ("PRICE_ONLY", "CHALLENGER", "RESEARCH")
# Funnel stages (18.3) and the opportunity-level primary reasons (11.3) that remove an event at each stage.
STAGES: list[tuple[str, set[str]]] = [
    ("expected_releases", set()),
    ("schedule_recovered", {"NO_ADVANCE_SCHEDULE"}),
    ("timing_confirmed_or_inferred", set()),      # UNCONFIRMED timing is reported as NO_ADVANCE_SCHEDULE (3.4)
    ("session_supported", {"SESSION_UNSUPPORTED"}),
    ("definitions_standard", {"NO_DEFINITION", "NONSTANDARD_DELIVERABLE", "NO_EXPIRY"}),
    ("matched_t0_frame", {"NO_SPOT", "NO_MATCHED_FRAME"}),
    ("spread_ok", {"EXCESS_SPREAD"}),
]
ELIGIBILITY = set().union(*(s for _, s in STAGES))


@dataclass
class Position:
    bought: int = 0
    sold: int = 0
    cost_cents: int = 0
    proceeds_cents: int = 0


@dataclass
class Account:
    run_id: str
    account_id: str
    c0_cents: int
    fee_cents_per_pkg: int
    cash_cents: int = 0
    fees_cents: int = 0
    positions: dict = field(default_factory=lambda: defaultdict(Position))

    @property
    def realized_cents(self) -> int:
        tot = 0
        for p in self.positions.values():
            if p.sold:
                tot += p.proceeds_cents - _alloc(p.cost_cents, p.sold, p.bought)
        return tot

    @property
    def open_cost_cents(self) -> int:
        return sum(p.cost_cents - _alloc(p.cost_cents, p.sold, p.bought) for p in self.positions.values())

    @property
    def open_quantity(self) -> int:
        return sum(p.bought - p.sold for p in self.positions.values())


def _alloc(cost: int, sold: int, bought: int) -> int:
    if bought == 0:
        return 0
    if (cost * sold) % bought:
        raise ValueError(f"cost basis {cost} not divisible into {sold}/{bought} packages")
    return cost * sold // bought


def _cents(usd: Decimal) -> int:
    q = usd * 100
    if q != q.to_integral_value():
        raise ValueError(f"{usd} is not a whole number of cents")
    return int(q)


def _int(v: str | None) -> int:
    return 0 if v in (None, "") else int(Decimal(v))


def _dec(v) -> Decimal | None:
    return None if v in (None, "") else Decimal(str(v))


def _read(path: Path) -> list[dict]:
    if not path.exists():
        return []
    with open(path, newline="", encoding="utf-8") as fh:
        return list(csv.DictReader(fh))


def config_for(run_id: str, run_dir: Path, overrides: dict | None) -> Config:
    if overrides:
        return load_config().with_overrides(overrides)
    try:
        from desk.contracts.fixture import all_fixture_ids, load_fixture
        for fid in all_fixture_ids():
            fx = load_fixture(fid)
            if fx.run_id == run_id:
                return fx.config
    except Exception:  # noqa: BLE001 - fixture registry is optional here
        pass
    return load_config()


class Report:
    def __init__(self, run_dir: Path):
        self.run_dir = run_dir
        self.diffs: list[str] = []
        self.notes: list[str] = []
        self.values: dict = {}

    def diff(self, what: str, mine, theirs) -> None:
        self.diffs.append(f"{what}: recomputed {mine} != recorded {theirs}")

    def eq(self, what: str, mine, theirs) -> None:
        if mine != theirs:
            self.diff(what, mine, theirs)


def _roi_matches(exact: Decimal, recorded) -> bool:
    rec = _dec(recorded)
    if rec is None:
        return False
    exp = rec.as_tuple().exponent
    q = Decimal(1).scaleb(exp if isinstance(exp, int) else -6)
    return exact.quantize(q, rounding=ROUND_HALF_EVEN) == rec or exact == rec


def recompute(run_dir: Path, *, overrides: dict | None = None, require_scorecard: bool = False) -> Report:
    rep = Report(run_dir)
    fills = _read(run_dir / "fills.csv")
    journal = sorted(_read(run_dir / "journal.csv"), key=lambda r: _int(r.get("seq")))
    decisions = _read(run_dir / "decisions.csv")
    nav = _read(run_dir / "nav.csv")
    if not (run_dir / "fills.csv").exists() or not (run_dir / "journal.csv").exists():
        rep.diffs.append("fills.csv and journal.csv are required")
        return rep
    run_ids = sorted({r["run_id"] for r in journal if r.get("run_id")} | {r["run_id"] for r in decisions
                                                                          if r.get("run_id")})
    if len(run_ids) > 1:
        rep.diffs.append(f"more than one run_id in one run directory: {run_ids}")
        return rep
    run_id = run_ids[0] if run_ids else run_dir.name
    cfg = config_for(run_id, run_dir, overrides)
    c0 = _cents(cfg.mandate.starting_equity_usd)
    fee = _cents(cfg.mandate.fee_side_usd)
    rep.values["run_id"], rep.values["c0_cents"], rep.values["fee_side_cents"] = run_id, c0, fee

    # journal fill rows by broker_event_id (= journal event_id) give each fill its opportunity
    jfill = {}
    for r in journal:
        if r["kind"] in ("ENTRY_FILL", "EXIT_FILL"):
            if r["event_id"] in jfill:
                rep.diffs.append(f"journal fill {r['event_id'][:12]} appears twice")
            jfill[r["event_id"]] = r

    accounts: dict[str, Account] = {}
    for aid in sorted({r["account_id"] for r in journal} | {r["account_id"] for r in fills}
                      | {r["account_id"] for r in decisions}):
        accounts[aid] = Account(run_id, aid, c0, fee, cash_cents=c0)

    seen = set()
    for f in fills:
        if f["kind"] != "FILL":
            continue
        bid = f["broker_event_id"]
        if bid in seen:
            rep.diffs.append(f"fill {bid[:12]} duplicated in fills.csv")
            continue
        seen.add(bid)
        a = accounts[f["account_id"]]
        q, px = _int(f["quantity"]), Decimal(f["price"])
        gross = q * _cents(px * 100)            # q x 100 x price, in cents
        fees = q * fee
        jr = jfill.get(bid)
        if jr is None:
            rep.diffs.append(f"{a.account_id}: fill {bid[:12]} ({f['side']} {q} @ {px}) has no journal row")
            pos_key = f"?{f['intent_id']}"
        else:
            pos_key = jr.get("position_key") or f"?{f['intent_id']}"
        pos = a.positions[pos_key]
        if f["side"] == "BUY":
            delta = -(gross + fees)
            pos.bought += q
            pos.cost_cents += gross + fees
        else:
            delta = gross - fees
            pos.sold += q
            pos.proceeds_cents += gross - fees
            if pos.sold > pos.bought:
                rep.diffs.append(f"{a.account_id} {pos_key}: sold {pos.sold} > owned {pos.bought}")
        a.cash_cents += delta
        a.fees_cents += fees
        if jr is not None:
            rep.eq(f"{a.account_id} journal cash_delta for fill {bid[:12]}", delta, _int(jr["cash_delta_cents"]))
            rep.eq(f"{a.account_id} journal fee_cents for fill {bid[:12]}", fees, _int(jr["fee_cents"]))
            rep.eq(f"{a.account_id} journal quantity for fill {bid[:12]}", q, _int(jr["quantity"]))
    for bid, jr in jfill.items():
        if bid not in seen:
            rep.diffs.append(f"{jr['account_id']}: journal {jr['kind']} {bid[:12]} has no FILL in fills.csv")

    # ------------------------------------------------------------------ journal.csv
    for aid, a in accounts.items():
        rows = [r for r in journal if r["account_id"] == aid]
        if not rows:
            rep.diffs.append(f"{aid}: no journal rows")
            continue
        opens = [r for r in rows if r["kind"] == "OPEN_ACCOUNT"]
        rep.eq(f"{aid} OPEN_ACCOUNT count", 1, len(opens))
        if opens:
            rep.eq(f"{aid} starting equity", c0, _int(opens[0]["cash_delta_cents"]))
        cash = res = 0
        for r in rows:
            cash += _int(r["cash_delta_cents"])
            res += _int(r["reserved_delta_cents"])
            if (cash, res) != (_int(r["cash_after_cents"]), _int(r["reserved_after_cents"])):
                rep.diff(f"{aid} running balance at seq {r['seq']}", (cash, res),
                         (_int(r["cash_after_cents"]), _int(r["reserved_after_cents"])))
                break
            if cash < 0 or cash - res < 0:
                rep.diffs.append(f"{aid}: negative cash/available at seq {r['seq']} ({cash}, {cash - res})")
        rep.eq(f"{aid} final cash (journal.csv)", a.cash_cents, _int(rows[-1]["cash_after_cents"]))
        rep.eq(f"{aid} final reserved (journal.csv)", 0, _int(rows[-1]["reserved_after_cents"]))
        rep.eq(f"{aid} fees (journal.csv)", a.fees_cents, sum(_int(r["fee_cents"]) for r in rows))

    # ------------------------------------------------------------------ decisions.csv
    for aid, a in accounts.items():
        drows = [d for d in decisions if d["account_id"] == aid]
        if drows:
            rep.eq(f"{aid} realized P&L (decisions.csv)", a.realized_cents,
                   sum(_int(d["realized_pnl_cents"]) for d in drows))
        for d in drows:
            pk = f"{d['event_id']}|{d['policy']}"
            p = a.positions.get(pk)
            if p is None:
                if _int(d["entry_cost_cents"]) or _int(d["exit_proceeds_cents"]):
                    rep.diffs.append(f"{aid} {pk}: decisions.csv shows cash flows but no fills")
                continue
            rep.eq(f"{aid} {pk} entry_cost_cents", p.cost_cents, _int(d["entry_cost_cents"]))
            rep.eq(f"{aid} {pk} exit_proceeds_cents", p.proceeds_cents, _int(d["exit_proceeds_cents"]))
            rep.eq(f"{aid} {pk} exit_quantity", p.sold, _int(d["exit_quantity"]))

    # ------------------------------------------------------------------ ROI (18.5, 18.6)
    for aid, a in accounts.items():
        navs = sorted((r for r in nav if r["account_id"] == aid), key=lambda r: r["ts"])
        complete = a.open_quantity == 0
        inventory = 0 if complete else (_int(navs[-1]["inventory_bid_cents"]) if navs else 0)
        end_nav = a.cash_cents + inventory
        troi = Decimal(100) * Decimal(end_nav - c0) / Decimal(c0)
        research = sum(((_dec(d["research_cost_usd"]) or Decimal(0)) for d in decisions
                        if d["account_id"] == aid and d.get("arm") == "RESEARCH"), Decimal(0))
        eroi = troi - Decimal(100) * Decimal(_cents(research)) / Decimal(c0)
        rep.values.setdefault("accounts", {})[aid] = {
            "final_cash_cents": a.cash_cents, "realized_pnl_cents": a.realized_cents, "fees_cents": a.fees_cents,
            "open_cost_basis_cents": a.open_cost_cents, "nav_complete": complete,
            "trading_roi_pct": str(troi.normalize()), "economic_roi_pct": str(eroi.normalize()),
            "research_cost_cents": _cents(research)}
        # 10.7 invariant 2: C0 + realized = cash + open cost basis
        rep.eq(f"{aid} invariant C0 + realized = cash + open cost basis", c0 + a.realized_cents,
               a.cash_cents + a.open_cost_cents)
        if navs:
            rep.eq(f"{aid} nav_complete (nav.csv last row)", complete,
                   navs[-1]["nav_complete"].strip().lower() == "true")

    # ------------------------------------------------------------------ funnel (18.3)
    funnel: dict[str, dict[str, int]] = {}
    for pol in sorted({d["policy"] for d in decisions}):
        ev = defaultdict(list)
        for d in decisions:
            if d["policy"] == pol and d.get("arm") in FUNDED:
                ev[d["event_id"]].append(d)
        alive = set(ev)
        counts = {}
        for stage, reasons in STAGES:
            alive = {e for e in alive if not any(r["primary_reason"] in reasons for r in ev[e])}
            counts[stage] = len(alive)
        alive = {e for e in alive if any(r["primary_reason"] not in ELIGIBILITY | {"UNAFFORDABLE"}
                                         for r in ev[e] if r["arm"] != "CASH")}
        counts["affordable"] = len(alive)
        alive = {e for e in alive if any(r["primary_reason"] not in ELIGIBILITY | {"UNAFFORDABLE",
                                                                                    "INSUFFICIENT_SUPPORT"}
                                         for r in ev[e] if r["arm"] in FORECASTING)}
        counts["model_supported"] = len(alive)
        funnel[pol] = counts
    rep.values["funnel"] = funnel

    # ------------------------------------------------------------------ scorecard.json
    sc_path = run_dir / "scorecard.json"
    if not sc_path.exists():
        (rep.diffs if require_scorecard else rep.notes).append("scorecard.json absent: scorecard diff skipped")
        return rep
    sc = json.loads(sc_path.read_text())
    sc_accts = sc.get("accounts", {})
    if isinstance(sc_accts, list):
        sc_accts = {x.get("account_id"): x for x in sc_accts}
    for aid, mine in rep.values.get("accounts", {}).items():
        theirs = sc_accts.get(aid)
        if theirs is None:
            rep.diffs.append(f"{aid}: missing from scorecard.json accounts")
            continue
        for k in ("final_cash_cents", "realized_pnl_cents", "fees_cents"):
            if k in theirs:
                rep.eq(f"{aid} {k} (scorecard.json)", mine[k], _int(str(theirs[k])))
            elif require_scorecard:
                rep.diffs.append(f"{aid}: scorecard.json lacks {k}")
        for k in ("trading_roi_pct", "economic_roi_pct"):
            if k in theirs and theirs[k] is not None:
                if not _roi_matches(Decimal(mine[k]), theirs[k]):
                    rep.diff(f"{aid} {k} (scorecard.json)", mine[k], theirs[k])
            elif require_scorecard and mine["nav_complete"]:
                rep.diffs.append(f"{aid}: scorecard.json lacks {k}")
    sc_funnel = sc.get("funnel") or {}
    for pol, counts in funnel.items():
        theirs = sc_funnel.get(pol) or sc_funnel.get(pol.lower()) or sc.get(f"funnel_{pol.lower()}")
        if not theirs:
            if require_scorecard:
                rep.diffs.append(f"scorecard.json lacks funnel for {pol}")
            continue
        for stage, n in counts.items():
            if stage in theirs:
                rep.eq(f"funnel {pol} {stage} (scorecard.json)", n, _int(str(theirs[stage])))
    return rep


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("run_dirs", nargs="*", type=Path)
    ap.add_argument("--all", type=Path, help="recompute every run directory under this folder")
    ap.add_argument("--require-scorecard", action="store_true")
    ap.add_argument("--overrides", help="JSON config overrides (mandate etc.) when the run is not a known fixture")
    ap.add_argument("--json", action="store_true", help="print recomputed values as JSON")
    args = ap.parse_args(argv)
    dirs = list(args.run_dirs)
    if args.all:
        dirs += sorted(p for p in args.all.iterdir() if p.is_dir() and (p / "journal.csv").exists())
    if not dirs:
        ap.error("no run directory given")
    overrides = json.loads(args.overrides) if args.overrides else None
    bad = 0
    for d in dirs:
        rep = recompute(d.resolve(), overrides=overrides, require_scorecard=args.require_scorecard)
        status = "MATCH" if not rep.diffs else f"DIFF ({len(rep.diffs)})"
        print(f"G5 recompute {d}: {status}")
        for line in rep.diffs:
            print(f"  DIFF {line}")
        for line in rep.notes:
            print(f"  note {line}")
        if args.json:
            print(json.dumps(rep.values, indent=1, sort_keys=True))
        else:
            for aid, v in sorted(rep.values.get("accounts", {}).items()):
                print(f"  {aid:<24} cash {v['final_cash_cents']:>10}  realized {v['realized_pnl_cents']:>8}  fees "
                      f"{v['fees_cents']:>6}  trading {v['trading_roi_pct']}%  economic {v['economic_roi_pct']}%"
                      + ("" if v["nav_complete"] else "  (NAV incomplete)"))
            for pol, c in rep.values.get("funnel", {}).items():
                print(f"  funnel {pol}: " + " -> ".join(f"{k} {n}" for k, n in c.items()))
        bad += bool(rep.diffs)
    return 1 if bad else 0


if __name__ == "__main__":
    raise SystemExit(main())
