"""Decision-side port onto the A2 lake (desk.lake). desk/policy codes against this Protocol only.

If desk.lake is importable, `get_lake()` adapts it (module-level functions or a `Lake` class); otherwise the
caller must pass a fake (tests do). Nothing here can read post-t0 data unless the lake returns it; selection
and snapshot code only ever call these methods with frame_end/ts <= t0.
"""
from __future__ import annotations

from datetime import date, datetime
from typing import Protocol, runtime_checkable

import pandas as pd

from desk.contracts import PackageQuote, SpotQuote

CHAIN_COLUMNS = ["instrument_id", "raw_symbol", "right", "strike", "expiration", "multiplier",
                 "bid", "ask", "bid_sz", "ask_sz"]


@runtime_checkable
class LakePort(Protocol):
    def definitions(self, ticker: str, day: date) -> pd.DataFrame: ...
    def package_quote(self, ticker: str, call_id: int, put_id: int, frame_end_utc: datetime) -> PackageQuote | None: ...
    def chain_at(self, ticker: str, frame_end_utc: datetime) -> pd.DataFrame: ...
    def spot_at(self, ticker: str, ts_utc: datetime) -> SpotQuote | None: ...


class _ModuleAdapter:
    def __init__(self, mod):
        self._m = mod

    def definitions(self, ticker, day):
        return self._m.definitions(ticker, day)

    def package_quote(self, ticker, call_id, put_id, frame_end_utc):
        return self._m.package_quote(ticker, call_id, put_id, frame_end_utc)

    def chain_at(self, ticker, frame_end_utc):
        return self._m.chain_at(ticker, frame_end_utc)

    def spot_at(self, ticker, ts_utc):
        return self._m.spot_at(ticker, ts_utc)


def get_lake():
    try:
        import desk.lake as lk  # A2
    except ImportError as e:
        raise RuntimeError("desk.lake is not importable yet (A2); pass a LakePort implementation") from e
    if hasattr(lk, "chain_at"):
        return _ModuleAdapter(lk)
    for name in ("Lake", "LocalLake", "DeskLake"):
        if hasattr(lk, name):
            return getattr(lk, name)()
    if hasattr(lk, "get_lake"):
        return lk.get_lake()
    raise RuntimeError("desk.lake has no chain_at / Lake class")
