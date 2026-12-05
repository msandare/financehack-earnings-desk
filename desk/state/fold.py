"""Pure, deterministic fold of journal events into an AccountState (section 10.5, A7).

Exit cost-basis allocation (per position): allocated = basis_remaining * qk // q_remaining, and all of the
remaining basis when qk == q_remaining. realized_pnl = net exit proceeds - allocated basis.
"""
from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal

from desk.contracts.enums import JournalKind
from desk.contracts.types import AccountState, JournalEvent, Position


def allocate_basis(basis_remaining: int, q_remaining: int, qk: int) -> int:
    """Cost basis (cents) allocated to qk packages sold out of q_remaining open packages."""
    if qk <= 0 or q_remaining <= 0:
        return 0
    if qk >= q_remaining:
        return basis_remaining
    return basis_remaining * qk // q_remaining


@dataclass
class _Pos:
    position_key: str
    issuer: str | None = None
    quantity_open: int = 0
    quantity_reserved_for_exit: int = 0
    cost_basis_cents: int = 0
    entry_price: Decimal | None = None
    mark_bid: Decimal | None = None
    mark_at: datetime | None = None
    realized_cents: int = 0
    entry_cost_cents: int = 0
    exit_proceeds_cents: int = 0
    exit_quantity: int = 0

    def freeze(self) -> Position:
        return Position(position_key=self.position_key, issuer=self.issuer, quantity_open=self.quantity_open,
                        quantity_reserved_for_exit=self.quantity_reserved_for_exit,
                        cost_basis_cents=self.cost_basis_cents, entry_price=self.entry_price,
                        mark_bid=self.mark_bid, mark_at=self.mark_at)


class Folder:
    """Incremental fold. fold_events() uses it; the replay engine keeps one per account as its live state."""

    def __init__(self, account_id: str):
        self.account_id = account_id
        self.starting_cents = 0
        self.cash_cents = 0
        self.reserved_cents = 0
        self.realized_pnl_cents = 0
        self.last_seq = 0
        self.positions: dict[str, _Pos] = {}

    def _pos(self, key: str | None, issuer: str | None) -> _Pos:
        k = key or ""
        p = self.positions.get(k)
        if p is None:
            p = self.positions[k] = _Pos(position_key=k, issuer=issuer)
        if issuer and not p.issuer:
            p.issuer = issuer
        return p

    def apply(self, ev: JournalEvent) -> None:
        self.last_seq += 1
        self.cash_cents += ev.cash_delta_cents
        self.reserved_cents += ev.reserved_delta_cents
        kind = JournalKind(ev.kind)
        if kind is JournalKind.OPEN_ACCOUNT:
            self.starting_cents += ev.cash_delta_cents
        elif kind is JournalKind.ENTRY_FILL:
            p = self._pos(ev.position_key, ev.issuer)
            p.quantity_open += ev.quantity
            p.cost_basis_cents += -ev.cash_delta_cents
            p.entry_cost_cents += -ev.cash_delta_cents
            p.entry_price = ev.price
        elif kind is JournalKind.EXIT_RESERVE:
            p = self._pos(ev.position_key, ev.issuer)
            p.quantity_reserved_for_exit += ev.quantity
        elif kind is JournalKind.EXIT_RELEASE:
            p = self._pos(ev.position_key, ev.issuer)
            p.quantity_reserved_for_exit = max(0, p.quantity_reserved_for_exit - ev.quantity)
        elif kind is JournalKind.EXIT_FILL:
            p = self._pos(ev.position_key, ev.issuer)
            alloc = allocate_basis(p.cost_basis_cents, p.quantity_open, ev.quantity)
            p.cost_basis_cents -= alloc
            p.quantity_open -= ev.quantity
            p.quantity_reserved_for_exit = max(0, p.quantity_reserved_for_exit - ev.quantity)
            pnl = ev.cash_delta_cents - alloc
            p.realized_cents += pnl
            p.exit_proceeds_cents += ev.cash_delta_cents
            p.exit_quantity += ev.quantity
            self.realized_pnl_cents += pnl
            if ev.price is not None:
                p.mark_bid, p.mark_at = ev.price, ev.ts
        elif kind is JournalKind.MARK:
            p = self._pos(ev.position_key, ev.issuer)
            p.mark_bid, p.mark_at = ev.price, ev.ts
        # RESERVE / RELEASE only move reserved cash (already applied above)

    def state(self, halted: bool = False) -> AccountState:
        positions = tuple(p.freeze() for _, p in sorted(self.positions.items()))
        return AccountState(account_id=self.account_id, starting_cents=self.starting_cents,
                            cash_cents=self.cash_cents, reserved_cents=self.reserved_cents,
                            realized_pnl_cents=self.realized_pnl_cents, positions=positions,
                            last_seq=self.last_seq, halted=halted)


def fold_events(account_id: str, events: Iterable[JournalEvent]) -> AccountState:
    """Fold events (in journal seq order) from empty into the account state."""
    f = Folder(account_id)
    for ev in events:
        f.apply(ev)
    return f.state()
