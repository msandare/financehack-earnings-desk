"""Filesystem roots for Workstream A data (env-overridable, never committed)."""
import os
from pathlib import Path

DATA_ROOT = Path(os.environ.get("DESK_DATA_ROOT", "/local/home/oliaalex/options_universe/data_raw"))
LAKE_ROOT = Path(os.environ.get("DESK_LAKE_ROOT", "/local/home/oliaalex/desk_lake"))
REPO_ROOT = Path(__file__).resolve().parents[2]
MANIFEST = REPO_ROOT / "data" / "MANIFEST.sha256"


def calendar_dir() -> Path:
    return LAKE_ROOT / "calendar"


def quotes_dir() -> Path:
    return LAKE_ROOT / "quotes"


def spot_dir() -> Path:
    return LAKE_ROOT / "spot"
