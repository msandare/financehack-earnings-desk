"""Decision-side data access for the move-forecast lane.

Event calendar and resolved reaction moves come from the A1/A2 lake
(``$LAKE_ROOT/calendar/events.parquet`` and ``resolved_moves.parquet``). Until those exist, documented
fallbacks are used and every row records its ``basis``:

* events: ``DATA_ROOT/cohort/cohort_events.csv`` + the five execution-universe events of section 8.2,
  S/N computed on the XNYS calendar (section 3.2). basis = FALLBACK_COHORT_CSV.
* resolved moves: EarningsWatcher ``close_move_pct`` (CC BY 4.0), |close-to-close move| on the reaction
  day. Release class is not in that file, so available_at is set conservatively to the 16:00 ET close of
  the session after report_date (the later of the AMC/BMO reaction closes). basis = EARNINGSWATCHER.

Every lookup of past moves goes through :meth:`MoveStore.resolved_before`, which filters on
``available_at <= cutoff`` (section 4.6). The target event's own move has available_at = close(N) > t_f and
can never be returned for its own forecast.
"""
from __future__ import annotations

import functools
from datetime import date, datetime, time, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd

from .config import FORECAST_ISSUE_ET, SHARED_WINDOW, UNIVERSE, ForecastConfig

ET = ZoneInfo("America/New_York")

EXECUTION_EVENTS_FALLBACK = (  # section 8.2 execution-universe events, classes per section 3.1
    ("TXN", "2026-10-21", "AMC"), ("NXPI", "2026-10-27", "AMC"), ("TGT", "2026-11-18", "BMO"),
    ("WMT", "2026-11-19", "BMO"), ("ADI", "2026-11-24", "BMO"),
)


@functools.lru_cache(maxsize=1)
def _cal():
    import exchange_calendars as xc
    return xc.get_calendar("XNYS")


def session_s_n(release: date, release_class: str) -> tuple[date, date]:
    """S and N per section 3.2 for AMC/BMO release on calendar date ``release``."""
    cal = _cal()
    ts = pd.Timestamp(release)
    if release_class == "AMC":
        s = ts if cal.is_session(ts) else cal.date_to_session(ts, direction="previous")
        n = cal.next_session(s)
    elif release_class == "BMO":
        n = ts if cal.is_session(ts) else cal.date_to_session(ts, direction="next")
        s = cal.previous_session(n)
    else:
        raise ValueError(f"SESSION_UNSUPPORTED: class {release_class}")
    return s.date(), n.date()


def at_et(d: date, hhmm: str) -> datetime:
    h, m = (int(x) for x in hhmm.split(":"))
    return datetime.combine(d, time(h, m), tzinfo=ET).astimezone(timezone.utc)


def t_f_for(s: date) -> datetime:
    """t_f = 15:30 ET on S, in UTC (section 4.2)."""
    return at_et(s, FORECAST_ISSUE_ET)


def close_utc(d: date) -> datetime:
    return pd.Timestamp(_cal().closes[pd.Timestamp(d)]).to_pydatetime().astimezone(timezone.utc)


def _to_date(x) -> date:
    return pd.Timestamp(x).date()


# ----------------------------------------------------------------------------------------- events
def load_events(cfg: ForecastConfig) -> pd.DataFrame:
    p = cfg.lake_root / "calendar" / "events.parquet"
    if p.exists():
        ev = pd.read_parquet(p)
        ev["basis"] = "LAKE_EVENTS"
        for c in ("release_date", "S", "N"):
            if c in ev.columns:
                ev[c] = ev[c].map(_to_date)
        if "planned_class" not in ev.columns and "release_class" in ev.columns:
            ev["planned_class"] = ev["release_class"]
        return ev
    return _fallback_events(cfg)


def _fallback_events(cfg: ForecastConfig) -> pd.DataFrame:
    rows = []
    for tk, rel, cls in EXECUTION_EVENTS_FALLBACK:
        rows.append((tk, rel, cls, "test"))
    co = pd.read_csv(cfg.data_root / "cohort" / "cohort_events.csv")
    for r in co.itertuples():
        rows.append((r.ticker, r.release, r.cls, "cohort"))
    out = []
    for tk, rel, cls, part in rows:
        d = _to_date(rel)
        s, n = session_s_n(d, cls)
        out.append({"event_id": f"{tk}-{d.isoformat()}", "ticker": tk, "release_date": d,
                    "planned_class": cls, "timing_class": "CONFIRMED" if part != "cohort" else "EDGAR_YAHOO_AGREE",
                    "S": s, "N": n, "partition": part, "basis": "FALLBACK_COHORT_CSV"})
    return pd.DataFrame(out)


# ----------------------------------------------------------------------------------------- moves
class MoveStore:
    """Resolved reaction moves m = |close(N)/close(S) - 1| with label available_at (UTC)."""

    def __init__(self, df: pd.DataFrame, basis: str):
        df = df.copy()
        df["release_date"] = df["release_date"].map(_to_date)
        df["available_at"] = pd.to_datetime(df["available_at"], utc=True)
        df = df[np.isfinite(df["move_abs"].astype(float))]
        df["move_abs"] = df["move_abs"].astype(float).abs()
        df = df.drop_duplicates(["ticker", "release_date"]).sort_values(["available_at", "ticker"])
        self.df = df.reset_index(drop=True)
        self.basis = basis

    @classmethod
    def load(cls, cfg: ForecastConfig, source: str = "auto") -> "MoveStore":
        p = cfg.lake_root / "calendar" / "resolved_moves.parquet"
        if source in ("auto", "lake") and p.exists():
            df = pd.read_parquet(p)
            if "status" in df.columns:
                df = df[df["status"] == "OK"]
            return cls(df[["ticker", "release_date", "move_abs", "available_at"]], "LAKE_RESOLVED_MOVES")
        if source == "lake":
            raise FileNotFoundError(p)
        return cls(_earningswatcher_moves(cfg.data_root), "EARNINGSWATCHER")

    def resolved_before(self, cutoff: datetime, ticker: str | None = None) -> pd.DataFrame:
        d = self.df[self.df["available_at"] <= pd.Timestamp(cutoff)]
        if ticker is not None:
            d = d[d["ticker"] == ticker]
        return d

    def content_hash(self) -> str:
        import hashlib
        h = hashlib.sha256()
        for r in self.df.itertuples():
            h.update(f"{r.ticker}|{r.release_date}|{r.move_abs:.10f}|{r.available_at.isoformat()}\n".encode())
        return h.hexdigest()


def _earningswatcher_moves(data_root: Path) -> pd.DataFrame:
    ew = pd.read_csv(data_root / "earningswatcher" / "repo" / "earnings_implied_moves.csv")
    ew = ew.dropna(subset=["close_move_pct"])
    cal = _cal()
    out = []
    for r in ew.itertuples():
        d = pd.Timestamp(r.report_date)
        try:
            s0 = d if cal.is_session(d) else cal.date_to_session(d, direction="next")
            n_late = cal.next_session(s0)
        except Exception:  # noqa: BLE001 - outside calendar bounds
            continue
        out.append({"ticker": r.symbol, "release_date": d.date(), "move_abs": abs(float(r.close_move_pct)) / 100.0,
                    "available_at": pd.Timestamp(cal.closes[n_late])})
    return pd.DataFrame(out)


def in_shared_window(d: date) -> bool:
    return SHARED_WINDOW[0] <= d <= SHARED_WINDOW[1]


def is_execution_issuer(ticker: str) -> bool:
    return ticker in UNIVERSE
