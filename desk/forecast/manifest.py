"""Shared manifest (section 8.2): execution-universe events in 2026-10-01..2026-11-30 plus the 35-event
broader cohort (partition 'cohort'). Built from the event calendar only, never from outcomes."""
from __future__ import annotations

import hashlib
import json
from datetime import timezone

import pandas as pd

from .config import SHARED_WINDOW, UNIVERSE, ForecastConfig
from .data import in_shared_window, load_events, t_f_for

MANIFEST_COLUMNS = ["event_id", "ticker", "release_date", "planned_class", "timing_class", "S", "N",
                    "partition", "component", "t_f_utc", "quotes_available", "cohort_hash", "events_basis"]


def build_shared_manifest(cfg: ForecastConfig, events: pd.DataFrame | None = None) -> pd.DataFrame:
    ev = load_events(cfg) if events is None else events.copy()
    ev["release_date"] = pd.to_datetime(ev["release_date"]).dt.date
    in_win = ev["release_date"].map(in_shared_window)
    exec_mask = ev["ticker"].isin(UNIVERSE) & in_win & ~ev["partition"].isin(["cohort", "prospective"])
    cohort_mask = ev["partition"] == "cohort"
    m = ev[exec_mask | cohort_mask].copy()
    m["component"] = ["EXECUTION" if t in UNIVERSE and p != "cohort" else "COHORT"
                      for t, p in zip(m["ticker"], m["partition"])]
    m["S"] = pd.to_datetime(m["S"]).dt.date
    m["N"] = pd.to_datetime(m["N"]).dt.date
    m["t_f_utc"] = [pd.Timestamp(t_f_for(s)) for s in m["S"]]
    if "quotes_available" not in m.columns:
        m["quotes_available"] = _quotes_from_databento_manifest(cfg, m)
    m["cohort_hash"] = [hashlib.sha256((t + "v2.1").encode()).hexdigest() for t in m["ticker"]]
    m["events_basis"] = m.get("basis", "UNKNOWN")
    m = m.sort_values(["t_f_utc", "ticker"]).reset_index(drop=True)
    return m[MANIFEST_COLUMNS]


def _quotes_from_databento_manifest(cfg: ForecastConfig, m: pd.DataFrame) -> list[bool]:
    keys = set()
    for name in ("MANIFEST_6issuers.csv", "MANIFEST_cohort.csv", "MANIFEST_fix_cost.csv"):
        p = cfg.data_root / "databento" / name
        if p.exists():
            d = pd.read_csv(p)
            keys |= set(zip(d["ticker"], d["release"].astype(str)))
    return [(t, r.isoformat()) in keys for t, r in zip(m["ticker"], m["release_date"])]


def denominators(m: pd.DataFrame) -> dict:
    return {
        "window": [SHARED_WINDOW[0].isoformat(), SHARED_WINDOW[1].isoformat()],
        "n_events": int(len(m)),
        "n_execution": int((m["component"] == "EXECUTION").sum()),
        "n_cohort": int((m["component"] == "COHORT").sum()),
        "n_quotes_available": int(m["quotes_available"].sum()),
        "execution_events": sorted(m.loc[m["component"] == "EXECUTION", "event_id"].tolist()),
        "expected": {"n_execution": 5, "n_cohort": 35, "n_events": 40},
    }


def write_shared_manifest(cfg: ForecastConfig, m: pd.DataFrame, dry_run: bool = False) -> dict:
    den = denominators(m)
    h = hashlib.sha256(m.astype(str).to_csv(index=False).encode()).hexdigest()
    den["manifest_sha256"] = h
    if not dry_run:
        cfg.out_dir.mkdir(parents=True, exist_ok=True)
        out = m.copy()
        out["t_f_utc"] = pd.to_datetime(out["t_f_utc"], utc=True)
        out.to_parquet(cfg.out_dir / "shared_manifest.parquet", index=False)
        (cfg.out_dir / "shared_manifest_denominators.json").write_text(json.dumps(den, indent=2) + "\n")
    return den
