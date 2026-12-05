"""A0 contract tests: canonical JSON, ids, money formulas (Q23, Q31), config, fixture round-trip."""
from __future__ import annotations

from datetime import date, timedelta
from decimal import Decimal as D

import pytest

from desk.contracts.canonical import (
    broker_event_id, canonical_json, content_hash, intent_id, parse_dt, snapshot_id_for, to_jsonable,
)
from desk.contracts.clock import et, minute_boundaries, next_minute_boundary_after
from desk.contracts.codec import from_dict
from desk.contracts.config import load_config
from desk.contracts.enums import Arm, Policy
from desk.contracts.fixture import all_fixture_ids, load_fixture
from desk.contracts.money import (
    always_buy_limit, entry_cost_usd, exit_proceeds_usd, limit_price, package_return, reservation_usd,
    size_quantity, surplus_h,
)
from desk.contracts.types import DecisionSnapshot, OpportunityPlan, account_id_for

F = D("1.40")


def test_canonical_decimal_and_datetime_forms():
    assert canonical_json({"b": D("35.00"), "a": D("100")}) == '{"a":"100","b":"35"}'
    t = et(date(2025, 10, 27), "15:45")
    assert to_jsonable(t) == "2025-10-27T19:45:00.000000Z"
    assert parse_dt(to_jsonable(t)) == t
    with pytest.raises(TypeError):
        canonical_json({"x": 1.5})


def test_ids_are_deterministic():
    a = intent_id("r", "THROUGH:CHALLENGER", "E", Policy.THROUGH, (1, 2), "ENTRY")
    assert a == intent_id("r", "THROUGH:CHALLENGER", "E", "THROUGH", [1, 2], "ENTRY")
    assert a != intent_id("r", "THROUGH:CHALLENGER", "E", Policy.THROUGH, (1, 2), "EXIT")
    t = et(date(2025, 10, 27), "15:46")
    assert broker_event_id("r", a, t, 0) == broker_event_id("r", a, t, 0)
    assert len(a) == 64


def test_q23_sizing_defaults():
    cap, T = D("5000"), D("4000")
    assert size_quantity(D("35.00"), F, T, cap, cap) == 1
    assert reservation_usd(1, D("35.00"), F) == D("3501.40")
    assert size_quantity(D("12.10"), F, T, cap, cap) == 3
    assert reservation_usd(3, D("12.10"), F) == D("3634.20")
    assert size_quantity(D("52.00"), F, T, cap, cap) == 0          # 5,201.40 > 5,000 -> UNAFFORDABLE


def test_q31_boundary_quantity_and_release():
    q = size_quantity(D("13.32"), F, D("4000"), D("5000"), D("50000"))
    assert q == 2                                                    # 3 x 1,333.40 = 4,000.20 > T
    res = reservation_usd(q, D("13.32"), F)
    assert res == D("2666.80")
    assert res - entry_cost_usd(q, D("13.10"), F) == D("44.00")


def test_q30_future_exit_cannot_fund():
    # C0 = 5,000; A holds 3,501.40; B needs 3,501.40 with 1,498.60 available
    assert size_quantity(D("35.00"), F, D("4000"), D("5000"), D("1498.60")) == 0


def test_limit_formula_wf0():
    p0 = D("8.175")
    h = surplus_h(p0, D("5"), D("0.03"))
    assert h == D("24.525")
    assert limit_price(D("8.60"), F, h) == D("8.32")
    assert limit_price(D("8.50"), F, h) == D("8.22")
    assert always_buy_limit(D("8.35"), D("1.02")) == D("8.51")
    assert surplus_h(D("1.00"), D("5"), D("0.03")) == D("5")


def test_gf_arithmetic():
    assert entry_cost_usd(1, D("5.00"), D("1")) == D("501")
    assert exit_proceeds_usd(1, D("4.80"), D("1")) == D("479")
    assert entry_cost_usd(3, D("12.10"), F) == D("3634.20")
    assert exit_proceeds_usd(2, D("13.00"), F) + exit_proceeds_usd(1, D("12.90"), F) == D("3885.80")
    assert round(package_return(D("9.10"), D("8.30"), F), 10) == D("0.0928554246")


def test_config_loads_and_hashes():
    cfg = load_config()
    assert cfg.mandate.position_cap_usd == D("5000.00")
    assert cfg.mandate.fee_side_usd == D("1.40")
    assert cfg.timing.order_validity_s == 120
    assert cfg.evaluation.seed == 20261205
    assert cfg.hash == load_config().hash
    o = cfg.with_overrides({"mandate": {"fee_per_contract_side_usd": "1.40"}})
    assert o.mandate.fee_side_usd == D("2.80") and o.hash != cfg.hash


def test_minute_boundaries_deadline_inclusive():
    t0 = et(date(2025, 10, 27), "15:45")
    ks = minute_boundaries(t0, t0 + timedelta(seconds=120))
    assert ks == [et(date(2025, 10, 27), "15:46"), et(date(2025, 10, 27), "15:47")]
    assert next_minute_boundary_after(et(date(2025, 10, 27), "10:00")) == et(date(2025, 10, 27), "10:01")


@pytest.mark.parametrize("fid", all_fixture_ids())
def test_fixtures_load_and_roundtrip(fid):
    fx = load_fixture(fid)
    assert fx.plans
    for p in fx.plans:
        again = from_dict(OpportunityPlan, to_jsonable(p))
        assert content_hash(again) == content_hash(p)
        if p.snapshot:
            assert snapshot_id_for(p.snapshot) == p.snapshot.snapshot_id
            assert isinstance(from_dict(DecisionSnapshot, to_jsonable(p.snapshot)), DecisionSnapshot)


def test_wf0_quote_source_carry_forward_same_session_only():
    fx = load_fixture("WF-0")
    c105 = fx.plans[0].legs[0]
    S = date(2025, 10, 27)
    q = fx.quotes.leg_quote(c105, et(S, "15:49"))            # no record at 15:49: carried from 15:48
    assert q is not None and q.ask == D("3.00")
    assert fx.quotes.leg_quote(c105, et(date(2025, 10, 28), "09:31")) is None   # no carry across sessions


def test_account_ids():
    assert account_id_for(Policy.THROUGH, Arm.CHALLENGER) == "THROUGH:CHALLENGER"
