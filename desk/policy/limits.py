"""Limit price and quantity (section 7.4): thin adapters over A0's desk.contracts.money (single source of truth).

  L = floor_0.01( V - (2 F_side + H) / M ),   H = max(USD 5, 0.03 * M * P0)      money.limit_price / surplus_h
  q = max{ k : k (M L + F_side) <= min(C_pos, cash_avail), k <= max(1, floor(T / (M L + F_side))) }  size_quantity
  ALWAYS_BUY: L = floor_0.01(A0 * 1.02)                                             money.always_buy_limit
F_side is per PACKAGE per side (USD 1.40 at the default 0.70 per contract): money.fee_per_package_side.
Nothing here re-implements a formula; this module only binds DeskConfig parameters.
"""
from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal

from desk.contracts import money
from desk.policy import reasons as R
from desk.policy.config import DeskConfig

TICK = money.CENT


def floor_tick(x: Decimal, tick: Decimal = TICK) -> Decimal:
    return money.floor_to_tick(x, tick)


def fee_side(cfg: DeskConfig = DeskConfig()) -> Decimal:
    return money.fee_per_package_side(cfg.fee_per_contract_side_usd)


def hurdle(p0: Decimal, cfg: DeskConfig = DeskConfig()) -> Decimal:
    return money.surplus_h(p0, cfg.surplus_min_usd, cfg.surplus_fraction_of_premium, cfg.multiplier)


def limit_price(v: Decimal, p0: Decimal, cfg: DeskConfig = DeskConfig()) -> Decimal:
    return money.limit_price(v, fee_side(cfg), hurdle(p0, cfg), cfg.multiplier)


def always_buy_limit(a0: Decimal, cfg: DeskConfig = DeskConfig()) -> Decimal:
    return money.always_buy_limit(a0, cfg.always_buy_limit_multiplier)


def package_cost(L: Decimal, cfg: DeskConfig = DeskConfig()) -> Decimal:
    return money.package_cost_at_limit(L, fee_side(cfg), cfg.multiplier)


def quantity(L: Decimal, cash_avail: Decimal, cfg: DeskConfig = DeskConfig()) -> int:
    return money.size_quantity(L, fee_side(cfg), cfg.target_premium_usd, cfg.position_cap_usd, cash_avail,
                               cfg.multiplier)


def reservation(q: int, L: Decimal, cfg: DeskConfig = DeskConfig()) -> Decimal:
    return money.reservation_usd(q, L, fee_side(cfg), cfg.multiplier)


def fill_release(q: int, L: Decimal, a_fill: Decimal, cfg: DeskConfig = DeskConfig()) -> Decimal:
    """Reservation released on a fill at A < L: reservation at L minus entry cost at A."""
    if a_fill >= L:
        return Decimal(0)
    return reservation(q, L, cfg) - money.entry_cost_usd(q, a_fill, fee_side(cfg), cfg.multiplier)


@dataclass(frozen=True)
class Sizing:
    limit: Decimal | None
    quantity: int
    reservation: Decimal
    reason: object | None          # NON_POSITIVE_LIMIT / UNAFFORDABLE / None
    flags: tuple = ()
    hurdle: Decimal | None = None


def size(L: Decimal, a0: Decimal, cash_avail: Decimal | None = None, cfg: DeskConfig = DeskConfig(),
         h: Decimal | None = None) -> Sizing:
    """Proposed sizing. cash_avail defaults to C_pos (AGENTS.md: the governor re-sizes with real cash)."""
    cash = cfg.position_cap_usd if cash_avail is None else cash_avail
    flags = (R.ASK_ABOVE_LIMIT_AT_T0,) if a0 > L else ()
    if L <= 0:
        return Sizing(L, 0, Decimal(0), R.NON_POSITIVE_LIMIT, flags, h)
    q = quantity(L, cash, cfg)
    if q == 0:
        return Sizing(L, 0, Decimal(0), R.UNAFFORDABLE, flags, h)
    return Sizing(L, q, reservation(q, L, cfg), None, flags, h)
