"""Decision-side features available at t0: historical reaction move and ratio (7.5), G1 (9.3).

hist_move = mean of the issuer's K = 8 most recent reaction moves whose availability is strictly before t0
(minimum 4, otherwise None -> NO_FEATURE_SUPPORT). Reaction move availability is the 16:00 ET close of N (4.6);
resolved_moves.parquet carries it as `available_at` (UTC).
"""
from __future__ import annotations

import math
from datetime import datetime
from decimal import Decimal

import pandas as pd

FEATURE_QUANT = Decimal("1e-12")


def _dec(x) -> Decimal | None:
    if x is None:
        return None
    if isinstance(x, Decimal):
        return x
    try:
        if pd.isna(x):
            return None
    except (TypeError, ValueError):
        pass
    f = float(x)
    if not math.isfinite(f):
        return None
    return Decimal(repr(f))


def q12(x: Decimal | None) -> Decimal | None:
    return None if x is None else x.quantize(FEATURE_QUANT)


def _utc(ts) -> pd.Timestamp:
    t = pd.Timestamp(ts)
    return t.tz_localize("UTC") if t.tzinfo is None else t.tz_convert("UTC")


def hist_move(moves: pd.DataFrame | None, ticker: str, t0: datetime, k: int = 8, k_min: int = 4
              ) -> tuple[Decimal | None, int, tuple[str, ...]]:
    """Returns (mean move or None, count used, release dates used)."""
    if moves is None or len(moves) == 0:
        return None, 0, ()
    m = moves[moves["ticker"] == ticker]
    if len(m) == 0:
        return None, 0, ()
    avail = pd.to_datetime(m["available_at"], utc=True)
    m = m[(avail < _utc(t0)) & m["move_abs"].notna()]
    if "status" in m.columns:
        m = m[m["status"].fillna("OK") == "OK"]
    if "data_quality_flags" in m.columns:
        m = m[~m["data_quality_flags"].astype(str).str.contains("CORPORATE_ACTION", na=False)]
    m = m.sort_values("release_date", ascending=False).head(k)
    vals = [_dec(v) for v in m["move_abs"]]
    vals = [v for v in vals if v is not None]
    if len(vals) < k_min:
        return None, len(vals), ()
    mean = sum(vals, Decimal(0)) / len(vals)
    return q12(mean), len(vals), tuple(str(pd.Timestamp(d).date()) for d in m["release_date"])


def ratio(hist: Decimal | None, im0: Decimal | None) -> Decimal | None:
    if hist is None or im0 is None or im0 <= 0:
        return None
    return hist / im0          # exact Decimal division, as in the A0 snapshot (no quantization)


def load_g1(path, event_id: str, cutoff: datetime | None = None, policy: str | None = None) -> Decimal | None:
    """G1 for one event from research/features.parquet; None if absent/UNKNOWN or not available by cutoff."""
    try:
        df = pd.read_parquet(path)
    except Exception:
        return None
    return g1_from_frame(df, event_id, cutoff, policy)


def g1_from_frame(df: pd.DataFrame | None, event_id: str, cutoff: datetime | None = None,
                  policy: str | None = None) -> Decimal | None:
    """G1 for (event, policy) from A3's research/features.parquet.

    Unknown / unobserved G1 (G1_status != OBSERVED, e.g. COST) -> None. Availability: the row's research cutoff
    (cutoff_utc, 09:30 ET on the decision session) or available_at must be strictly before `cutoff`.
    """
    if df is None or len(df) == 0:
        return None
    col = "G1" if "G1" in df.columns else ("g1" if "g1" in df.columns else None)
    if col is None:
        return None
    r = df[df["event_id"] == event_id]
    if policy is not None and "policy" in r.columns:
        r = r[r["policy"] == policy]
    if "G1_status" in r.columns:
        r = r[r["G1_status"].astype(str) == "OBSERVED"]
    if cutoff is not None:
        for c in ("available_at", "cutoff_utc"):
            if c in r.columns:
                r = r[pd.to_datetime(r[c], utc=True) < _utc(cutoff)]
    if len(r) == 0:
        return None
    return q12(_dec(r.iloc[-1][col]))
