"""A12/A13 independent boundary checks on the shared money formulas (7.4, 10.2, 10.3, 10.8).

Expected values are hand-computed literals (arithmetic in the comments), never produced by desk code.
These pin branches tests/contracts leaves open (the budget-binding branch of size_quantity), so the
M00-money-* mutants in tests/acceptance/mutation/mutants.yaml are killed.
"""
from __future__ import annotations

from decimal import Decimal as D

from desk.contracts.money import (
    entry_cost_usd, exit_proceeds_usd, fee_per_package_side, limit_price, reservation_usd, size_quantity, surplus_h,
)

F = D("1.40")
T, CAP = D("4000"), D("5000")


def test_fee_per_package_side_is_two_contracts():
    assert fee_per_package_side(D("0.70")) == D("1.40")       # 2 x 0.70
    assert fee_per_package_side(D("0.50")) == D("1.00")       # GF-1: 2 x 0.50


def test_budget_binds_below_target():
    # unit = 100 x 5.00 + 1.40 = 501.40; target allows floor(4000 / 501.40) = floor(7.977) = 7
    # cash 2,000.00: floor(2000 / 501.40) = floor(3.988) = 3 -> q = 3 (rounding up would buy a 4th unfunded package)
    assert size_quantity(D("5.00"), F, T, CAP, D("2000")) == 3
    # exactly 3 units of cash: 3 x 501.40 = 1,504.20 -> 3 (inclusive bound)
    assert size_quantity(D("5.00"), F, T, CAP, D("1504.20")) == 3
    # one cent short: 1,504.19 / 501.40 = 2.99998 -> 2
    assert size_quantity(D("5.00"), F, T, CAP, D("1504.19")) == 2


def test_cap_binds_when_cash_is_large():
    # L = 45.00: unit 4,501.40 > T so by_target = max(1, 0) = 1; cap 5,000 / 4,501.40 = 1.11 -> 1
    assert size_quantity(D("45.00"), F, T, CAP, D("50000")) == 1
    # L = 49.98: unit 4,999.40 <= 5,000 -> 1 ; L = 49.99: unit 5,000.40 > 5,000 -> 0 (UNAFFORDABLE)
    assert size_quantity(D("49.98"), F, T, CAP, D("50000")) == 1
    assert size_quantity(D("49.99"), F, T, CAP, D("50000")) == 0


def test_nonpositive_limit_never_sizes():
    assert size_quantity(D("0"), F, T, CAP, D("50000")) == 0
    assert size_quantity(D("-0.01"), F, T, CAP, D("50000")) == 0


def test_limit_floors_to_the_tick():
    # P0 = 10.00: H = max(5, 0.03 x 100 x 10.00 = 30.00) = 30.00; (2 x 1.40 + 30.00) / 100 = 0.328
    # V = 11.00: L = floor(11.00 - 0.328 = 10.672) = 10.67 (rounding to nearest would give 10.67 too)
    # V = 11.007: 11.007 - 0.328 = 10.679 -> floor 10.67, nearest 10.68
    h = surplus_h(D("10.00"), D("5"), D("0.03"))
    assert h == D("30.00")
    assert limit_price(D("11.00"), F, h) == D("10.67")
    assert limit_price(D("11.007"), F, h) == D("10.67")


def test_entry_and_exit_cash_amounts():
    # q = 4 at A = 8.30: 4 x 830 + 4 x 1.40 = 3,320 + 5.60 = 3,325.60 (WF-0 CHALLENGER)
    assert entry_cost_usd(4, D("8.30"), F) == D("3325.60")
    # 3 at B = 9.10: 3 x 910 - 3 x 1.40 = 2,730 - 4.20 = 2,725.80
    assert exit_proceeds_usd(3, D("9.10"), F) == D("2725.80")
    # reservation 2 x (100 x 13.32 + 1.40) = 2 x 1,333.40 = 2,666.80 (Q31)
    assert reservation_usd(2, D("13.32"), F) == D("2666.80")
