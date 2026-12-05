"""A2 read API over the local Parquet lake (others import these from desk.lake).

definitions(ticker, day)                               -> DataFrame of definitions for that day
package_quote(ticker, call_id, put_id, frame_end_utc)  -> PackageQuote | None (plan 6.4 carry-forward)
leg_quote(ticker, instrument_id, frame_end_utc)        -> RawLegQuote (lake-internal, with reason code; the contracts
                                                          LegQuote comes from desk.lake.sources.LakeQuoteSource)
chain_at(ticker, frame_end_utc)                        -> DataFrame of standard contracts with admissible quotes
spot_at(ticker, ts_utc)                                -> SpotQuote | None (put-call parity, feed='parity_cbbo1m')
daily_close(ticker, date)                              -> Decimal | None (Yahoo split-adjusted close)
instrument_for_symbol(ticker, raw_symbol, day)         -> instrument_id valid on that day (ids are per-day)

Carry-forward rules (6.4), for boundary k and a leg's most recent record r with ts_recv(r) <= k:
 1. r and k in the same regular session (session_open < ts_recv <= session_close; the frame ending exactly at
    the open is pre-market)                                  else reason CF_CROSS_SESSION / NO_RECORD
 2. same definition interval: instrument_id must be defined on k's session day (ids are reassigned daily)
    and the definition received at or before k                else NO_DEFINITION
 3. r admissible: bid > 0, ask >= bid, bid_sz > 0, ask_sz > 0 (not crossed) else INADMISSIBLE_RECORD
    (or ZERO_BID_LEG when the bid side is empty -- undefined/zero price with size 0 -- and the ask is valid)
 4. no known gap in (ts_recv(r), k): registered gap windows    else CF_GAP
Only the most recent record is considered: an inadmissible last record is never replaced by an older one.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from functools import lru_cache
from pathlib import Path

import numpy as np
import pandas as pd

from desk.contracts.types import PackageQuote, SpotQuote

from .convert import partition_path
from .paths import DATA_ROOT

ET_TZ = "America/New_York"
# Registered provider gaps: list of (start_utc, end_utc). Databento marks 2025-10-22 degraded but our windows
# were complete (DATA.md) -> treated as a sensitivity flag, not a gap, unless strict_degraded=True.
KNOWN_GAPS: list[tuple[datetime, datetime]] = []
DEGRADED_DAYS: set[date] = {date(2025, 10, 22)}


def _utc(ts) -> pd.Timestamp:
    t = pd.Timestamp(ts)
    if t.tzinfo is None:
        raise ValueError("timestamps must be timezone-aware (UTC)")
    return t.tz_convert("UTC")


def session_day(ts) -> date:
    return _utc(ts).tz_convert(ET_TZ).date()


@lru_cache(maxsize=256)
def _defs(ticker: str, day: str) -> pd.DataFrame:
    p = partition_path("definition", ticker, day)
    if not p.exists():
        return pd.DataFrame()
    return pd.read_parquet(p)


@lru_cache(maxsize=64)
def _cbbo(ticker: str, day: str) -> pd.DataFrame:
    p = partition_path("cbbo-1m", ticker, day)
    if not p.exists():
        return pd.DataFrame()
    df = pd.read_parquet(p)
    return df.sort_values(["instrument_id", "ts_recv_ns"], kind="mergesort").reset_index(drop=True)


def partition_exists(ticker: str, day) -> bool:
    return partition_path("cbbo-1m", ticker, str(pd.Timestamp(day).date())).exists()


def definitions(ticker: str, day: date | str, as_of_utc=None) -> pd.DataFrame:
    """Latest definition per instrument_id for the session day; optionally only those received <= as_of_utc."""
    d = _defs(ticker, str(pd.Timestamp(day).date()))
    if d.empty:
        return d
    if as_of_utc is not None:
        d = d[d["ts_recv_ns"] <= _utc(as_of_utc).value]
    d = d.sort_values(["instrument_id", "ts_recv_ns"], kind="mergesort").drop_duplicates("instrument_id", keep="last")
    d = d[d["security_update_action"] != "D"]
    return d.reset_index(drop=True)


def instrument_for_symbol(ticker: str, raw_symbol: str, day) -> int | None:
    d = definitions(ticker, day)
    hit = d[d["raw_symbol"] == raw_symbol]
    return int(hit["instrument_id"].iloc[0]) if len(hit) == 1 else None


SPOT_FEED = "parity_cbbo1m"


@dataclass(frozen=True)
class RawLegQuote:
    """Lake-internal leg view with a reason code (the contracts LegQuote is built from it in sources.py)."""
    instrument_id: int
    frame_end: pd.Timestamp
    bid: Decimal | None
    ask: Decimal | None
    bid_sz: int | None
    ask_sz: int | None
    last_ts_recv: pd.Timestamp | None
    reason: str | None  # None when admissible

    @property
    def ok(self) -> bool:
        return self.reason is None


def _session_bounds(d: date) -> tuple[int, int] | None:
    from desk.providers.events.sessions import is_session, session_close, session_open

    if not is_session(d):
        return None
    return pd.Timestamp(session_open(d)).value, pd.Timestamp(session_close(d)).value


def _admissible(bid_n, ask_n, bsz, asz) -> bool:
    if bid_n is None or ask_n is None or pd.isna(bid_n) or pd.isna(ask_n):
        return False
    return bid_n > 0 and ask_n >= bid_n and bsz > 0 and asz > 0


def _gap_between(t_from_ns: int, t_to_ns: int, gaps, strict_degraded: bool) -> bool:
    for g0, g1 in gaps:
        a, b = _utc(g0).value, _utc(g1).value
        if a < t_to_ns and b > t_from_ns:
            return True
    if strict_degraded and session_day(pd.Timestamp(t_to_ns, tz="UTC")) in DEGRADED_DAYS and t_from_ns < t_to_ns:
        return True
    return False


def leg_quote(ticker: str, instrument_id: int, frame_end_utc, gaps=None, strict_degraded: bool = False,
              records: pd.DataFrame | None = None) -> RawLegQuote:
    k = _utc(frame_end_utc)
    kn = k.value
    day = session_day(k)
    none = dict(bid=None, ask=None, bid_sz=None, ask_sz=None, last_ts_recv=None)
    bounds = _session_bounds(day)
    if bounds is None or not (bounds[0] < kn <= bounds[1]):
        return RawLegQuote(instrument_id, k, reason="OUTSIDE_SESSION", **none)
    d = definitions(ticker, day, as_of_utc=k)
    if d.empty or instrument_id not in set(d["instrument_id"]):
        return RawLegQuote(instrument_id, k, reason="NO_DEFINITION", **none)
    q = records if records is not None else _cbbo(ticker, str(day))
    if q.empty:
        return RawLegQuote(instrument_id, k, reason="NO_QUOTE_DATA", **none)
    lo = q["instrument_id"].searchsorted(instrument_id, side="left")
    hi = q["instrument_id"].searchsorted(instrument_id, side="right")
    sub = q.iloc[lo:hi]
    sub = sub[sub["ts_recv_ns"] <= kn]
    if sub.empty:
        return RawLegQuote(instrument_id, k, reason="NO_RECORD", **none)
    r = sub.iloc[-1]
    rts = int(r["ts_recv_ns"])
    last = pd.Timestamp(rts, tz="UTC")
    vals = dict(bid=r["bid_px"], ask=r["ask_px"], bid_sz=int(r["bid_sz"]), ask_sz=int(r["ask_sz"]), last_ts_recv=last)
    if not (bounds[0] < rts <= bounds[1]):
        return RawLegQuote(instrument_id, k, reason="CF_CROSS_SESSION", **vals)
    if not _admissible(r["bid_px_nanos"], r["ask_px_nanos"], int(r["bid_sz"]), int(r["ask_sz"])):
        no_bid = (pd.isna(r["bid_px_nanos"]) or r["bid_px_nanos"] == 0) and int(r["bid_sz"]) == 0
        ask_ok = pd.notna(r["ask_px_nanos"]) and r["ask_px_nanos"] > 0 and int(r["ask_sz"]) > 0
        # ZERO_BID_LEG: no bid (undefined/zero price, zero size) with a valid ask -> no modeled buyer (7.2, Q34)
        return RawLegQuote(instrument_id, k, reason="ZERO_BID_LEG" if (no_bid and ask_ok) else "INADMISSIBLE_RECORD", **vals)
    if _gap_between(rts, kn, KNOWN_GAPS + list(gaps or []), strict_degraded):
        return RawLegQuote(instrument_id, k, reason="CF_GAP", **vals)
    return RawLegQuote(instrument_id, k, reason=None, **vals)


def _zero_bid(lq: RawLegQuote) -> RawLegQuote:
    return RawLegQuote(lq.instrument_id, lq.frame_end, Decimal(0), lq.ask, 0, lq.ask_sz, lq.last_ts_recv, None)


def package_quote(ticker: str, call_id: int, put_id: int, frame_end_utc, gaps=None,
                  strict_degraded: bool = False, allow_zero_bid: bool = False) -> PackageQuote | None:
    """Straddle package at boundary k, or None if either leg lacks an admissible carried-forward quote.

    allow_zero_bid=True (exit labels only, plan 7.2 LABEL_ZERO_LEG): a leg whose reason is ZERO_BID_LEG is
    taken at bid 0 / bid size 0 (so the package bid_size is 0); never use for entries.
    """
    c = leg_quote(ticker, int(call_id), frame_end_utc, gaps, strict_degraded)
    p = leg_quote(ticker, int(put_id), frame_end_utc, gaps, strict_degraded)
    if allow_zero_bid:
        c = _zero_bid(c) if c.reason == "ZERO_BID_LEG" else c
        p = _zero_bid(p) if p.reason == "ZERO_BID_LEG" else p
    if not (c.ok and p.ok):
        return None
    k = _utc(frame_end_utc)
    stale = min(c.last_ts_recv, p.last_ts_recv)
    return PackageQuote(frame_end=k.to_pydatetime(), bid=c.bid + p.bid, ask=c.ask + p.ask,
                        bid_size=min(c.bid_sz, p.bid_sz), ask_size=min(c.ask_sz, p.ask_sz),
                        time_since_last_record_s=int((k - stale).total_seconds()))


def package_quote_reason(ticker: str, call_id: int, put_id: int, frame_end_utc, **kw) -> tuple[PackageQuote | None, str | None]:
    """Like package_quote but also returns the first failing leg reason (e.g. 'C:NO_RECORD')."""
    c = leg_quote(ticker, int(call_id), frame_end_utc, **kw)
    p = leg_quote(ticker, int(put_id), frame_end_utc, **kw)
    if not c.ok:
        return None, f"C:{c.reason}"
    if not p.ok:
        return None, f"P:{p.reason}"
    return package_quote(ticker, call_id, put_id, frame_end_utc, **kw), None


def package_quote_reason_exit(ticker: str, call_id: int, put_id: int, frame_end_utc, **kw):
    """Exit-side variant: ZERO_BID_LEG legs are taken at bid 0 (returns (quote, 'LABEL_ZERO_LEG') then)."""
    c = leg_quote(ticker, int(call_id), frame_end_utc, **kw)
    p = leg_quote(ticker, int(put_id), frame_end_utc, **kw)
    for side, lq in (("C", c), ("P", p)):
        if not lq.ok and lq.reason != "ZERO_BID_LEG":
            return None, f"{side}:{lq.reason}"
    q = package_quote(ticker, call_id, put_id, frame_end_utc, allow_zero_bid=True, **kw)
    return q, ("LABEL_ZERO_LEG" if "ZERO_BID_LEG" in (c.reason, p.reason) else None)


def chain_at(ticker: str, frame_end_utc, standard_only: bool = True, gaps=None, strict_degraded: bool = False) -> pd.DataFrame:
    """All (standard, multiplier 100) contracts defined at k with an admissible carried-forward quote at k."""
    k = _utc(frame_end_utc)
    kn = k.value
    day = session_day(k)
    cols = ["instrument_id", "raw_symbol", "right", "strike", "expiration", "multiplier", "bid", "ask",
            "bid_sz", "ask_sz", "bid_nanos", "ask_nanos", "last_ts_recv", "time_since_last_record_s"]
    bounds = _session_bounds(day)
    if bounds is None or not (bounds[0] < kn <= bounds[1]):
        return pd.DataFrame(columns=cols)
    d = definitions(ticker, day, as_of_utc=k)
    q = _cbbo(ticker, str(day))
    if d.empty or q.empty:
        return pd.DataFrame(columns=cols)
    if standard_only:
        d = d[d["multiplier"] == 100]
    q = q[q["ts_recv_ns"] <= kn]
    last = q.groupby("instrument_id", sort=False).tail(1)
    last = last[(last["ts_recv_ns"] > bounds[0]) & (last["ts_recv_ns"] <= bounds[1])]
    adm = (last["bid_px_nanos"].fillna(0) > 0) & (last["ask_px_nanos"].fillna(-1) >= last["bid_px_nanos"].fillna(0)) \
        & (last["bid_sz"] > 0) & (last["ask_sz"] > 0)
    last = last[adm]
    all_gaps = KNOWN_GAPS + list(gaps or [])
    if all_gaps or strict_degraded:
        last = last[[not _gap_between(int(t), kn, all_gaps, strict_degraded) for t in last["ts_recv_ns"]]]
    m = d.merge(last, on="instrument_id", how="inner", suffixes=("", "_q"))
    out = pd.DataFrame({
        "instrument_id": m["instrument_id"].astype("int64"), "raw_symbol": m["raw_symbol"], "right": m["right"],
        "strike": m["strike"], "expiration": m["expiration"], "multiplier": m["multiplier"],
        "bid": m["bid_px"], "ask": m["ask_px"], "bid_sz": m["bid_sz"], "ask_sz": m["ask_sz"],
        "bid_nanos": m["bid_px_nanos"], "ask_nanos": m["ask_px_nanos"],
        "last_ts_recv": pd.to_datetime(m["ts_recv_ns_q"], unit="ns", utc=True),
        "time_since_last_record_s": ((kn - m["ts_recv_ns_q"]) // 10**9).astype("int64"),
    })
    return out.sort_values(["expiration", "strike", "right"]).reset_index(drop=True)


def parity_spot(chain: pd.DataFrame, day: date) -> tuple[Decimal, Decimal, Decimal, dict] | None:
    """Put-call parity spot from the ATM pair of the nearest expiry strictly after `day`.

    Approximation (documented): S ~= K + C - P, ignoring discounting (K(1-e^{-rT}), ~0.1% at 1 week) and dividends
    and early exercise. ATM strike = strike minimising |C_mid - P_mid| (ties -> lower strike).
    bid = K + C_bid - P_ask, ask = K + C_ask - P_bid, mid = K + C_mid - P_mid.
    """
    if chain.empty:
        return None
    ch = chain[chain["expiration"] > day]
    if ch.empty:
        return None
    for exp in sorted(ch["expiration"].unique()):
        e = ch[ch["expiration"] == exp]
        c = e[e["right"] == "C"].set_index("strike")
        p = e[e["right"] == "P"].set_index("strike")
        ks = sorted(set(c.index) & set(p.index))
        if not ks:
            continue
        best = None
        for kk in ks:
            cm = (c.at[kk, "bid"] + c.at[kk, "ask"]) / 2
            pm = (p.at[kk, "bid"] + p.at[kk, "ask"]) / 2
            diff = abs(cm - pm)
            if best is None or diff < best[0]:
                best = (diff, kk, cm, pm)
        _, kk, cm, pm = best
        bid = kk + c.at[kk, "bid"] - p.at[kk, "ask"]
        ask = kk + c.at[kk, "ask"] - p.at[kk, "bid"]
        mid = kk + cm - pm
        info = dict(expiration=exp, strike=kk, call_id=int(c.at[kk, "instrument_id"]), put_id=int(p.at[kk, "instrument_id"]))
        return bid, ask, mid, info
    return None


def spot_at(ticker: str, ts_utc, with_info: bool = False):
    """SpotQuote at ts from put-call parity on cbbo-1m (no stock quotes available: no Alpaca key).

    Uses the chain carried forward to the last minute boundary <= ts. Returns None (NO_SPOT) if no ATM pair.
    """
    t = _utc(ts_utc)
    k = t.floor("min")
    ch = chain_at(ticker, k)
    res = parity_spot(ch, session_day(k))
    if res is None:
        return (None, None) if with_info else None
    bid, ask, mid, info = res
    sq = SpotQuote(issuer=ticker, ts=k.to_pydatetime(), bid=bid, ask=ask, mid=mid, feed=SPOT_FEED)
    return (sq, info) if with_info else sq


@lru_cache(maxsize=1)
def _daily() -> pd.DataFrame:
    frames = []
    for f in ("yahoo/daily_prices.csv", "yahoo/daily_prices_extra.csv"):
        p = DATA_ROOT / f
        if p.exists():
            frames.append(pd.read_csv(p, usecols=["date", "ticker", "Close", "Stock Splits", "Dividends"]))
    df = pd.concat(frames, ignore_index=True).dropna(subset=["Close"])
    df["date"] = pd.to_datetime(df["date"]).dt.date
    return df.drop_duplicates(["ticker", "date"]).set_index(["ticker", "date"]).sort_index()


def daily_close(ticker: str, d, adjusted: bool = True) -> Decimal | None:
    """Yahoo daily close as Decimal, or None if absent.

    adjusted=True (default): split-adjusted to today's share basis (Yahoo `Close`; not dividend-adjusted) --
    use for move ratios. adjusted=False: as-traded price = adjusted close x product of split ratios recorded
    after d (e.g. WMT 3:1 on 2024-02-26) -- use for comparisons with option strikes.
    """
    d = pd.Timestamp(d).date()
    try:
        v = _daily().at[(ticker, d), "Close"]
    except KeyError:
        return None
    if not adjusted:
        bars = _daily().loc[ticker]
        splits = bars[(bars.index > d) & (bars["Stock Splits"].fillna(0) > 0)]["Stock Splits"]
        for ratio in splits:
            v = v * float(ratio)
    # Yahoo stores float32-derived values; quantize to 1e-6 (representation only, no imputation)
    return Decimal(repr(float(v))).quantize(Decimal("0.000001"))


def daily_bars(ticker: str) -> pd.DataFrame:
    try:
        return _daily().loc[ticker].reset_index()
    except KeyError:
        return pd.DataFrame(columns=["date", "Close", "Stock Splits", "Dividends"])
