"""In-memory LakePort fake for A4/A5 tests (FIXTURE mode; invented quotes)."""
from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from decimal import Decimal

import pandas as pd

from desk.contracts.types import PackageQuote, SpotQuote


def leg_row(iid, right, strike, exp, bid, ask, bsz=10, asz=10, mult=100, sym=None):
    return dict(instrument_id=iid, raw_symbol=sym or f"X     {exp:%y%m%d}{right}{int(float(strike) * 1000):08d}",
                right=right, strike=float(strike), expiration=exp, multiplier=mult,
                bid=bid, ask=ask, bid_sz=bsz, ask_sz=asz)


class FakeLake:
    def __init__(self, chains: dict | None = None, spots: dict | None = None):
        # chains: (ticker, frame_end) -> DataFrame ; or ticker -> DataFrame for any frame
        self.chains = chains or {}
        self.spots = spots or {}
        self.calls = []

    def _chain(self, ticker, ts):
        self.calls.append(("chain", ticker, ts))
        if (ticker, ts) in self.chains:
            return self.chains[(ticker, ts)]
        return self.chains.get(ticker, pd.DataFrame())

    def definitions(self, ticker, day):
        return self._chain(ticker, None)

    def chain_at(self, ticker, frame_end_utc):
        return self._chain(ticker, frame_end_utc)

    def package_quote(self, ticker, call_id, put_id, frame_end_utc):
        ch = self._chain(ticker, frame_end_utc)
        if len(ch) == 0:
            return None
        c = ch[ch.instrument_id == call_id]
        p = ch[ch.instrument_id == put_id]
        if len(c) != 1 or len(p) != 1:
            return None
        c, p = c.iloc[0], p.iloc[0]
        if pd.isna(c.bid) or pd.isna(p.bid):
            return None
        d = lambda x: Decimal(repr(float(x)))
        return PackageQuote(frame_end=frame_end_utc, bid=d(c.bid) + d(p.bid), ask=d(c.ask) + d(p.ask),
                            bid_size=int(min(c.bid_sz, p.bid_sz)), ask_size=int(min(c.ask_sz, p.ask_sz)),
                            time_since_last_record_s=0)

    def spot_at(self, ticker, ts_utc):
        v = self.spots.get(ticker)
        if v is None:
            return None
        if isinstance(v, SpotQuote):
            return v
        m = Decimal(str(v))
        return SpotQuote(issuer="NXPI", ts=ts_utc - timedelta(seconds=5), bid=m - Decimal("0.01"), ask=m + Decimal("0.01"),
                         mid=m, feed="fixture")
