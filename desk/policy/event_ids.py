"""Event-id translation. event_id is opaque (A1's new format "NXPI-2025Q3"); legacy date-based ids
("NXPI-2025-10-27") are mapped through $LAKE_ROOT/calendar/event_id_map.parquet (columns event_id,
legacy_event_id) when it exists.
"""
from __future__ import annotations

from functools import lru_cache
from pathlib import Path

import pandas as pd

from desk.policy.config import lake_root


def map_path() -> Path:
    return lake_root() / "calendar" / "event_id_map.parquet"


@lru_cache(maxsize=4)
def _load(path: str, mtime: float) -> tuple[dict, dict]:
    df = pd.read_parquet(path)
    new_col = "event_id"
    old_col = "legacy_event_id" if "legacy_event_id" in df.columns else next(
        (c for c in df.columns if c != new_col and "legacy" in c), None)
    if old_col is None or new_col not in df.columns:
        return {}, {}
    df = df[[new_col, old_col]].dropna()
    return dict(zip(df[old_col].astype(str), df[new_col].astype(str))), dict(zip(df[new_col].astype(str),
                                                                                 df[old_col].astype(str)))


def _maps() -> tuple[dict, dict]:
    p = map_path()
    if not p.exists():
        return {}, {}
    return _load(str(p), p.stat().st_mtime)


def to_new(event_id: str) -> str:
    """Legacy id -> new id (identity when unmapped)."""
    return _maps()[0].get(event_id, event_id)


def to_legacy(event_id: str) -> str:
    return _maps()[1].get(event_id, event_id)


def aliases(event_id: str) -> set[str]:
    """Every id the same release may be stored under (new, legacy)."""
    return {event_id, to_new(event_id), to_legacy(event_id)}
