"""A2 factories: contracts-protocol adapters over the local Parquet lake (historical replay wiring).

open_quote_source(cfg)        -> LakeQuoteSource  (QuoteFrameSource; execution/evaluator side only)
open_bar_source(cfg)          -> LakeBarSource    (DailyBarSource)
open_asof_view(cfg, cutoff)   -> LakeAsOfView     (AsOfView; decision side, nothing after `cutoff`)

Leg identity: OPRA instrument_ids are reassigned every session, so `Leg.raw_symbol` is the persistent key.
leg_quote() re-resolves raw_symbol to the instrument_id defined on frame_end's ET session day (definition
received <= frame_end) and returns that day's id in LegQuote.instrument_id. Leg.instrument_id is ignored.

Carry-forward (6.4) is desk.lake.api.leg_quote: same regular session, same definition interval, most recent
record admissible, no registered gap. Mapping to the contract:
  admissible                       -> LegQuote(status=OK)
  bid side empty (price null/0, size 0) with a valid ask -> LegQuote(status=ZERO_BID, bid=0, bid_size=0)
  anything else (no record, no definition, crossed, cross-session, gap, outside session) -> None
Config (optional, untyped): lake.strict_degraded (bool, default false) treats Databento-degraded days as gaps.
"""
from __future__ import annotations

import re
from datetime import date, datetime
from decimal import Decimal
from functools import lru_cache
from typing import Sequence

import pandas as pd

from desk.contracts.clock import UTC
from desk.contracts.enums import LabelKind, LegQuoteStatus
from desk.contracts.types import Leg, LegQuote, SpotQuote

from . import api
from .paths import calendar_dir, quotes_dir


def _cfg_get(cfg, key: str, default=None):
    if cfg is None:
        return default
    get = getattr(cfg, "get", None)
    return get(key, default) if callable(get) else default


@lru_cache(maxsize=1)
def _lake_tickers() -> frozenset[str]:
    d = quotes_dir() / "definitions"
    if not d.is_dir():
        return frozenset()
    return frozenset(p.name.split("=", 1)[1] for p in d.iterdir() if p.name.startswith("ticker="))


def underlying_of(raw_symbol: str) -> str:
    """Lake partition ticker for an OCC symbol: the 6-char root, without an adjusted-series digit suffix."""
    root = raw_symbol[:6].strip()
    if root in _lake_tickers():
        return root
    return re.sub(r"\d+$", "", root)


def _dt(ts) -> datetime:
    return pd.Timestamp(ts).tz_convert("UTC").to_pydatetime()


class LakeQuoteSource:
    """QuoteFrameSource over cbbo-1m + definition partitions."""

    def __init__(self, strict_degraded: bool = False, gaps: Sequence[tuple[datetime, datetime]] = ()):
        self.strict_degraded = strict_degraded
        self.gaps = list(gaps)

    def instrument_id_on(self, leg: Leg, frame_end: datetime) -> int | None:
        k = api._utc(frame_end)
        day = api.session_day(k)
        d = api.definitions(underlying_of(leg.raw_symbol), day, as_of_utc=k)
        if d.empty:
            return None
        hit = d[d["raw_symbol"] == leg.raw_symbol]
        return int(hit["instrument_id"].iloc[0]) if len(hit) == 1 else None

    def leg_quote(self, leg: Leg, frame_end: datetime) -> LegQuote | None:
        iid = self.instrument_id_on(leg, frame_end)
        if iid is None:
            return None
        raw = api.leg_quote(underlying_of(leg.raw_symbol), iid, frame_end, gaps=self.gaps,
                            strict_degraded=self.strict_degraded)
        k = _dt(raw.frame_end)
        if raw.reason is None:
            return LegQuote(instrument_id=iid, frame_end=k, bid=raw.bid, ask=raw.ask, bid_size=int(raw.bid_sz),
                            ask_size=int(raw.ask_sz), record_ts=_dt(raw.last_ts_recv), status=LegQuoteStatus.OK)
        if raw.reason == "ZERO_BID_LEG":
            return LegQuote(instrument_id=iid, frame_end=k, bid=Decimal(0), ask=raw.ask, bid_size=0,
                            ask_size=int(raw.ask_sz), record_ts=_dt(raw.last_ts_recv), status=LegQuoteStatus.ZERO_BID)
        return None


class LakeBarSource:
    """DailyBarSource: Yahoo split-adjusted daily Close (Alpaca SIP bars unavailable; CONTRACT_REQUESTS.md)."""

    def close(self, issuer: str, session: date) -> Decimal | None:
        return api.daily_close(issuer, session, adjusted=True)


@lru_cache(maxsize=1)
def _resolved_moves() -> pd.DataFrame:
    p = calendar_dir() / "resolved_moves.parquet"
    return pd.read_parquet(p) if p.exists() else pd.DataFrame()


class LakeAsOfView:
    """AsOfView at `cutoff`: spot and chain from the last minute boundary <= cutoff; resolved reaction moves with
    available_at <= cutoff. documents() is empty: research documents live in the A3 store, not the lake."""

    def __init__(self, cutoff: datetime):
        if cutoff.tzinfo is None:
            raise ValueError("cutoff must be timezone-aware (UTC)")
        self.cutoff = cutoff.astimezone(UTC)

    def documents(self, issuer: str, kinds: Sequence[str]) -> list:
        return []

    def spot(self, issuer: str) -> SpotQuote | None:
        return api.spot_at(issuer, self.cutoff)

    def chain(self, issuer: str) -> list[dict]:
        k = pd.Timestamp(self.cutoff).floor("min")
        ch = api.chain_at(issuer, k)
        cols = ["instrument_id", "raw_symbol", "right", "strike", "expiration", "multiplier", "bid", "ask",
                "bid_sz", "ask_sz", "last_ts_recv", "time_since_last_record_s"]
        rows = ch[cols].to_dict("records")
        for r in rows:
            r["last_ts_recv"] = _dt(r["last_ts_recv"])
            r["frame_end"] = _dt(k)
        return rows

    def resolved_events(self, issuer: str | None, label_kind: str | None = None) -> list[dict]:
        if label_kind not in (None, LabelKind.REACTION_MOVE, LabelKind.REACTION_MOVE.value):
            return []  # exit-bid / PnL labels are evaluator-owned (A9); the lake only holds reaction moves
        m = _resolved_moves()
        if m.empty:
            return []
        m = m[(m["status"] == "OK") & (m["available_at"] <= pd.Timestamp(self.cutoff))]
        if issuer is not None:
            m = m[m["ticker"] == issuer]
        out = []
        for r in m.sort_values("available_at").itertuples(index=False):
            out.append(dict(event_id=r.event_id, issuer=r.ticker, release_date=r.release_date, S=r.S, N=r.N,
                            label_kind=LabelKind.REACTION_MOVE, move_abs=Decimal(repr(float(r.move_abs))),
                            available_at=_dt(r.available_at)))
        return out


def open_quote_source(cfg) -> LakeQuoteSource:
    return LakeQuoteSource(strict_degraded=bool(_cfg_get(cfg, "lake.strict_degraded", False)))


def open_bar_source(cfg) -> LakeBarSource:
    return LakeBarSource()


def open_asof_view(cfg, cutoff: datetime) -> LakeAsOfView:
    return LakeAsOfView(cutoff)
