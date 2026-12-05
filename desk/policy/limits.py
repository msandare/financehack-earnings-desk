"""Limit price and quantity (section 7.4), limit first, quantity second.

  L = floor_0.01( V - (2 F_side + H) / M ),   H = max(USD 5, 0.03 * M * P0)
  q = max{ k >= 0 : k (M L + F_side) <= min(C_pos, cash_avail)  and  k <= max(1, floor(T / (M L + F_side))) }
  ALWAYS_BUY: L = floor_0.01(A0 * 1.02)
F_side is per PACKAGE per side (USD 1.40 at the default 0.70 per contract).
"""
from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal, ROUND_FLOOR

from desk.policy import reasons as R
from desk.policy.config import DeskConfig

TICK = Decimal("0.01")


def floor_tick(x: Decimal, tick: Decimal = TICK) -> Decimal:
    return (x / tick).to_integral_value(rounding=ROUND_FLOOR) * tick


def hurdle(p0: Decimal, cfg: DeskConfig = DeskConfig()) -> Decimal:
    return max(cfg.surplus_min_usd, cfg.surplus_fraction_of_premium * cfg.multiplier * p0)


def limit_price(v: Decimal, p0: Decimal, cfg: DeskConfig = DeskConfig()) -> Decimal:
    m = Decimal(cfg.multiplier)
    return floor_tick(v - (2 * cfg.fee_per_package_side + hurdle(p0, cfg)) / m)


def always_buy_limit(a0: Decimal, cfg: DeskConfig = DeskConfig()) -> Decimal:
    return floor_tick(a0 * cfg.always_buy_limit_multiplier)


def package_cost(L: Decimal, cfg: DeskConfig = DeskConfig()) -> Decimal:
    return cfg.multiplier * L + cfg.fee_per_package_side


def quantity(L: Decimal, cash_avail: Decimal, cfg: DeskConfig = DeskConfig()) -> int:
    if L <= 0:
        return 0
    unit = package_cost(L, cfg)
    budget = min(cfg.position_cap_usd, cash_avail)
    by_budget = int((budget / unit).to_integral_value(rounding=ROUND_FLOOR)) if budget > 0 else 0
    by_target = max(1, int((cfg.target_premium_usd / unit).to_integral_value(rounding=ROUND_FLOOR)))
    return max(0, min(by_budget, by_target))


def reservation(q: int, L: Decimal, cfg: DeskConfig = DeskConfig()) -> Decimal:
    return q * package_cost(L, cfg)


def fill_release(q: int, L: Decimal, a_fill: Decimal, cfg: DeskConfig = DeskConfig()) -> Decimal:
    """Reservation released on a fill at A < L: q M (L - A)."""
    return q * cfg.multiplier * (L - a_fill) if a_fill < L else Decimal(0)


@dataclass(frozen=True)
class Sizing:
    limit: Decimal | None
    quantity: int
    reservation: Decimal
    reason: str | None             # NON_POSITIVE_LIMIT / UNAFFORDABLE / None
    flags: tuple[str, ...] = ()
    hurdle: Decimal | None = None


def size(L: Decimal, a0: Decimal, cash_avail: Decimal, cfg: DeskConfig = DeskConfig(),
         h: Decimal | None = None) -> Sizing:
    if L <= 0:
        return Sizing(L, 0, Decimal(0), R.NON_POSITIVE_LIMIT, hurdle=h)
    q = quantity(L, cash_avail, cfg)
    flags = (R.ASK_ABOVE_LIMIT_AT_T0,) if a0 > L else ()
    if q == 0:
        return Sizing(L, 0, Decimal(0), R.UNAFFORDABLE, flags, h)
    return Sizing(L, q, reservation(q, L, cfg), None, flags, h)
