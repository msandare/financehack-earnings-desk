"""Ports between tickets (section 5.2 + the extra seams the replay needs). A0 owns."""
from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal
from typing import Iterable, Protocol, Sequence

from desk.contracts.types import (
    AccountState, AppendResult, Authorization, BrokerEvent, DecisionSnapshot, Deny, Forecast, JournalEvent, Leg,
    LegQuote, OpportunityPlan, PlannedEvent, SpotQuote, TradeIntent, Unsupported,
)


class AsOfView(Protocol):
    cutoff: datetime
    def documents(self, issuer: str, kinds: Sequence[str]) -> list: ...
    def spot(self, issuer: str) -> SpotQuote: ...
    def chain(self, issuer: str) -> list: ...
    def resolved_events(self, issuer: str | None, label_kind: str | None = None) -> list: ...  # available_at <= cutoff


class PriceModel(Protocol):
    model_id: str
    def predict(self, snapshot: DecisionSnapshot) -> Forecast | Unsupported: ...


class Governor(Protocol):
    def authorize(self, intent: TradeIntent, account: AccountState) -> Authorization | Deny: ...


class ReplayBroker(Protocol):
    def submit(self, auth: Authorization) -> Iterable[BrokerEvent]: ...


class Journal(Protocol):
    def append(self, event: JournalEvent) -> AppendResult: ...  # idempotent on event_id
    def events(self, account_id: str) -> list[JournalEvent]: ...
    def accounts(self) -> list[str]: ...
    def fold(self, account_id: str) -> AccountState: ...


class Repository(Protocol):
    """Document store used for every non-journal table (SQLite in P0, MongoDB behind a flag).

    put() is idempotent: same key + same content hash -> no-op; same key + different hash on an
    immutable collection -> raises ConflictError.
    """
    def put(self, collection: str, key: str, doc: dict, *, immutable: bool = True) -> bool: ...
    def get(self, collection: str, key: str) -> dict | None: ...
    def find(self, collection: str, **equals: object) -> list[dict]: ...
    def all(self, collection: str) -> list[dict]: ...


class QuoteFrameSource(Protocol):
    """Execution/evaluator-side quote access (A2 implements from the lake; fixtures implement from JSON).

    leg_quote returns the leg's quote at minute boundary `frame_end` after the section 6.4 carry-forward
    rules, or None when the leg has no admissible quote at that boundary. Decision code never gets this.
    """
    def leg_quote(self, leg: Leg, frame_end: datetime) -> LegQuote | None: ...


class DailyBarSource(Protocol):
    """Split-adjusted SIP daily closes for reaction moves (A2)."""
    def close(self, issuer: str, session: date) -> Decimal | None: ...


class DecisionProvider(Protocol):
    """A5 (Workstream A) builds OpportunityPlans; fixtures provide them from JSON."""
    def plans(self, events: Sequence[PlannedEvent]) -> list[OpportunityPlan]: ...


class EventCalendar(Protocol):
    """A1: planned events for a partition."""
    def events(self, partitions: Sequence[str]) -> list[PlannedEvent]: ...
