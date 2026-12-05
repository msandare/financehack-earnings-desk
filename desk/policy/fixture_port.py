"""LakePort backed by an A0 fixture (WF-0 / GF-*): definitions from fixture legs, quotes from
FixtureQuoteSource (A0 carry-forward), spot from the fixture's spot rows. FIXTURE mode only.
"""
from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal

import pandas as pd

from desk.contracts.fixture import Fixture
from desk.contracts.types import Leg, PackageQuote, SpotQuote
from desk.contracts.canonical import parse_dt
from desk.contracts.codec import from_dict


class FixtureLake:
    def __init__(self, fx: Fixture):
        self.fx = fx
        legs = fx.raw.get("legs") or {}
        rows = []
        for group in legs.values():
            for d in group:
                rows.append(from_dict(Leg, d))
        for plan in fx.plans:
            for lg in plan.legs or ():
                rows.append(lg)
        uniq = {lg.instrument_id: lg for lg in rows}
        self.legs = list(uniq.values())
        self.issuer_of = {}
        for e in fx.events:
            self.issuer_of.setdefault(e.issuer, e.issuer)
        self.spots = sorted(((r["issuer"], parse_dt(r["ts"]), Decimal(r["mid"])) for r in fx.raw.get("spot", [])),
                            key=lambda x: x[1])

    def _ticker_legs(self, ticker):
        return [lg for lg in self.legs if lg.raw_symbol.split(" ")[0] == ticker]

    def definitions(self, ticker: str, day: date) -> pd.DataFrame:
        return pd.DataFrame([dict(instrument_id=lg.instrument_id, raw_symbol=lg.raw_symbol, right=lg.right,
                                  strike=lg.strike, expiration=lg.expiration, multiplier=lg.multiplier)
                             for lg in self._ticker_legs(ticker)])

    def chain_at(self, ticker: str, frame_end_utc: datetime) -> pd.DataFrame:
        rows = []
        for lg in self._ticker_legs(ticker):
            q = self.fx.quotes.leg_quote(lg, frame_end_utc)
            if q is None or q.status != "OK":
                continue
            rows.append(dict(instrument_id=lg.instrument_id, raw_symbol=lg.raw_symbol, right=lg.right,
                             strike=lg.strike, expiration=lg.expiration, multiplier=lg.multiplier,
                             bid=q.bid, ask=q.ask, bid_sz=q.bid_size, ask_sz=q.ask_size))
        return pd.DataFrame(rows)

    def package_quote(self, ticker, call_id, put_id, frame_end_utc) -> PackageQuote | None:
        by_id = {lg.instrument_id: lg for lg in self._ticker_legs(ticker)}
        if call_id not in by_id or put_id not in by_id:
            return None
        c = self.fx.quotes.leg_quote(by_id[call_id], frame_end_utc)
        p = self.fx.quotes.leg_quote(by_id[put_id], frame_end_utc)
        if c is None or p is None or c.status != "OK" or p.status != "OK":
            return None
        stale = min(c.record_ts, p.record_ts)
        return PackageQuote(frame_end=frame_end_utc, bid=c.bid + p.bid, ask=c.ask + p.ask,
                            bid_size=min(c.bid_size, p.bid_size), ask_size=min(c.ask_size, p.ask_size),
                            time_since_last_record_s=int((frame_end_utc - stale).total_seconds()))

    def spot_at(self, ticker: str, ts_utc: datetime) -> SpotQuote | None:
        best = None
        for iss, ts, mid in self.spots:
            if iss == ticker and ts <= ts_utc:
                best = (ts, mid)
        if best is None:
            return None
        return SpotQuote(issuer=ticker, ts=best[0], bid=best[1], ask=best[1], mid=best[1], feed="fixture")

    def instrument_for_symbol(self, ticker, raw_symbol, day):
        hit = [lg.instrument_id for lg in self._ticker_legs(ticker) if lg.raw_symbol == raw_symbol]
        return hit[0] if len(hit) == 1 else None
