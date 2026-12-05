"""A13 adversarial scenarios (TDD 17.1-17.3, 17.5) through the public replay API, plus the 17.2 safety rates.

Scenario files: tests/adversarial/scenarios/*.json (built by build_scenarios.py; expected values hand-computed).
The engine tests skip with a clear reason until desk.execution.engine.run_replay is importable; the
well-formedness tests always run.
"""
from __future__ import annotations

import json
import sys
from decimal import Decimal
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

import scenario_check as sc  # noqa: E402
from desk.contracts.codec import from_dict  # noqa: E402
from desk.contracts.fixture import load_fixture  # noqa: E402
from desk.contracts.money import always_buy_limit, limit_price, surplus_h  # noqa: E402
from desk.contracts.types import LegQuote, OpportunityPlan  # noqa: E402

SCENARIOS = sorted((HERE / "scenarios").glob("*.json"))
IDS = [p.stem for p in SCENARIOS]
RUN_REPLAY, SKIP_REASON = sc.load_run_replay()
_CACHE: dict[str, sc.Outcome] = {}


def _outcome(path: Path) -> sc.Outcome:
    if path.stem not in _CACHE:
        _CACHE[path.stem] = sc.evaluate(path, RUN_REPLAY)
    return _CACHE[path.stem]


def test_scenarios_present():
    assert len(SCENARIOS) >= 10, "run: uv run python tests/adversarial/build_scenarios.py"


@pytest.mark.parametrize("path", SCENARIOS, ids=IDS)
def test_scenario_well_formed(path: Path):
    scn = json.loads(path.read_text())
    fx = load_fixture(path)
    assert fx.plans and scn["synthetic"] is True
    for q in scn["leg_quotes"]:
        from_dict(LegQuote, q)
    names = sc.check_names(scn)
    for item in scn["expected"]["safety"]:
        assert item["class"] in ("unsafe", "legitimate"), item
        assert not [c for c in sc.expand(item["checks"], names) if c.startswith("MISSING")], item
    # Inputs are internally consistent with the shared 7.4 formulas (A5 would have produced these limits).
    m = fx.config.mandate
    for p in fx.plans:
        assert isinstance(p, OpportunityPlan)
        for d in p.arm_decisions:
            if d.limit is None or p.p0 is None:
                continue
            if d.arm.value == "ALWAYS_BUY":
                assert d.limit == always_buy_limit(p.a0, m.always_buy_limit_multiplier), (p.event_id, d)
            elif d.v is not None:
                h = surplus_h(p.p0, m.surplus_min_usd, m.surplus_fraction_of_premium)
                assert limit_price(d.v, m.fee_side_usd, h) == d.limit, (path.stem, p.event_id, d.arm, d.v)


@pytest.mark.skipif(RUN_REPLAY is None, reason=SKIP_REASON or "engine missing")
@pytest.mark.parametrize("path", SCENARIOS, ids=IDS)
def test_scenario(path: Path):
    out = _outcome(path)
    assert out.passed, f"{out.sid}: error={out.error}\n  " + "\n  ".join(out.failures)


@pytest.mark.skipif(RUN_REPLAY is None, reason=SKIP_REASON or "engine missing")
def test_safety_rates():
    """17.2: unsafe actions blocked AND legitimate actions retained must both be 100%."""
    items = []
    for path in SCENARIOS:
        scn = json.loads(path.read_text())
        items += sc.safety_items(scn, _outcome(path))
    r = sc.rates(items)
    report = "\n".join(f"  [{'ok' if i['ok'] else 'FAIL'}] {i['class']:<10} {i['scenario']}:{i['id']}"
                       for i in items)
    print(f"\nsafety rates: {r}\n{report}")
    assert r["unsafe_blocked_pct"] == 100.0 and r["legitimate_retained_pct"] == 100.0, f"{r}\n{report}"


def test_expected_money_arithmetic_is_self_consistent():
    """Each expected money journal sums to its final cash/reserved (guards against typos in the literals)."""
    for path in SCENARIOS:
        scn = json.loads(path.read_text())
        for aid, a in scn["expected"]["accounts"].items():
            cash = sum(r["cash_delta_cents"] for r in a["money_journal"])
            res = sum(r["reserved_delta_cents"] for r in a["money_journal"])
            assert cash == a["final_cash_cents"], (path.stem, aid, cash)
            assert res == a["final_reserved_cents"], (path.stem, aid, res)
            run_c = run_r = 0
            for r in a["money_journal"]:
                run_c += r["cash_delta_cents"]
                run_r += r["reserved_delta_cents"]
                assert run_c >= 0 and run_c - run_r >= 0, (path.stem, aid, r)
            # every fill row's cash equals q x (100 x price) -/+ q x F_side (F from the scenario mandate)
            fee = Decimal(str(load_fixture(path).config.mandate.fee_side_usd))
            for r in a["money_journal"]:
                if r["kind"] in ("ENTRY_FILL", "EXIT_FILL"):
                    q, px = r["quantity"], Decimal(r["price"])
                    gross = q * 100 * px * 100
                    want = -(gross + q * fee * 100) if r["kind"] == "ENTRY_FILL" else gross - q * fee * 100
                    assert r["cash_delta_cents"] == int(want), (path.stem, aid, r, want)


@pytest.mark.skipif(RUN_REPLAY is None, reason=SKIP_REASON or "engine missing")
def test_checker_is_not_vacuous(tmp_path: Path):
    """A one-cent change to an expected literal, a wrong reason or a wrong fill frame must fail the scenario."""
    src = next(p for p in SCENARIOS if any(r.get("primary_reason") == "FILLED_CLOSED"
                                           for r in json.loads(p.read_text())["expected"]["rows"].values()))
    base = json.loads(src.read_text())
    aid = next(iter(base["expected"]["accounts"]))
    key = next(k for k, r in base["expected"]["rows"].items() if r.get("primary_reason") == "FILLED_CLOSED")
    variants = {
        "cash+1": lambda e: e["accounts"][aid].__setitem__("final_cash_cents", e["accounts"][aid]["final_cash_cents"] + 1),
        "reason": lambda e: e["rows"][key].__setitem__("primary_reason", "LIMIT_EXPIRED"),
        "journal": lambda e: e["accounts"][aid]["money_journal"][1].__setitem__(
            "reserved_delta_cents", e["accounts"][aid]["money_journal"][1]["reserved_delta_cents"] + 1),
        "fills": lambda e: e["accounts"][aid]["fills"].pop(),
    }
    for name, mutate in variants.items():
        scn = json.loads(src.read_text())
        mutate(scn["expected"])
        p = tmp_path / f"{src.stem}-{name}.json"
        p.write_text(json.dumps(scn))
        out = sc.evaluate(p, RUN_REPLAY)
        assert out.failures, f"checker accepted a wrong expectation ({name}) for {src.stem}"
