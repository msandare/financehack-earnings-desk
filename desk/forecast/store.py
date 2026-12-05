"""A6 factory for historical replay wiring (AGENTS.md "Factories Workstream A must expose").

    desk.forecast.store:load_move_forecasts(cfg) -> list[desk.contracts.types.MoveForecast]

Reads ``<lake>/forecast/move_forecasts.parquet`` (file name ``RUN_FILES["move_forecasts"]``) written by
``python -m desk.forecast run --cohort shared``. Lake root resolution: config key ``forecast.lake_root`` or
``lake.root`` if present, else env ``LAKE_ROOT`` / ``DESK_LAKE_ROOT`` / ``DESK_LAKE_DIR`` (desk.contracts.env),
else the local default. Returns AGENT and HIST_BASELINE records (every status: OK / ABSTAIN / INVALID), sorted
by (issued_at, event_id, source). A6's side-table flags are available via :func:`load_issued_forecasts`.
Event ids are opaque strings taken from the file.
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from desk.contracts.env import RUN_FILES
from desk.contracts.types import MoveForecast

from .config import default_lake_root
from .record import IssuedForecast, decode_record

SOURCES = ("AGENT", "HIST_BASELINE")


def move_forecasts_path(cfg: Any = None) -> Path:
    root = None
    if cfg is not None and hasattr(cfg, "get"):
        root = cfg.get("forecast.lake_root") or cfg.get("lake.root")
    base = Path(root) if root else default_lake_root()
    return base / "forecast" / RUN_FILES["move_forecasts"]


def _row_to_issued(row: dict) -> IssuedForecast:
    flags = tuple(json.loads(row["flags"])) if isinstance(row.get("flags"), str) and row["flags"] else ()
    body = row.get("contract_json")
    if not isinstance(body, str) or not body:
        body = row["canonical_json"]          # pre-contract files: same keys + flags (ignored by the codec)
    d = json.loads(body)
    return IssuedForecast(decode_record(d), flags or tuple(d.get("flags") or ()))


def load_issued_forecasts(cfg: Any = None, path: str | Path | None = None) -> list[IssuedForecast]:
    import pandas as pd

    p = Path(path) if path else move_forecasts_path(cfg)
    if not p.exists():
        raise FileNotFoundError(f"{p}: run `python -m desk.forecast run --cohort shared` first")
    df = pd.read_parquet(p)
    df = df[df["source"].isin(SOURCES)]
    out = [_row_to_issued(r) for r in df.to_dict(orient="records")]
    out.sort(key=lambda f: (f.issued_at, f.event_id, str(f.source)))
    return out


def load_move_forecasts(cfg: Any = None, path: str | Path | None = None) -> list[MoveForecast]:
    """AGENT + HIST_BASELINE contract records from the lake (see module docstring)."""
    return [f.record for f in load_issued_forecasts(cfg, path)]
