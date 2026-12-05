"""PROVISIONAL copy of the section 5.2 contracts so Workstream A can start before A0 lands.

A0 (Workstream B) owns this package. When A0's version is merged, it replaces this file; Workstream A
code must import only the names below and must not redefine them elsewhere.
"""
from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal
from typing import Iterable, Literal, Protocol, Sequence

PolicyId = Literal["RUNUP", "THROUGH"]
Arm = Literal["CASH", "ALWAYS_BUY", "PRICE_ONLY", "CHALLENGER", "RESEARCH"]
TimingClass = Literal["CONFIRMED", "INFERRED", "UNCONFIRMED"]
ReleaseClass = Literal["AMC", "BMO", "INTRADAY", "OFF_SESSION"]


@dataclass(frozen=True)
class Leg:
    raw_symbol: str            # OCC symbol exactly as provided, padding spaces kept
    instrument_id: int         # provider id; valid only inside its definition interval
    right: Literal["C", "P"]
    strike: Decimal
    expiration: date
    multiplier: int            # must equal 100 after deliverable verification


@dataclass(frozen=True)
class PackageQuote:
    frame_end: datetime        # interval end (provider ts_recv), UTC
    bid: Decimal               # sum of leg bids, USD per share
    ask: Decimal               # sum of leg asks, USD per share
    bid_size: int              # min of leg bid sizes, contracts
    ask_size: int              # min of leg ask sizes, contracts
    time_since_last_record_s: int  # since the staler leg's last observed record; not quote age


@dataclass(frozen=True)
class SpotQuote:
    ts: datetime
    bid: Decimal
    ask: Decimal
    mid: Decimal
    source: str                # e.g. "alpaca_sip", "parity_cbbo1m", "yahoo_close"


@dataclass(frozen=True)
class DecisionSnapshot:
    snapshot_id: str
    run_id: str
    mode: str
    event_id: str
    policy: PolicyId
    t0: datetime
    legs: tuple[Leg, Leg]
    spot_mid: Decimal
    a0: Decimal
    b0: Decimal
    p0: Decimal
    im0: Decimal
    hist_move: Decimal | None
    ratio: Decimal | None
    timing_class: Literal["CONFIRMED", "INFERRED"]
    research_status: str
    evidence_ids: tuple[str, ...]
    forecasts: dict
    model_ids: dict


@dataclass(frozen=True)
class TradeIntent:
    intent_id: str
    account_id: str
    snapshot_id: str
    side: Literal["BUY", "SELL"]
    quantity: int
    limit: Decimal
    expires_at: datetime
    expires_at_note: str = field(default="")


@dataclass(frozen=True)
class Forecast:
    value: Decimal             # exit-bid forecast V, USD per share
    model_id: str


@dataclass(frozen=True)
class Unsupported:
    reason: str                # e.g. UNSUPPORTED, NO_FEATURE_SUPPORT, INSUFFICIENT_SUPPORT


class AsOfView(Protocol):
    cutoff: datetime
    def documents(self, issuer: str, kinds: Sequence[str]) -> list: ...
    def spot(self, issuer: str) -> SpotQuote: ...
    def chain(self, issuer: str) -> list: ...
    def resolved_events(self, issuer: str | None) -> list: ...


class PriceModel(Protocol):
    model_id: str
    def predict(self, snapshot: DecisionSnapshot) -> Forecast | Unsupported: ...


class Governor(Protocol):
    def authorize(self, intent: TradeIntent, account: "object") -> "object": ...


class ReplayBroker(Protocol):
    def submit(self, auth: "object") -> Iterable["object"]: ...


class Journal(Protocol):
    def append(self, event: "object") -> "object": ...
    def fold(self, account_id: str) -> "object": ...
