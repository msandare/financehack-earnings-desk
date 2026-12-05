"""Typed loader for config/hack.yaml (secret-free). A0/A10 own.

Secrets never live in the YAML; see desk.contracts.env for the environment-variable names.
"""
from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path
from typing import Any

import yaml

from desk.contracts.canonical import content_hash
from desk.contracts.money import fee_per_package_side

REPO_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_CONFIG = REPO_ROOT / "config" / "hack.yaml"


def _dec(x: Any) -> Decimal:
    return Decimal(str(x))


@dataclass(frozen=True)
class Mandate:
    starting_equity_usd: Decimal
    position_cap_fraction: Decimal
    target_premium_usd: Decimal
    max_concurrent: int
    fee_per_contract_side_usd: Decimal
    surplus_min_usd: Decimal
    surplus_fraction_of_premium: Decimal
    always_buy_limit_multiplier: Decimal

    @property
    def position_cap_usd(self) -> Decimal:
        return self.starting_equity_usd * self.position_cap_fraction

    @property
    def fee_side_usd(self) -> Decimal:
        """F_side per package per side (two contracts)."""
        return fee_per_package_side(self.fee_per_contract_side_usd)


@dataclass(frozen=True)
class Timing:
    order_validity_s: int
    schedule_refresh_before_t0_s: int
    last_entry: str
    exit_retry_minutes: int
    research_deadline_before_t0_min: int
    research_start: str
    runup_entry: str
    runup_exit: str
    runup_entry_offset_sessions: int
    through_entry: str
    through_exit_next_session: str
    through_forecast_issue: str


@dataclass(frozen=True)
class Evaluation:
    resamples: int
    seed: int
    cluster: str
    interval: Decimal
    delta_pp: Decimal


@dataclass(frozen=True)
class Config:
    raw: dict
    path: str
    mandate: Mandate
    timing: Timing
    evaluation: Evaluation

    @property
    def hash(self) -> str:
        return content_hash(_canon(self.raw))

    def get(self, dotted: str, default: Any = None) -> Any:
        cur: Any = self.raw
        for part in dotted.split("."):
            if not isinstance(cur, dict) or part not in cur:
                return default
            cur = cur[part]
        return cur

    def with_overrides(self, overrides: dict) -> "Config":
        """New Config with nested dict overrides (used by stress variants and tests)."""
        merged = _deep_merge(self.raw, overrides)
        return _build(merged, self.path)


def _canon(x: Any) -> Any:
    if isinstance(x, float):
        return _dec(x)
    if isinstance(x, dict):
        return {str(k): _canon(v) for k, v in x.items()}
    if isinstance(x, list):
        return [_canon(v) for v in x]
    if hasattr(x, "isoformat"):
        return x.isoformat()
    return x


def _deep_merge(a: dict, b: dict) -> dict:
    out = dict(a)
    for k, v in b.items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _deep_merge(out[k], v)
        else:
            out[k] = v
    return out


def _build(raw: dict, path: str) -> Config:
    m = raw["mandate"]
    t = raw["timing"]
    e = raw["evaluation"]
    mandate = Mandate(
        starting_equity_usd=_dec(m["starting_equity_usd"]),
        position_cap_fraction=_dec(m["position_cap_fraction"]),
        target_premium_usd=_dec(m["target_premium_usd"]),
        max_concurrent=int(m["max_concurrent"]),
        fee_per_contract_side_usd=_dec(m["fee_per_contract_side_usd"]),
        surplus_min_usd=_dec(m["surplus_min_usd"]),
        surplus_fraction_of_premium=_dec(m["surplus_fraction_of_premium"]),
        always_buy_limit_multiplier=_dec(m["always_buy_limit_multiplier"]),
    )
    timing = Timing(
        order_validity_s=int(t["order_validity_s"]),
        schedule_refresh_before_t0_s=int(t["schedule_refresh_before_t0_s"]),
        last_entry=str(t["last_entry"]),
        exit_retry_minutes=int(t["exit_retry_minutes"]),
        research_deadline_before_t0_min=int(t["research_deadline_before_t0_min"]),
        research_start=str(t["research_start"]),
        runup_entry=str(t["runup"]["entry"]),
        runup_exit=str(t["runup"]["exit"]),
        runup_entry_offset_sessions=int(t["runup"]["entry_offset_sessions"]),
        through_entry=str(t["through"]["entry"]),
        through_exit_next_session=str(t["through"]["exit_next_session"]),
        through_forecast_issue=str(t["through"]["forecast_issue"]),
    )
    b = e["bootstrap"]
    evaluation = Evaluation(resamples=int(b["resamples"]), seed=int(b["seed"]), cluster=str(b["cluster"]),
                            interval=_dec(b["interval"]), delta_pp=_dec(e["delta_pp"]))
    return Config(raw=raw, path=path, mandate=mandate, timing=timing, evaluation=evaluation)


def load_config(path: str | Path | None = None) -> Config:
    p = Path(path) if path else DEFAULT_CONFIG
    with open(p, encoding="utf-8") as fh:
        raw = yaml.safe_load(fh)
    return _build(raw, str(p))
