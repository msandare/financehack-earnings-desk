"""Section 16.1 parameters used by A4 (models) and A5 (policy).

Defaults mirror `config/hack.yaml`; `load_config()` binds them from A0's typed loader
(desk.contracts.config.load_config). Nothing here is fitted.
"""
from __future__ import annotations

import os
from dataclasses import dataclass, field, asdict
from decimal import Decimal
from pathlib import Path

LAKE_ROOT_DEFAULT = "/local/home/oliaalex/desk_lake"


def lake_root() -> Path:
    return Path(os.environ.get("DESK_LAKE_ROOT") or os.environ.get("LAKE_ROOT") or LAKE_ROOT_DEFAULT)


# Development cases are inside Train (3.5); the calendar labels them partition="dev".
PARTITION_GROUPS = {"train": ("train", "dev")}


def partition_members(partition: str) -> tuple[str, ...]:
    return PARTITION_GROUPS.get(partition, (partition,))


@dataclass(frozen=True)
class DeskConfig:
    # timing (3.3, 4.2)
    entry_time: str = "15:45"
    runup_entry_offset_sessions: int = -3
    runup_exit_time: str = "15:45"
    through_exit_time: str = "10:00"
    order_validity_s: int = 120
    last_entry_time: str = "15:50"
    schedule_refresh_before_t0_s: int = 60
    runup_entry_time: str = "15:45"
    # selection (7.1)
    max_days_to_expiry: int = 21
    strike_fallbacks: int = 2
    funded_max_spread: Decimal = Decimal("0.08")
    label_max_spread: Decimal = Decimal("0.25")
    spot_max_age_s: int = 60
    # models (7.3, 7.5)
    trim_fraction: Decimal = Decimal("0.10")
    min_events: int = 8
    min_per_bin: int = 3
    shrink_k: int = 8
    hist_moves_k: int = 8
    hist_moves_min: int = 4
    # mandate (10.2, 10.3, 7.4)
    multiplier: int = 100
    starting_equity_usd: Decimal = Decimal("50000")
    position_cap_fraction: Decimal = Decimal("0.10")
    target_premium_usd: Decimal = Decimal("4000")
    fee_per_contract_side_usd: Decimal = Decimal("0.70")
    surplus_min_usd: Decimal = Decimal("5")
    surplus_fraction_of_premium: Decimal = Decimal("0.03")
    always_buy_limit_multiplier: Decimal = Decimal("1.02")

    @property
    def fee_per_package_side(self) -> Decimal:
        """F_side in 7.4 is per package (call + put) per side: 2 contracts x 0.70 = 1.40."""
        from desk.contracts.money import fee_per_package_side
        return fee_per_package_side(self.fee_per_contract_side_usd)

    @property
    def position_cap_usd(self) -> Decimal:
        return self.starting_equity_usd * self.position_cap_fraction

    def as_dict(self) -> dict:
        return {k: (str(v) if isinstance(v, Decimal) else v) for k, v in asdict(self).items()}


def from_contract_config(cfg) -> DeskConfig:
    """DeskConfig bound from A0's typed Config (desk.contracts.config.load_config()); single config source."""
    m, t = cfg.mandate, cfg.timing
    g = lambda k, d: cfg.get(k, d)
    dec = lambda x: Decimal(str(x))
    return DeskConfig(
        entry_time=t.through_entry, runup_entry_offset_sessions=t.runup_entry_offset_sessions,
        runup_exit_time=t.runup_exit, through_exit_time=t.through_exit_next_session,
        order_validity_s=t.order_validity_s, last_entry_time=t.last_entry,
        schedule_refresh_before_t0_s=t.schedule_refresh_before_t0_s, runup_entry_time=t.runup_entry,
        max_days_to_expiry=int(g("selection.max_days_to_expiry", 21)),
        strike_fallbacks=int(g("selection.strike_fallbacks", 2)),
        funded_max_spread=dec(g("selection.funded_max_spread", "0.08")),
        label_max_spread=dec(g("selection.label_max_spread", "0.25")),
        spot_max_age_s=int(g("selection.spot_max_age_s", 60)),
        trim_fraction=dec(g("models.trim_fraction", "0.10")), min_events=int(g("models.min_events", 8)),
        min_per_bin=int(g("models.min_per_bin", 3)), shrink_k=int(g("models.shrink_k", 8)),
        hist_moves_k=int(g("models.hist_moves_k", 8)), hist_moves_min=int(g("models.hist_moves_min", 4)),
        starting_equity_usd=m.starting_equity_usd, position_cap_fraction=m.position_cap_fraction,
        target_premium_usd=m.target_premium_usd, fee_per_contract_side_usd=m.fee_per_contract_side_usd,
        surplus_min_usd=m.surplus_min_usd, surplus_fraction_of_premium=m.surplus_fraction_of_premium,
        always_buy_limit_multiplier=m.always_buy_limit_multiplier,
    )


def load_config(path: str | None = None) -> DeskConfig:
    """DeskConfig from config/hack.yaml (or `path`) via A0's desk.contracts.config.load_config()."""
    from desk.contracts.config import load_config as _load
    return from_contract_config(_load(path))
