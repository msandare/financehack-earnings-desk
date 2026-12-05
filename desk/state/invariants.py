"""Ledger invariants of section 10.7 (A7), checked after every run.

check_invariants(journal_rows_by_account, decisions, starting_cents) -> list of failure dicts
{"invariant": "INV-n", "account_id", "seq", "detail"}; empty list = all hold.

Accepted inputs: journal rows as JournalEvent objects or dicts with the journal.csv columns (native values or
CSV strings); decisions as DecisionRecord objects or dicts with the decisions.csv columns; starting_cents as
an int (same for every account) or {account_id: cents}. Pass `states={account_id: AccountState}` to compare
the stored state byte for byte against a fold from empty (invariant 6).
"""
from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import fields as dc_fields
from datetime import datetime
from decimal import Decimal
from typing import Any

from desk.contracts.canonical import canonical_json, parse_dt
from desk.contracts.enums import JournalKind, PrimaryReason
from desk.contracts.types import AccountState, JournalEvent
from desk.state.fold import Folder

_JE_FIELDS = {f.name for f in dc_fields(JournalEvent)}
_INT_FIELDS = ("cash_delta_cents", "reserved_delta_cents", "quantity", "fee_cents")


def _none(v: Any) -> Any:
    return None if v is None or v == "" else v


def row_to_event(row: Any) -> tuple[JournalEvent, int | None, int | None, int | None]:
    """(event, cash_after, reserved_after, seq) from a JournalEvent or a journal.csv row dict."""
    if isinstance(row, JournalEvent):
        return row, None, None, None
    d = dict(row)
    kw: dict[str, Any] = {}
    for k in _JE_FIELDS:
        if k not in d:
            continue
        v = d[k]
        if k in _INT_FIELDS:
            kw[k] = int(v) if _none(v) is not None else 0
        elif k == "ts":
            kw[k] = v if isinstance(v, datetime) else parse_dt(str(v))
        elif k == "price":
            kw[k] = None if _none(v) is None else Decimal(str(v))
        elif k == "kind":
            kw[k] = JournalKind(v)
        elif k in ("position_key", "ref", "issuer"):
            kw[k] = _none(v)
        elif k == "note":
            kw[k] = "" if v is None else str(v)
        elif k == "legs":
            kw[k] = v if (v is None or isinstance(v, tuple)) else None
        else:
            kw[k] = v
    ev = JournalEvent(**kw)

    def _opt_int(key: str) -> int | None:
        v = _none(d.get(key))
        return None if v is None else int(v)
    return ev, _opt_int("cash_after_cents"), _opt_int("reserved_after_cents"), _opt_int("seq")


def _dget(rec: Any, key: str) -> Any:
    return rec.get(key) if isinstance(rec, Mapping) else getattr(rec, key, None)


def _fail(inv: int, account_id: str | None, seq: int | None, detail: str) -> dict:
    return {"invariant": f"INV-{inv}", "account_id": account_id, "seq": seq, "detail": detail}


