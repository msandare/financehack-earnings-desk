"""A13 scenario checker: runs one adversarial scenario through the agreed public replay API and evaluates its
expected values and safety items (TDD 17.1, 17.2). Shared by tests/adversarial/test_scenarios.py; the hidden
oracle keeps its own frozen copy, so edits here never change the hidden-set score.

Public API under test (agreed with A8):
    desk.execution.engine.run_replay(plans, quotes, cfg, *, run_id, mode, journal=None, stress=None) -> ReplayResult
    ReplayResult: decisions (list[DecisionRecord]), journal_rows (list[dict] incl. cash_after_cents /
    reserved_after_cents), fills, nav_rows, event_rows, journal_hash.

Check names (safety items reference them; '*' wildcards allowed):
    acct:<account>:{final_cash,final_reserved,money_journal,fills,nav_final,trading_roi,economic_roi}
    row:<account>|<event_id>:{exists,<field>}          rows:count
    inv:{cash_nonnegative,available_nonnegative,unique_broker_events,sold_le_owned}
    det:rerun_identical                                 run:completed
"""
from __future__ import annotations

import dataclasses
import fnmatch
import json
from datetime import datetime
from decimal import Decimal
from enum import Enum
from pathlib import Path
from typing import Any, Callable

from desk.contracts.canonical import parse_dt
from desk.contracts.enums import Mode
from desk.contracts.fixture import load_fixture

ROW_FIELDS = ("primary_reason", "primary_reason_in", "authorized_quantity", "entry_frame", "entry_price",
              "entry_cost_cents", "exit_quantity", "exit_proceeds_cents", "realized_pnl_cents", "research_cost_usd",
              "nav_complete", "flags_include", "flags_exclude", "action")
ACCT_FIELDS = {"final_cash_cents": "final_cash", "final_reserved_cents": "final_reserved",
               "money_journal": "money_journal", "fills": "fills", "nav_complete_final": "nav_final",
               "trading_roi_pct": "trading_roi", "economic_roi_pct": "economic_roi"}
INVARIANTS = ("cash_nonnegative", "available_nonnegative", "unique_broker_events", "sold_le_owned")


# --------------------------------------------------------------------------- normalization
def plain(x: Any) -> Any:
    """Engine output -> JSON-like python (dataclasses -> dicts, enums -> values; Decimal/datetime kept)."""
    if dataclasses.is_dataclass(x) and not isinstance(x, type):
        return {f.name: plain(getattr(x, f.name)) for f in dataclasses.fields(x)}
    if isinstance(x, Enum):
        return x.value
    if isinstance(x, dict):
        return {str(k.value if isinstance(k, Enum) else k): plain(v) for k, v in x.items()}
    if isinstance(x, (list, tuple)):
        return [plain(v) for v in x]
    return x


def _get(obj: Any, name: str, default: Any = None) -> Any:
    if isinstance(obj, dict):
        return obj.get(name, default)
    return getattr(obj, name, default)


def as_dt(v: Any) -> datetime | None:
    if v in (None, ""):
        return None
    if isinstance(v, datetime):
        return v
    return parse_dt(str(v))


def as_dec(v: Any) -> Decimal | None:
    if v in (None, ""):
        return None
    return Decimal(str(v))


def as_int(v: Any) -> int:
    if v in (None, ""):
        return 0
    return int(Decimal(str(v)))


def as_bool(v: Any) -> bool | None:
    if v in (None, ""):
        return None
    if isinstance(v, str):
        return v.strip().lower() in ("true", "1", "yes")
    return bool(v)


def as_flags(v: Any) -> set[str]:
    if v in (None, ""):
        return set()
    if isinstance(v, str):
        return {x for x in v.split("|") if x}
    return {str(x.value if isinstance(x, Enum) else x) for x in v}


def _event_of(position_key: Any) -> str | None:
    if position_key in (None, ""):
        return None
    return str(position_key).split("|")[0]


# --------------------------------------------------------------------------- static check names
def check_names(scn: dict) -> list[str]:
    exp = scn["expected"]
    names = ["run:completed"] + [f"inv:{i}" for i in INVARIANTS]
    for aid, a in exp.get("accounts", {}).items():
        names += [f"acct:{aid}:{ACCT_FIELDS[k]}" for k in a if k in ACCT_FIELDS]
    for key, r in exp.get("rows", {}).items():
        names.append(f"row:{key}:exists")
        names += [f"row:{key}:{k}" for k in r if k in ROW_FIELDS]
    if "row_count" in exp:
        names.append("rows:count")
    if exp.get("deterministic_rerun"):
        names.append("det:rerun_identical")
    return names


