"""Filesystem roots for Workstream A data (env-overridable, never committed).

DATA_ROOT (raw licensed downloads): $DESK_DATA_ROOT, else $DATA_ROOT, else the local default.
LAKE_ROOT (derived Parquet lake):    $DESK_LAKE_DIR (desk.contracts.env name), else $DESK_LAKE_ROOT, else $LAKE_ROOT,
                                     else the local default. Both are read at import time.
"""
import os
from pathlib import Path

from desk.contracts.env import DESK_LAKE_DIR

DEFAULT_DATA_ROOT = "/local/home/oliaalex/options_universe/data_raw"
DEFAULT_LAKE_ROOT = "/local/home/oliaalex/desk_lake"


def _first_env(*names: str, default: str) -> Path:
    for n in names:
        v = os.environ.get(n)
        if v:
            return Path(v)
    return Path(default)


DATA_ROOT = _first_env("DESK_DATA_ROOT", "DATA_ROOT", default=DEFAULT_DATA_ROOT)
LAKE_ROOT = _first_env(DESK_LAKE_DIR, "DESK_LAKE_ROOT", "LAKE_ROOT", default=DEFAULT_LAKE_ROOT)
REPO_ROOT = Path(__file__).resolve().parents[2]
MANIFEST = REPO_ROOT / "data" / "MANIFEST.sha256"
MANIFEST_EXTRA = Path(__file__).resolve().parent / "MANIFEST_extra.sha256"  # Saturday free downloads (Yahoo, EDGAR)


def calendar_dir() -> Path:
    return LAKE_ROOT / "calendar"


def quotes_dir() -> Path:
    return LAKE_ROOT / "quotes"


def spot_dir() -> Path:
    return LAKE_ROOT / "spot"


def data_available() -> bool:
    return DATA_ROOT.is_dir()


def lake_available() -> bool:
    return (LAKE_ROOT / "calendar" / "events.parquet").exists()


def partition_path(schema: str, ticker: str, day: str) -> Path:
    """Parquet partition for one (schema, ticker, day). Lives here (not in convert.py) so read-side code never
    imports the DBN converter, which needs databento (import-linter contract (e))."""
    sub = "definitions" if schema == "definition" else "cbbo1m"
    return quotes_dir() / sub / f"ticker={ticker}" / f"day={day}" / "part.parquet"