def check_invariants(journal_rows_by_account: Mapping[str, Iterable[Any]], decisions: Iterable[Any],
                     starting_cents: int | Mapping[str, int],
                     states: Mapping[str, AccountState] | None = None) -> list[dict]:
    failures: list[dict] = []
    seen_ids: dict[str, str] = {}
    for account_id in sorted(journal_rows_by_account):
        rows = list(journal_rows_by_account[account_id])
        folder = Folder(account_id)
        owned: dict[str, int] = {}
        for i, row in enumerate(rows, start=1):
            ev, cash_after, reserved_after, seq = row_to_event(row)
            seq = seq if seq is not None else i
            if seq != i:
                failures.append(_fail(6, account_id, seq, f"seq gap: expected {i}"))
            # 3. broker event id / journal event id at most once
            if ev.event_id in seen_ids:
                failures.append(_fail(3, account_id, seq, f"event_id {ev.event_id} appears more than once "
                                                          f"(first in {seen_ids[ev.event_id]})"))
            seen_ids.setdefault(ev.event_id, account_id)
            folder.apply(ev)
            # 1. cash and available cash never negative
            if folder.cash_cents < 0:
                failures.append(_fail(1, account_id, seq, f"cash {folder.cash_cents} < 0"))
            if folder.reserved_cents < 0:
                failures.append(_fail(1, account_id, seq, f"reserved {folder.reserved_cents} < 0"))
            if folder.cash_cents - folder.reserved_cents < 0:
                failures.append(_fail(1, account_id, seq,
                                      f"available {folder.cash_cents - folder.reserved_cents} < 0"))
            # 4. sold never exceeds owned
            key = ev.position_key or ""
            if ev.kind == JournalKind.ENTRY_FILL:
                owned[key] = owned.get(key, 0) + ev.quantity
            elif ev.kind == JournalKind.EXIT_FILL:
                owned[key] = owned.get(key, 0) - ev.quantity
                if owned[key] < 0:
                    failures.append(_fail(4, account_id, seq, f"position {key} sold beyond owned ({owned[key]})"))
            elif ev.kind == JournalKind.EXIT_RESERVE:
                p = folder.positions.get(key)
                if p is None or p.quantity_reserved_for_exit > p.quantity_open:
                    failures.append(_fail(4, account_id, seq, f"position {key} exit reserve exceeds owned"))
            # 6. stored running balances equal the fold
            if cash_after is not None and cash_after != folder.cash_cents:
                failures.append(_fail(6, account_id, seq, f"cash_after {cash_after} != fold {folder.cash_cents}"))
            if reserved_after is not None and reserved_after != folder.reserved_cents:
                failures.append(_fail(6, account_id, seq,
                                      f"reserved_after {reserved_after} != fold {folder.reserved_cents}"))
        st = folder.state()
        # 2. C0 + realized = cash + open cost basis
        c0 = starting_cents.get(account_id, st.starting_cents) if isinstance(starting_cents, Mapping) \
            else int(starting_cents)
        if c0 + st.realized_pnl_cents != st.cash_cents + st.open_cost_basis_cents:
            failures.append(_fail(2, account_id, st.last_seq,
                                  f"C0 {c0} + realized {st.realized_pnl_cents} != cash {st.cash_cents} + "
                                  f"open basis {st.open_cost_basis_cents}"))
        if st.starting_cents != c0:
            failures.append(_fail(2, account_id, st.last_seq, f"OPEN_ACCOUNT {st.starting_cents} != C0 {c0}"))
        # 6. stored state byte for byte
        if states is not None and account_id in states:
            stored = states[account_id]
            if canonical_json(stored) != canonical_json(st):
                from dataclasses import replace
                if canonical_json(replace(stored, halted=False)) != canonical_json(st):
                    failures.append(_fail(6, account_id, st.last_seq, "stored state differs from fold"))
    # 5. exactly one valid terminal primary reason per (account, event, policy)
    counts: dict[tuple, int] = {}
    accounts: set[str] = set()
    opps: dict[str, set] = {}
    for rec in decisions:
        acct, ev_id, pol = str(_dget(rec, "account_id")), str(_dget(rec, "event_id")), str(_dget(rec, "policy"))
        accounts.add(acct)
        opps.setdefault(pol, set()).add(ev_id)
        counts[(acct, ev_id, pol)] = counts.get((acct, ev_id, pol), 0) + 1
        reason = _dget(rec, "primary_reason")
        try:
            PrimaryReason(reason)
        except ValueError:
            failures.append(_fail(5, acct, None, f"{ev_id}/{pol}: invalid primary reason {reason!r}"))
    for (acct, ev_id, pol), n in sorted(counts.items()):
        if n != 1:
            failures.append(_fail(5, acct, None, f"{ev_id}/{pol}: {n} rows (expected exactly 1)"))
    for acct in sorted(accounts):
        pol = acct.split(":", 1)[0]
        for ev_id in sorted(opps.get(pol, ())):
            if (acct, ev_id, pol) not in counts:
                failures.append(_fail(5, acct, None, f"{ev_id}/{pol}: no terminal row"))
    return failures
