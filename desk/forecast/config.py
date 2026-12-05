"""A6 move-forecast lane configuration (section 8, section 16.1). Secret-free."""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path

from desk.contracts.env import DESK_LAKE_DIR

QUANTILE_LEVELS: tuple[float, ...] = (0.10, 0.25, 0.50, 0.75, 0.90)
HIST_K_MAX = 12          # section 8.3: K up to 12
HIST_K_MIN = 4           # minimum 4 prior moves
QUANTILE_METHOD = "linear"  # numpy default (Hyndman-Fan type 7); recorded for reproducibility
DECIMAL_PLACES = 8       # quantiles serialized with 8 decimals (decimal-return units)

FORECAST_ISSUE_ET = "15:30"   # t_f on S (timing.through.forecast_issue)
SHARED_WINDOW = (date(2026, 10, 1), date(2026, 11, 30))
UNIVERSE = ("COST", "WMT", "TGT", "TXN", "NXPI", "ADI")

MODEL_ID = "claude-opus-5-5"
MODEL_TRAINING_CUTOFF = date(2026, 6, 30)   # provider-stated: end of June 2026 (section 4.4)
# USD per 1M tokens for MODEL_ID (claude-api skill pricing table, cached 2026-11-03)
PRICE_IN_PER_MTOK = 4.00
PRICE_OUT_PER_MTOK = 20.00
PRICE_CACHE_READ_PER_MTOK = 0.20
PRICE_CACHE_WRITE_PER_MTOK = 5.00

PROSPECTIVE_EVENTS = (
    # event_id (WF-0 style ISSUER-FYyyyyQq), ticker, release_date, planned_class, legacy_event_id (section 8.6)
    ("AVGO-2026Q4", "AVGO", date(2026, 12, 9), "AMC", "AVGO-2026-12-09"),
    ("COST-2027Q1", "COST", date(2026, 12, 10), "AMC", "COST-2026-12-10"),
)
# legacy / CLI aliases -> current event ids (event ids are otherwise opaque)
PROSPECTIVE_ALIASES = {"AVGO-2026-12-09": "AVGO-2026Q4", "COST-2026-12-10": "COST-2027Q1",
                       "AVGO-FY2026Q4": "AVGO-2026Q4", "COST-FY2027Q1": "COST-2027Q1"}

DEFAULT_DATA_ROOT = "/local/home/oliaalex/options_universe/data_raw"
DEFAULT_LAKE_ROOT = "/local/home/oliaalex/desk_lake"
DATA_ROOT_VARS = ("DESK_DATA_ROOT",)
LAKE_ROOT_VARS = ("LAKE_ROOT", "DESK_LAKE_ROOT", DESK_LAKE_DIR)   # same order as desk.research.config


def _env_path(names: tuple[str, ...], default: str) -> Path:
    for n in names:
        v = os.environ.get(n)
        if v:
            return Path(v)
    return Path(default)


def default_data_root() -> Path:
    return _env_path(DATA_ROOT_VARS, DEFAULT_DATA_ROOT)


def default_lake_root() -> Path:
    return _env_path(LAKE_ROOT_VARS, DEFAULT_LAKE_ROOT)


@dataclass(frozen=True)
class ForecastConfig:
    data_root: Path = field(default_factory=default_data_root)
    lake_root: Path = field(default_factory=default_lake_root)
    model_id: str = field(default_factory=lambda: os.environ.get("MODEL_ID", MODEL_ID))
    max_concurrency: int = 4
    max_spend_usd: float = field(default_factory=lambda: float(os.environ.get("DESK_FORECAST_MAX_USD", "30")))
    max_tool_rounds: int = 8
    max_tokens: int = 16000
    use_youcom: bool = False   # section 22.4: optional, prospective only

    @property
    def out_dir(self) -> Path:
        return self.lake_root / "forecast"

    @property
    def cache_dir(self) -> Path:
        return self.out_dir / "cache"
