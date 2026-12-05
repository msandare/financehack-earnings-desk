"""7.4 limit and quantity arithmetic: Q23, Q31, hurdle, tick floor, ALWAYS_BUY."""
from decimal import Decimal as D

import pytest

from desk.policy import reasons as R
from desk.policy.config import DeskConfig
from desk.policy.limits import (always_buy_limit, fill_release, floor_tick, hurdle, limit_price, quantity,
                                reservation, size)

CFG = DeskConfig()


def test_fee_per_package_side_default():
    assert CFG.fee_per_package_side == D("1.40")
    assert CFG.position_cap_usd == D("5000.00")


@pytest.mark.parametrize("L,q", [(D("35.00"), 1), (D("12.10"), 3), (D("52.00"), 0)])
def test_q23_sizing_defaults(L, q):
    assert quantity(L, D("50000"), CFG) == q


def test_q23_unaffordable_reason():
    s = size(D("52.00"), D("51.00"), D("50000"), CFG)
    assert s.reason == R.UNAFFORDABLE and s.quantity == 0
    assert 100 * D("52.00") + D("1.40") == D("5201.40")


def test_q23_reservations_match_10_2_examples():
    assert reservation(1, D("35.00")) == D("3501.40")
    assert reservation(3, D("12.10")) == D("3634.20")


def test_q31_boundary_quantity_reservation_release():
    L = D("13.32")
    assert quantity(L, D("50000"), CFG) == 2          # 3 x 1,333.40 = 4,000.20 > T
    assert 3 * (100 * L + D("1.40")) == D("4000.20")
    assert reservation(2, L) == D("2666.80")
    assert fill_release(2, L, D("13.10")) == D("44.00")


def test_q30_cash_limits_quantity():
    # available 1,498.60 cannot fund 3,501.40
    assert quantity(D("35.00"), D("1498.60"), CFG) == 0
    assert size(D("35.00"), D("35.00"), D("1498.60"), CFG).reason == R.UNAFFORDABLE


def test_target_floor_at_least_one_when_affordable():
    # T / unit < 1 but cap allows one package: k <= max(1, floor(T/unit))
    L = D("45.00")                                    # unit 4,501.40 > T=4000, <= C_pos 5000
    assert quantity(L, D("50000"), CFG) == 1


def test_hurdle_and_limit_formula():
    assert hurdle(D("1.00")) == D("5")                # 0.03*100*1 = 3 < 5
    assert hurdle(D("35.00")) == D("105.00")          # 0.03*100*35
    # L = floor(V - (2*1.40 + H)/100)
    assert limit_price(D("36.00"), D("35.00")) == floor_tick(D("36.00") - (D("2.80") + D("105.00")) / 100)
    assert limit_price(D("36.00"), D("35.00")) == D("34.92")
    assert limit_price(D("10.000"), D("1.00")) == D("9.92")   # 10 - 7.80/100 = 9.922 -> 9.92


def test_tick_floor_never_rounds_up():
    assert floor_tick(D("12.3499999")) == D("12.34")
    assert floor_tick(D("12.35")) == D("12.35")
    assert floor_tick(D("-0.001")) == D("-0.01")


def test_non_positive_limit_passes():
    s = size(D("0.00"), D("1.00"), D("50000"))
    assert s.reason == R.NON_POSITIVE_LIMIT and s.quantity == 0


def test_ask_above_limit_flag_still_rests():
    s = size(D("10.00"), D("10.50"), D("50000"))
    assert s.reason is None and s.quantity >= 1 and R.ASK_ABOVE_LIMIT_AT_T0 in s.flags


def test_always_buy_limit():
    assert always_buy_limit(D("10.30")) == D("10.50")   # 10.506 -> 10.50
    assert always_buy_limit(D("35.00")) == D("35.70")
