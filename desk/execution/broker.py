"""Replay broker (A8, sections 10.1, 10.4): deterministic next-frame fills against a QuoteFrameSource.

Entry: frames ending in (t0, min(t0 + order_validity_s, last_entry ET on t0's session)], deadline inclusive.
The first frame where both legs are OK, package ask A <= L and both ask sizes >= q fills all-or-none at A;
otherwise the order expires at the deadline. No midpoint fills, no price improvement, no partial entries.

Exit: frames strictly after u for exit_retry_minutes minutes. Each frame sells min(q_remaining, min leg bid
sizes) at B = sum of leg bids when both legs are OK with bid > 0. A ZERO_BID leg sells nothing and flags
ZERO_BID_LEG; a leg with no quote sells nothing. A remainder after the window is EXIT_UNRESOLVED.

Stress (18.9): fill_delay_frames shifts both windows later by whole frames; half_spread_widen widens each leg's
half-spread around its mid (bid floored at 0 and rounded down to the cent, ask rounded up, never crossed).
"""
from __future__ import annotations

from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta
from decimal import ROUND_CEILING, ROUND_FLOOR, Decimal

from desk.contracts import money
from desk.contracts.canonical import broker_event_id
from desk.contracts.clock import et, minute_boundaries, to_et
from desk.contracts.config import Config
from desk.contracts.enums import BrokerEventKind, Flag, LegQuoteStatus, Side
from desk.contracts.protocols import QuoteFrameSource
from desk.contracts.types import Authorization, BrokerEvent, Leg, LegQuote


class StressedQuoteSource:
    """Widens each leg's half-spread by `widen` (0.25 = +25%) around its mid."""

    def __init__(self, base: QuoteFrameSource, widen: Decimal):
        self.base = base
        self.widen = Decimal(widen)

    def leg_quote(self, leg: Leg, frame_end: datetime) -> LegQuote | None:
        q = self.base.leg_quote(leg, frame_end)
        if q is None or self.widen == 0 or q.bid is None or q.ask is None:
            return q
        mid = (q.bid + q.ask) / 2
        half = (q.ask - q.bid) / 2 * (1 + self.widen)
        bid = max(Decimal(0), (mid - half).quantize(money.CENT, rounding=ROUND_FLOOR))
        ask = (mid + half).quantize(money.CENT, rounding=ROUND_CEILING)
        ask = max(ask, bid)
        status = q.status
        if status is LegQuoteStatus.OK and bid <= 0:
            status = LegQuoteStatus.ZERO_BID if q.bid_size == 0 else LegQuoteStatus.INADMISSIBLE
        return replace(q, bid=bid, ask=ask, status=status)


class AdmissibleQuoteSource:
    """Defense in depth over any QuoteFrameSource: re-applies the section 6.4 record rule 3 to quotes marked OK.

    A quote marked OK by the source but with a missing side, ask < bid (crossed), non-positive sizes, or bid <= 0
    is downgraded: bid 0 with bid size 0 -> ZERO_BID (no modeled buyer, 10.4); anything else -> INADMISSIBLE.
    """

    def __init__(self, base: QuoteFrameSource):
        self.base = base

    def leg_quote(self, leg: Leg, frame_end: datetime) -> LegQuote | None:
        q = self.base.leg_quote(leg, frame_end)
        if q is None or q.status is not LegQuoteStatus.OK:
            return q
        if q.bid is not None and q.bid == 0 and q.bid_size == 0:
            return replace(q, status=LegQuoteStatus.ZERO_BID)
        if (q.bid is None or q.ask is None or q.bid <= 0 or q.ask < q.bid or q.bid_size <= 0
                or q.ask_size <= 0):
            return replace(q, status=LegQuoteStatus.INADMISSIBLE)
        return q


def _sellable(x: LegQuote | None) -> bool:
    """Exit admissibility of one leg: status OK with bid > 0 (ZERO_BID, missing or invalid -> no modeled buyer)."""
    return x is not None and x.status == LegQuoteStatus.OK and x.bid is not None and x.bid > 0


@dataclass(frozen=True)
class EntryOutcome:
    filled: bool
    frame_end: datetime          # fill frame, or the deadline on expiry
    price: Decimal | None        # package ask A
    quantity: int
    event: BrokerEvent
    deadline: datetime


@dataclass(frozen=True)
class ExitFill:
    frame_end: datetime
    quantity: int
    price: Decimal               # package bid B
    event: BrokerEvent


@dataclass(frozen=True)
class ExitOutcome:
    fills: tuple[ExitFill, ...]
    remaining: int
    flags: tuple[Flag, ...]
    window_end: datetime
    last_valid_bid: Decimal | None
    last_valid_at: datetime | None
    unresolved_event: BrokerEvent | None = None
    first_valid_bid: Decimal | None = None   # one-package reference bid of the first eligible frame