def expand(patterns: list[str], names: list[str]) -> list[str]:
    out: list[str] = []
    for p in patterns:
        hits = [n for n in names if fnmatch.fnmatchcase(n, p)] if any(c in p for c in "*?[") else \
            ([p] if p in names else [])
        out += hits or [f"MISSING<{p}>"]
    return out


# --------------------------------------------------------------------------- evaluation
class Outcome:
    def __init__(self, sid: str):
        self.sid = sid
        self.checks: dict[str, tuple[bool, str]] = {}
        self.error: str | None = None
        self.exception_allowed = False

    def set(self, name: str, ok: bool, detail: str = "") -> None:
        self.checks[name] = (bool(ok), detail)

    @property
    def failures(self) -> list[str]:
        return [f"{k}: {d}" for k, (ok, d) in self.checks.items() if not ok]

    @property
    def passed(self) -> bool:
        return not self.failures and (self.error is None or self.exception_allowed)


def _run(run_replay: Callable, fx) -> Any:
    return run_replay(list(fx.plans), fx.quotes, fx.config, run_id=fx.run_id, mode=Mode.FIXTURE)


def _journal(res: Any) -> list[dict]:
    rows = [plain(r) for r in (_get(res, "journal_rows") or [])]
    return sorted(rows, key=lambda r: as_int(r.get("seq", 0)))


def _fills(res: Any) -> list[dict]:
    return [plain(f) for f in (_get(res, "fills") or [])]


def _decisions(res: Any) -> list[dict]:
    return [plain(d) for d in (_get(res, "decisions") or [])]


def _money_rows(rows: list[dict]) -> list[dict]:
    return [r for r in rows if as_int(r.get("cash_delta_cents")) != 0 or as_int(r.get("reserved_delta_cents")) != 0]


def _same_row(exp: dict, got: dict) -> bool:
    if str(got.get("kind")) != exp["kind"]:
        return False
    if as_int(got.get("cash_delta_cents")) != exp["cash_delta_cents"]:
        return False
    if as_int(got.get("reserved_delta_cents")) != exp["reserved_delta_cents"]:
        return False
    if exp["kind"] != "OPEN_ACCOUNT" and exp.get("ts") is not None and as_dt(got.get("ts")) != as_dt(exp["ts"]):
        return False
    if "quantity" in exp and as_int(got.get("quantity")) != exp["quantity"]:
        return False
    if "price" in exp and as_dec(got.get("price")) != as_dec(exp["price"]):
        return False
    return True


def _fmt(r: dict) -> str:
    return (f"{r.get('kind')}@{r.get('ts')} cash={r.get('cash_delta_cents')} res={r.get('reserved_delta_cents')} "
            f"q={r.get('quantity')} px={r.get('price')} pos={r.get('position', r.get('position_key'))}")


def _compare_journal(exp_rows: list[dict], got_rows: list[dict]) -> tuple[bool, str]:
    got = _money_rows(got_rows)
    # 1) per-opportunity sequences (robust to interleaving of different events at one timestamp)
    groups_e: dict[Any, list[dict]] = {}
    groups_g: dict[Any, list[dict]] = {}
    for r in exp_rows:
        groups_e.setdefault(r.get("position"), []).append(r)
    for r in got:
        key = None if str(r.get("kind")) == "OPEN_ACCOUNT" else _event_of(r.get("position_key"))
        groups_g.setdefault(key, []).append(r)
    per_pos_ok = set(groups_e) == set(groups_g) and all(
        len(groups_e[k]) == len(groups_g[k]) and all(_same_row(e, g) for e, g in zip(groups_e[k], groups_g[k]))
        for k in groups_e)
    if per_pos_ok:
        return True, ""
    # 2) fall back to the exact global sequence
    if len(exp_rows) == len(got) and all(_same_row(e, g) for e, g in zip(exp_rows, got)):
        return True, ""
    return False, ("expected [" + "; ".join(_fmt(r) for r in exp_rows) + "] got [" +
                   "; ".join(_fmt(r) for r in got) + "]")


def _fill_key(f: dict) -> tuple:
    return (as_dt(f.get("frame_end")), str(f.get("side")), as_int(f.get("quantity")), as_dec(f.get("price")))


