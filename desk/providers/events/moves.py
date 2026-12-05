"""Resolved reaction moves -> $LAKE_ROOT/calendar/resolved_moves.parquet (evaluator-side labels with available_at).

m = |close(N) / close(S) - 1| on Yahoo split-adjusted daily closes (Close column; Alpaca SIP bars unavailable).
available_at = the 16:00 ET close of N (actual close on early-close days), UTC.
Rows are every OK release from releases.parquet (EDGAR+Yahoo agreement); AMBIGUOUS / OFF_CYCLE releases are
excluded upstream. status != 'OK' rows carry a reason code and a null move:
  NO_PRICE          close(S) or close(N) missing in the price files
  CORPORATE_ACTION  stock split recorded on a date in (S, N]
  NOT_RESOLVED      N's close is after the data cutoff (2026-12-04)
"""
from __future__ import annotations

from datetime import date

import pandas as pd

from desk.lake.api import _daily
from desk.lake.paths import calendar_dir, spot_dir

from .event_ids import assign_event_ids
from .releases import resolve_all
from .sessions import session_close, window_for_planned

DATA_CUTOFF = date(2026, 12, 4)


def _prospective_keys():
    from .calendar import PROSPECTIVE

    return [(tk, rd) for tk, rd, _, _ in PROSPECTIVE]


def build_moves(rel: pd.DataFrame | None = None) -> pd.DataFrame:
    rel = resolve_all() if rel is None else rel
    ok = rel[rel["status"] == "OK"].sort_values(["ticker", "release_date"])
    px = _daily()
    ids = assign_event_ids(list(zip(ok["ticker"], ok["release_date"])) + _prospective_keys())
    rows = []
    for r in ok.itertuples(index=False):
        w = window_for_planned(r.release_date, r.release_class)
        S, N = w.S, w.N
        status, cS, cN = "OK", None, None
        try:
            cS = float(px.at[(r.ticker, S), "Close"])
            cN = float(px.at[(r.ticker, N), "Close"])
        except KeyError:
            status = "NOT_RESOLVED" if N > DATA_CUTOFF else "NO_PRICE"
        if status == "OK":
            seg = px.loc[r.ticker]
            seg = seg[(seg.index > S) & (seg.index <= N)]
            if (seg["Stock Splits"].fillna(0) != 0).any():
                status = "CORPORATE_ACTION"
        move = abs(cN / cS - 1) if status == "OK" else None
        eid = ids[(r.ticker, r.release_date)]
        rows.append(dict(event_id=eid["event_id"], legacy_event_id=eid["legacy_event_id"], ticker=r.ticker, release_date=r.release_date,
                         release_class=r.release_class, S=S, N=N, close_S=cS, close_N=cN, move_abs=move,
                         available_at=pd.Timestamp(session_close(N)), status=status,
                         source="yahoo_daily_close_split_adjusted", edgar_accession=r.accession))
    return pd.DataFrame(rows)


def prior_support(moves: pd.DataFrame, events: pd.DataFrame, min_prior: int = 12) -> pd.DataFrame:
    """Count OK moves available (available_at <= t0 of THROUGH) before each cohort/prospective event."""
    out = []
    for e in events[events["partition"].isin(["cohort", "prospective"])].itertuples(index=False):
        m = moves[(moves["ticker"] == e.ticker) & (moves["status"] == "OK") & (moves["available_at"] <= e.t0_through_utc)]
        out.append(dict(event_id=e.event_id, n_prior=len(m), enough=len(m) >= min_prior))
    return pd.DataFrame(out)


def write_moves() -> int:
    rel_p = calendar_dir() / "releases.parquet"
    rel = pd.read_parquet(rel_p) if rel_p.exists() else None
    mv = build_moves(rel)
    calendar_dir().mkdir(parents=True, exist_ok=True)
    mv.to_parquet(calendar_dir() / "resolved_moves.parquet", index=False)
    spot_dir().mkdir(parents=True, exist_ok=True)
    _daily().reset_index().rename(columns={"Close": "close", "Stock Splits": "splits", "Dividends": "dividends"}) \
        .to_parquet(spot_dir() / "daily_close.parquet", index=False)
    print("resolved_moves rows", len(mv), mv["status"].value_counts().to_dict())
    ev_p = calendar_dir() / "events.parquet"
    if ev_p.exists():
        sup = prior_support(mv, pd.read_parquet(ev_p))
        short = sup[~sup["enough"]]
        print(f"cohort/prospective events with >=12 prior resolved moves: {int(sup['enough'].sum())}/{len(sup)}")
        for s in short.itertuples(index=False):
            print(f"  SHORT HISTORY {s.event_id}: {s.n_prior} prior moves")
    return 0