@dataclass
class ReplayBroker:
    quotes: QuoteFrameSource
    cfg: Config
    run_id: str
    fill_delay_frames: int = 0
    half_spread_widen: Decimal = Decimal(0)
    _src: QuoteFrameSource = field(init=False)

    def __post_init__(self) -> None:
        guarded = AdmissibleQuoteSource(self.quotes)
        self._src = (AdmissibleQuoteSource(StressedQuoteSource(guarded, self.half_spread_widen))
                     if self.half_spread_widen else guarded)

    @property
    def source(self) -> QuoteFrameSource:
        return self._src

    # ------------------------------------------------------------------ windows
    def entry_deadline(self, t0: datetime) -> datetime:
        last = et(to_et(t0).date(), self.cfg.timing.last_entry)
        return min(t0 + timedelta(seconds=self.cfg.timing.order_validity_s), last)

    def entry_frames(self, t0: datetime) -> tuple[list[datetime], datetime]:
        d = timedelta(minutes=self.fill_delay_frames)
        last = et(to_et(t0).date(), self.cfg.timing.last_entry)
        end = max(t0, min(self.entry_deadline(t0) + d, last))
        return minute_boundaries(t0 + d, end), end

    def exit_frames(self, u: datetime) -> tuple[list[datetime], datetime]:
        start = u + timedelta(minutes=self.fill_delay_frames)
        end = start + timedelta(minutes=self.cfg.timing.exit_retry_minutes)
        return minute_boundaries(start, end), end

    # ------------------------------------------------------------------ quotes
    def package_bid(self, legs: tuple[Leg, Leg], frame_end: datetime) -> Decimal | None:
        """Valid package bid at frame_end (both legs OK with bid > 0), else None."""
        qs = [self._src.leg_quote(leg, frame_end) for leg in legs]
        if any(q is None or q.status != LegQuoteStatus.OK or q.bid is None or q.bid <= 0 for q in qs):
            return None
        return sum((q.bid for q in qs), Decimal(0))  # type: ignore[union-attr]

    # ------------------------------------------------------------------ entry
    def simulate_entry(self, auth: Authorization, legs: tuple[Leg, Leg], t0: datetime) -> EntryOutcome:
        intent = auth.intent
        q = auth.quantity
        frames, end = self.entry_frames(t0)
        for k in frames:
            qs = [self._src.leg_quote(leg, k) for leg in legs]
            if any(x is None or x.status != LegQuoteStatus.OK or x.ask is None for x in qs):
                continue
            a = sum((x.ask for x in qs), Decimal(0))  # type: ignore[union-attr]
            if a <= intent.limit and all(x.ask_size >= q for x in qs):  # type: ignore[union-attr]
                ev = BrokerEvent(broker_event_id=broker_event_id(self.run_id, intent.intent_id, k, 0),
                                 intent_id=intent.intent_id, account_id=intent.account_id,
                                 kind=BrokerEventKind.FILL, side=Side.BUY, frame_end=k, quantity=q, price=a,
                                 sequence=0)
                return EntryOutcome(True, k, a, q, ev, end)
        ev = BrokerEvent(broker_event_id=broker_event_id(self.run_id, intent.intent_id, end, 0),
                         intent_id=intent.intent_id, account_id=intent.account_id, kind=BrokerEventKind.EXPIRE,
                         side=Side.BUY, frame_end=end, quantity=q, price=None, sequence=0)
        return EntryOutcome(False, end, None, q, ev, end)

    # ------------------------------------------------------------------ exit
    def simulate_exit(self, auth: Authorization, legs: tuple[Leg, Leg], u: datetime) -> ExitOutcome:
        intent = auth.intent
        remaining = auth.quantity
        frames, end = self.exit_frames(u)
        fills: list[ExitFill] = []
        flags: list[Flag] = []
        last_bid: Decimal | None = None
        last_at: datetime | None = None
        first_bid: Decimal | None = None
        for k in frames:
            if remaining <= 0:
                break
            qs = [self._src.leg_quote(leg, k) for leg in legs]
            if any(x is not None and x.status == LegQuoteStatus.ZERO_BID for x in qs) and Flag.ZERO_BID_LEG not in flags:
                flags.append(Flag.ZERO_BID_LEG)
            if not all(_sellable(x) for x in qs):
                continue
            size = min(x.bid_size for x in qs)  # type: ignore[union-attr]
            b = sum((x.bid for x in qs), Decimal(0))  # type: ignore[union-attr]
            last_bid, last_at = b, k
            if first_bid is None:
                first_bid = b
            qk = min(remaining, size)
            if qk <= 0:
                continue
            seq = len(fills)
            ev = BrokerEvent(broker_event_id=broker_event_id(self.run_id, intent.intent_id, k, seq),
                             intent_id=intent.intent_id, account_id=intent.account_id, kind=BrokerEventKind.FILL,
                             side=Side.SELL, frame_end=k, quantity=qk, price=b, sequence=seq)
            fills.append(ExitFill(k, qk, b, ev))
            remaining -= qk
        unresolved = None
        if remaining > 0:
            flags = [Flag.EXIT_UNRESOLVED, *flags]
            seq = len(fills)
            unresolved = BrokerEvent(broker_event_id=broker_event_id(self.run_id, intent.intent_id, end, seq),
                                     intent_id=intent.intent_id, account_id=intent.account_id,
                                     kind=BrokerEventKind.EXPIRE, side=Side.SELL, frame_end=end,
                                     quantity=remaining, price=None, sequence=seq, flags=tuple(flags))
        return ExitOutcome(tuple(fills), remaining, tuple(flags), end, last_bid, last_at, unresolved, first_bid)

    def submit(self, auth: Authorization, *, legs: tuple[Leg, Leg], t0: datetime | None = None,
               u: datetime | None = None) -> list[BrokerEvent]:
        """contracts.protocols.ReplayBroker: BUY needs t0, SELL needs u."""
        if Side(auth.intent.side) is Side.BUY:
            assert t0 is not None
            return [self.simulate_entry(auth, legs, t0).event]
        assert u is not None
        out = self.simulate_exit(auth, legs, u)
        evs = [f.event for f in out.fills]
        if out.unresolved_event is not None:
            evs.append(out.unresolved_event)
        return evs