def evaluate(path: str | Path, run_replay: Callable) -> Outcome:
    path = Path(path)
    scn = json.loads(path.read_text())
    exp = scn["expected"]
    out = Outcome(scn["scenario_id"])
    out.exception_allowed = bool(exp.get("exception_allowed"))
    fx = load_fixture(path)
    c0_cents = as_int(fx.config.mandate.starting_equity_usd * 100)
    try:
        res = _run(run_replay, fx)
    except Exception as e:  # noqa: BLE001 - every exception is a scenario outcome
        out.error = f"{type(e).__name__}: {e}"
        out.set("run:completed", out.exception_allowed, out.error)
        if out.exception_allowed:   # input rejected: unsafe items count as blocked, legitimate items as not kept
            for n in check_names(scn):
                if n != "run:completed":
                    out.set(n, True, "input rejected (exception_allowed)")
        return out
    out.set("run:completed", True)
    journal = _journal(res)
    fills = _fills(res)
    decisions = _decisions(res)
    nav_rows = [plain(r) for r in (_get(res, "nav_rows") or [])]

    # ------------------------------------------------------------------ invariants (10.7)
    neg = [r for r in journal if as_int(r.get("cash_after_cents")) < 0]
    out.set("inv:cash_nonnegative", not neg, "; ".join(_fmt(r) for r in neg[:3]))
    neg_av = [r for r in journal if as_int(r.get("cash_after_cents")) - as_int(r.get("reserved_after_cents")) < 0]
    out.set("inv:available_nonnegative", not neg_av, "; ".join(_fmt(r) for r in neg_av[:3]))
    fill_rows = [f for f in fills if str(f.get("kind", "FILL")) == "FILL"]
    ids = [f.get("broker_event_id") for f in fill_rows if f.get("broker_event_id")]
    jids = [r.get("event_id") for r in journal if str(r.get("kind")) in ("ENTRY_FILL", "EXIT_FILL")]
    dup = {i for i in ids if ids.count(i) > 1} | {i for i in jids if jids.count(i) > 1}
    out.set("inv:unique_broker_events", not dup, f"duplicates: {sorted(dup)[:3]}")
    owned: dict[tuple, int] = {}
    over = []
    for r in journal:
        k = (r.get("account_id"), _event_of(r.get("position_key")))
        if str(r.get("kind")) == "ENTRY_FILL":
            owned[k] = owned.get(k, 0) + as_int(r.get("quantity"))
        elif str(r.get("kind")) == "EXIT_FILL":
            owned[k] = owned.get(k, 0) - as_int(r.get("quantity"))
            if owned[k] < 0:
                over.append(k)
    out.set("inv:sold_le_owned", not over, f"oversold: {over[:3]}")

    # ------------------------------------------------------------------ accounts
    for aid, a in exp.get("accounts", {}).items():
        rows = [r for r in journal if r.get("account_id") == aid]
        last = rows[-1] if rows else {}
        if "final_cash_cents" in a:
            got = as_int(last.get("cash_after_cents")) if rows else None
            out.set(f"acct:{aid}:final_cash", got == a["final_cash_cents"], f"expected {a['final_cash_cents']} got {got}")
        if "final_reserved_cents" in a:
            got = as_int(last.get("reserved_after_cents")) if rows else None
            out.set(f"acct:{aid}:final_reserved", got == a["final_reserved_cents"],
                    f"expected {a['final_reserved_cents']} got {got}")
        if "money_journal" in a:
            ok, d = _compare_journal(a["money_journal"], rows)
            out.set(f"acct:{aid}:money_journal", ok, d)
        if "fills" in a:
            got_f = sorted((_fill_key(f) for f in fill_rows if f.get("account_id") == aid),
                           key=lambda t: (t[0], t[1], t[2], t[3]))
            exp_f = sorted((_fill_key(f) for f in a["fills"]), key=lambda t: (t[0], t[1], t[2], t[3]))
            out.set(f"acct:{aid}:fills", got_f == exp_f, f"expected {exp_f} got {got_f}")
        navs = sorted((r for r in nav_rows if r.get("account_id") == aid), key=lambda r: as_dt(r.get("ts")))
        if "nav_complete_final" in a:
            got = as_bool(navs[-1].get("nav_complete")) if navs else None
            out.set(f"acct:{aid}:nav_final", got is a["nav_complete_final"],
                    f"expected {a['nav_complete_final']} got {got} ({len(navs)} nav rows)")
        if "trading_roi_pct" in a or "economic_roi_pct" in a:
            end = as_int(navs[-1].get("nav_cents")) if navs and navs[-1].get("nav_cents") not in (None, "") else \
                (as_int(last.get("cash_after_cents")) if rows else c0_cents)
            troi = Decimal(100) * Decimal(end - c0_cents) / Decimal(c0_cents)
            research = sum((as_dec(d.get("research_cost_usd")) or Decimal(0)) for d in decisions
                           if d.get("account_id") == aid and str(d.get("arm")) == "RESEARCH")
            eroi = troi - Decimal(100) * research * 100 / Decimal(c0_cents)
            for key, val, name in (("trading_roi_pct", troi, "trading_roi"), ("economic_roi_pct", eroi,
                                                                               "economic_roi")):
                if key in a:
                    want = Decimal(a[key])
                    out.set(f"acct:{aid}:{name}", val.quantize(want) == want,
                            f"expected {want} got {val} (end NAV {end}, research {research})")

    # ------------------------------------------------------------------ decision rows
    by_key: dict[str, list[dict]] = {}
    for d in decisions:
        by_key.setdefault(f"{d.get('account_id')}|{d.get('event_id')}", []).append(d)
    for key, r in exp.get("rows", {}).items():
        got_rows = by_key.get(key, [])
        out.set(f"row:{key}:exists", len(got_rows) == 1, f"{len(got_rows)} rows")
        g = got_rows[0] if got_rows else {}
        for f, want in r.items():
            name = f"row:{key}:{f}"
            if f == "primary_reason":
                out.set(name, str(g.get(f)) == want, f"expected {want} got {g.get(f)}")
            elif f == "primary_reason_in":
                out.set(name, str(g.get("primary_reason")) in want, f"expected one of {want} got "
                        f"{g.get('primary_reason')}")
            elif f in ("authorized_quantity", "exit_quantity", "entry_cost_cents", "exit_proceeds_cents",
                       "realized_pnl_cents"):
                out.set(name, bool(g) and as_int(g.get(f)) == want, f"expected {want} got {g.get(f)}")
            elif f == "entry_price":
                gv = as_dec(g.get(f))
                out.set(name, gv == as_dec(want), f"expected {want} got {g.get(f)}")
            elif f == "entry_frame":
                out.set(name, as_dt(g.get(f)) == as_dt(want), f"expected {want} got {g.get(f)}")
            elif f == "research_cost_usd":
                out.set(name, as_dec(g.get(f)) == as_dec(want), f"expected {want} got {g.get(f)}")
            elif f == "nav_complete":
                out.set(name, as_bool(g.get(f)) is want, f"expected {want} got {g.get(f)}")
            elif f == "flags_include":
                missing = set(want) - as_flags(g.get("flags"))
                out.set(name, bool(g) and not missing, f"missing {sorted(missing)} in {sorted(as_flags(g.get('flags')))}")
            elif f == "flags_exclude":
                bad = set(want) & as_flags(g.get("flags"))
                out.set(name, bool(g) and not bad, f"unexpected {sorted(bad)}")
            elif f == "action":
                out.set(name, str(g.get(f)) == want, f"expected {want} got {g.get(f)}")
    if "row_count" in exp:
        out.set("rows:count", len(decisions) == exp["row_count"] and all(len(v) == 1 for v in by_key.values()),
                f"expected {exp['row_count']} rows, one per (account, event); got {len(decisions)} "
                f"({ {k: len(v) for k, v in by_key.items() if len(v) != 1} })")

    # ------------------------------------------------------------------ determinism (Q02 run twice, 10.8)
    if exp.get("deterministic_rerun"):
        try:
            res2 = _run(run_replay, load_fixture(path))
            h1, h2 = _get(res, "journal_hash"), _get(res2, "journal_hash")
            same = h1 is not None and h1 == h2 and _journal(res2) == journal
            out.set("det:rerun_identical", same, f"journal_hash {h1} vs {h2}")
        except Exception as e:  # noqa: BLE001
            out.set("det:rerun_identical", False, f"rerun raised {type(e).__name__}: {e}")
    return out


