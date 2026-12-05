"""Money arithmetic and the shared pricing/sizing formulas (sections 7.4, 10.2, 10.3).

Prices are Decimal USD per share. Cash amounts in the journal are signed integer USD cents.
These pure functions are the single source of truth for both A5 (limit L) and A8 (governor sizing).
"""
from __future__ import annotations

from decimal import ROUND_FLOOR, ROUND_HALF_EVEN, Decimal

CENT = Decimal("0.01")
M = 100  # shares per contract (standard deliverable)
LEGS_PER_PACKAGE = 2


def D(x: object) -> Decimal:
    """Exact Decimal from str/int/Decimal. Floats are rejected to avoid binary rounding."""
    if isinstance(x, Decimal):
        return x
    if isinstance(x, bool):
        raise TypeError("bool is not a number")
    if isinstance(x, (int, str)):
        return Decimal(x)
    raise TypeError(f"use str/int/Decimal, not {type(x).__name__}")


def floor_to_tick(x: Decimal, tick: Decimal = CENT) -> Decimal:
    return (x / tick).to_integral_value(rounding=ROUND_FLOOR) * tick


def usd_to_cents(x: Decimal) -> int:
    """Final rounding to cents (half-even). Use only at the cash boundary."""
    return int((x / CENT).to_integral_value(rounding=ROUND_HALF_EVEN))


def usd_to_cents_exact(x: Decimal) -> int:
    """Convert and fail if x is not a whole number of cents (fills and fees must be exact)."""
    q = x / CENT
    if q != q.to_integral_value():
        raise ValueError(f"amount {x} is not a whole number of cents")
    return int(q)


def cents_to_usd(c: int) -> Decimal:
    return (Decimal(c) * CENT).quantize(CENT)


def fee_per_package_side(fee_per_contract_side: Decimal) -> Decimal:
    """F_side: fee per package per side (two contracts). Default 0.70 -> 1.40."""
    return fee_per_contract_side * LEGS_PER_PACKAGE


def surplus_h(p0: Decimal, surplus_min_usd: Decimal, surplus_fraction: Decimal, m: int = M) -> Decimal:
    """H = max(USD 5, 0.03 * M * P0) per package (section 7.4)."""
    return max(surplus_min_usd, surplus_fraction * m * p0)


def limit_price(v: Decimal, fee_side: Decimal, h: Decimal, m: int = M) -> Decimal:
    """L = floor_0.01(V - (2 F_side + H) / M). May be <= 0 (caller passes)."""
    return floor_to_tick(v - (2 * fee_side + h) / m)


def always_buy_limit(a0: Decimal, multiplier: Decimal) -> Decimal:
    """ALWAYS_BUY: L = A0 * 1.02 rounded down to the tick (section 7.7)."""
    return floor_to_tick(a0 * multiplier)


def package_cost_at_limit(limit: Decimal, fee_side: Decimal, m: int = M) -> Decimal:
    """M L + F_side: reservation per package."""
    return m * limit + fee_side


def size_quantity(limit: Decimal, fee_side: Decimal, target_premium: Decimal, position_cap: Decimal,
                  cash_avail: Decimal, m: int = M) -> int:
    """q = max{k >= 0 : k (M L + F) <= min(C_pos, cash_avail) and k <= max(1, floor(T / (M L + F)))}.

    Returns 0 when unaffordable (caller records UNAFFORDABLE) or when limit <= 0.
    """
    if limit <= 0:
        return 0
    unit = package_cost_at_limit(limit, fee_side, m)
    budget = min(position_cap, cash_avail)
    if budget < unit:
        return 0
    by_budget = int((budget / unit).to_integral_value(rounding=ROUND_FLOOR))
    by_target = max(1, int((target_premium / unit).to_integral_value(rounding=ROUND_FLOOR)))
    return max(0, min(by_budget, by_target))


def reservation_usd(q: int, limit: Decimal, fee_side: Decimal, m: int = M) -> Decimal:
    """Cash reserved at authorization: q (M L + F_side)."""
    return q * package_cost_at_limit(limit, fee_side, m)


def entry_cost_usd(q: int, ask: Decimal, fee_side: Decimal, m: int = M) -> Decimal:
    """Cash debited at an entry fill: q M A + q F_side."""
    return q * m * ask + q * fee_side


def exit_proceeds_usd(qk: int, bid: Decimal, fee_side: Decimal, m: int = M) -> Decimal:
    """Cash credited at an exit fill: qk M B - qk F_side."""
    return qk * m * bid - qk * fee_side


def package_return(b_exit: Decimal, a_fill: Decimal, fee_side: Decimal, m: int = M) -> Decimal:
    """r_pkg = (M (B_exit - A_fill) - 2 F_side) / (M A_fill + F_side) (section 7.2)."""
    return (m * (b_exit - a_fill) - 2 * fee_side) / (m * a_fill + fee_side)
