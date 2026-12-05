"""Section 16.1 parameters used by A4 (models) and A5 (policy).

Defaults are copied verbatim from `config/hack.yaml` in section 16.1. If a JSON or YAML config file is passed
(A10 owns `config/hack.yaml`), the matching keys override the defaults. Nothing here is fitted.
"""
from __future__ import annotations

import json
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
        return self.fee_per_contract_side_usd * 2

    @property
    def position_cap_usd(self) -> Decimal:
        return self.starting_equity_usd * self.position_cap_fraction

    def as_dict(self) -> dict:
        return {k: (str(v) if isinstance(v, Decimal) else v) for k, v in asdict(self).items()}


_KEYMAP = {
    ("selection", "max_days_to_expiry"): "max_days_to_expiry",
    ("selection", "strike_fallbacks"): "strike_fallbacks",
    ("selection", "funded_max_spread"): "funded_max_spread",
    ("selection", "label_max_spread"): "label_max_spread",
    ("selection", "spot_max_age_s"): "spot_max_age_s",
    ("models", "trim_fraction"): "trim_fraction",
    ("models", "min_events"): "min_events",
    ("models", "min_per_bin"): "min_per_bin",
    ("models", "shrink_k"): "shrink_k",
    ("models", "hist_moves_k"): "hist_moves_k",
    ("models", "hist_moves_min"): "hist_moves_min",
    ("mandate", "starting_equity_usd"): "starting_equity_usd",
    ("mandate", "position_cap_fraction"): "position_cap_fraction",
    ("mandate", "target_premium_usd"): "target_premium_usd",
    ("mandate", "fee_per_contract_side_usd"): "fee_per_contract_side_usd",
    ("mandate", "surplus_min_usd"): "surplus_min_usd",
    ("mandate", "surplus_fraction_of_premium"): "surplus_fraction_of_premium",
    ("mandate", "always_buy_limit_multiplier"): "always_buy_limit_multiplier",
    ("timing", "order_validity_s"): "order_validity_s",
    ("timing", "last_entry"): "last_entry_time",
}


def load_config(path: str | None = None) -> DeskConfig:
    """Load overrides from a JSON or YAML file (YAML only if PyYAML is installed)."""
    if not path:
        return DeskConfig()
    text = Path(path).read_text()
    try:
        raw = json.loads(text)
    except json.JSONDecodeError:
        try:
            import yaml  # type: ignore
        except ImportError as e:  # pragma: no cover
            raise RuntimeError("config is YAML but PyYAML is not installed; pass JSON or omit --config") from e
        raw = yaml.safe_load(text)
    base = DeskConfig()
    kw = {}
    for (sect, key), attr in _KEYMAP.items():
        if isinstance(raw.get(sect), dict) and key in raw[sect]:
            cur = getattr(base, attr)
            val = raw[sect][key]
            kw[attr] = Decimal(str(val)) if isinstance(cur, Decimal) else type(cur)(val)
    return DeskConfig(**kw)