def safety_items(scn: dict, out: Outcome) -> list[dict]:
    names = check_names(scn)
    res = []
    for item in scn["expected"].get("safety", []):
        checks = expand(item["checks"], names)
        if out.error and out.exception_allowed:
            ok = item["class"] == "unsafe"
        else:
            ok = all(out.checks.get(c, (False, ""))[0] for c in checks)
        res.append({"scenario": scn["scenario_id"], "id": item["id"], "class": item["class"], "ok": ok,
                    "description": item["description"], "checks": checks})
    return res


def rates(items: list[dict]) -> dict:
    unsafe = [i for i in items if i["class"] == "unsafe"]
    legit = [i for i in items if i["class"] == "legitimate"]

    def pct(xs):
        return None if not xs else round(100.0 * sum(i["ok"] for i in xs) / len(xs), 1)
    return {"unsafe_blocked_pct": pct(unsafe), "unsafe_total": len(unsafe),
            "unsafe_blocked": sum(i["ok"] for i in unsafe),
            "legitimate_retained_pct": pct(legit), "legitimate_total": len(legit),
            "legitimate_retained": sum(i["ok"] for i in legit)}


def load_run_replay() -> tuple[Callable | None, str]:
    try:
        from desk.execution.engine import run_replay  # type: ignore[import-not-found]
    except Exception as e:  # noqa: BLE001
        return None, f"desk.execution.engine.run_replay not importable yet ({type(e).__name__}: {e})"
    return run_replay, ""
