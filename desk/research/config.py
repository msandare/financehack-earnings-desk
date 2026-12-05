"""A3 research configuration: paths, universe, peer map, cutoff rules.

Secret-free. Paths come from env vars with the team dev-desktop defaults (docs/DATA.md).
"""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

from desk.contracts.env import DESK_LAKE_DIR

UNIVERSE: tuple[str, ...] = ("COST", "WMT", "TGT", "TXN", "NXPI", "ADI")

# Peer map is configuration, not inferred (spec 9.1). Order = typical reporting order in a cycle.
PEER_CHAINS: dict[str, tuple[str, ...]] = {
    "semis": ("TXN", "NXPI", "ADI"),
    "retail": ("TGT", "WMT", "COST"),
}
PEERS: dict[str, tuple[str, ...]] = {
    "TXN": ("NXPI", "ADI"),
    "NXPI": ("TXN", "ADI"),
    "ADI": ("TXN", "NXPI"),
    "COST": ("WMT", "TGT"),
    "WMT": ("TGT", "COST"),
    "TGT": ("WMT", "COST"),
}
# "Same period" for peer_releases: peer releases within this many days before the cutoff.
PEER_LOOKBACK_DAYS = 60

# G1 is undefined for COST (no quarterly guidance) -> UNKNOWN by rule (spec 9.3).
G1_ISSUERS: tuple[str, ...] = ("TXN", "NXPI", "ADI", "WMT", "TGT")

# Research cutoff t_r = 09:30 ET on the policy's decision session (spec 4.2, 16.1 timing.research_start).
RESEARCH_START_ET = "09:30"
# Decision session per policy: THROUGH -> S, RUNUP -> S-3.
POLICY_SESSION_COLUMN = {"THROUGH": "S", "RUNUP": "S_minus_3"}

PARTITIONS = {
    "train": ("2024-01-01", "2025-12-31"),
    "validation": ("2026-01-01", "2026-06-30"),
    "test": ("2026-07-01", "2026-11-30"),
}

# Retrieval limits per job (spec 9.1).
MAX_RETRIEVAL_ROUNDS = 3
MAX_NEWS_CALLS_PER_JOB = 3


def data_root() -> Path:
    return Path(os.environ.get("DESK_DATA_ROOT", "/local/home/oliaalex/options_universe/data_raw"))


def lake_root() -> Path:
    for name in ("LAKE_ROOT", "DESK_LAKE_ROOT", DESK_LAKE_DIR):
        if os.environ.get(name):
            return Path(os.environ[name])
    return Path("/local/home/oliaalex/desk_lake")


@dataclass(frozen=True)
class ResearchPaths:
    data_root: Path = field(default_factory=data_root)
    lake_root: Path = field(default_factory=lake_root)

    @property
    def edgar_docs(self) -> Path:
        return self.data_root / "edgar" / "docs"

    @property
    def finnhub_news(self) -> Path:
        return self.data_root / "finnhub" / "news"

    @property
    def out_dir(self) -> Path:
        return self.lake_root / "research"

    @property
    def events(self) -> Path:
        return self.lake_root / "calendar" / "events.parquet"

    @property
    def resolved_moves(self) -> Path:
        return self.lake_root / "calendar" / "resolved_moves.parquet"

    @property
    def cache_dir(self) -> Path:
        return self.out_dir / "cache"
