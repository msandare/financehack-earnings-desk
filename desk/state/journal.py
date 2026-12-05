"""Append-only journal (contracts.protocols.Journal), SQLite and in memory (A7, sections 10.5, 11.4).

- append() is idempotent on event_id: same payload hash -> AppendResult(status="DUPLICATE"), nothing changes;
  a different payload under an existing event_id raises JournalConflict and halts the account(s) involved.
  Appends to a halted account raise JournalConflict.
- seq is per account and starts at 1.
- SqliteJournal persists every append (journal_mode=DELETE), so a new instance on the same file restores state.
"""
from __future__ import annotations

import json
import sqlite3
import threading
from pathlib import Path

from desk.contracts.canonical import canonical_json, sha256_hex
from desk.contracts.codec import from_dict
from desk.contracts.types import AccountState, AppendResult, JournalEvent
from desk.state.fold import fold_events


class JournalConflict(Exception):
    """Conflicting payload under an existing event_id (the account is halted)."""


def _payload(ev: JournalEvent) -> tuple[str, str]:
    text = canonical_json(ev)
    return text, sha256_hex(text)


class InMemoryJournal:
    """Unit-test adapter; does not survive a restart (Q18 uses SqliteJournal)."""

    def __init__(self) -> None:
        self._by_id: dict[str, tuple[str, int, str]] = {}   # event_id -> (account_id, seq, hash)
        self._events: dict[str, list[JournalEvent]] = {}
        self._halted: dict[str, str] = {}

    def append(self, event: JournalEvent) -> AppendResult:
        _, h = _payload(event)
        cur = self._by_id.get(event.event_id)
        if cur is not None:
            acct, seq, stored = cur
            if stored == h:
                return AppendResult(event_id=event.event_id, seq=seq, status="DUPLICATE")
            for a in {acct, event.account_id}:
                self._halted.setdefault(a, f"conflicting payload for event_id {event.event_id}")
            raise JournalConflict(f"event_id {event.event_id}: payload differs from stored event")
        if event.account_id in self._halted:
            raise JournalConflict(f"account {event.account_id} is halted: {self._halted[event.account_id]}")
        lst = self._events.setdefault(event.account_id, [])
        lst.append(event)
        seq = len(lst)
        self._by_id[event.event_id] = (event.account_id, seq, h)
        return AppendResult(event_id=event.event_id, seq=seq, status="APPENDED")

    def events(self, account_id: str) -> list[JournalEvent]:
        return list(self._events.get(account_id, []))

    def accounts(self) -> list[str]:
        return sorted(self._events)

    def is_halted(self, account_id: str) -> bool:
        return account_id in self._halted

    def fold(self, account_id: str) -> AccountState:
        st = fold_events(account_id, self.events(account_id))
        if self.is_halted(account_id):
            from dataclasses import replace
            st = replace(st, halted=True)
        return st


class SqliteJournal:
    """Persistent journal. `scope` (e.g. the run_id) isolates accounts of different runs sharing one file:
    account "THROUGH:CASH" of scope "r1" is stored as "r1/THROUGH:CASH" and seq restarts at 1 per scope."""

    def __init__(self, path: str | Path, scope: str | None = None):
        self.path = str(path)
        self.scope = scope
        if self.path != ":memory:":
            Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._conn = sqlite3.connect(self.path, check_same_thread=False)
        self._conn.execute("PRAGMA journal_mode=DELETE")
        self._conn.execute(
            "CREATE TABLE IF NOT EXISTS journal (account_id TEXT NOT NULL, seq INTEGER NOT NULL, "
            "event_id TEXT NOT NULL UNIQUE, hash TEXT NOT NULL, payload TEXT NOT NULL, "
            "PRIMARY KEY (account_id, seq))")
        self._conn.execute(
            "CREATE TABLE IF NOT EXISTS journal_halts (account_id TEXT PRIMARY KEY, reason TEXT NOT NULL)")
        self._conn.commit()

    def close(self) -> None:
        self._conn.close()

    def _k(self, account_id: str) -> str:
        return f"{self.scope}/{account_id}" if self.scope else account_id

    def _halt(self, account_id: str, reason: str) -> None:
        self._conn.execute("INSERT OR IGNORE INTO journal_halts (account_id, reason) VALUES (?, ?)",
                           (account_id, reason))

    def append(self, event: JournalEvent) -> AppendResult:
        text, h = _payload(event)
        with self._lock:
            row = self._conn.execute("SELECT account_id, seq, hash FROM journal WHERE event_id=?",
                                     (event.event_id,)).fetchone()
            if row is not None:
                acct, seq, stored = row
                if stored == h:
                    return AppendResult(event_id=event.event_id, seq=int(seq), status="DUPLICATE")
                for a in sorted({acct, self._k(event.account_id)}):
                    self._halt(a, f"conflicting payload for event_id {event.event_id}")
                self._conn.commit()
                raise JournalConflict(f"event_id {event.event_id}: payload differs from stored event")
            key = self._k(event.account_id)
            halt = self._conn.execute("SELECT reason FROM journal_halts WHERE account_id=?", (key,)).fetchone()
            if halt is not None:
                raise JournalConflict(f"account {event.account_id} is halted: {halt[0]}")
            seq = int(self._conn.execute("SELECT COALESCE(MAX(seq), 0) FROM journal WHERE account_id=?",
                                         (key,)).fetchone()[0]) + 1
            self._conn.execute("INSERT INTO journal (account_id, seq, event_id, hash, payload) VALUES (?,?,?,?,?)",
                               (key, seq, event.event_id, h, text))
            self._conn.commit()
            return AppendResult(event_id=event.event_id, seq=seq, status="APPENDED")

    def events(self, account_id: str) -> list[JournalEvent]:
        rows = self._conn.execute("SELECT payload FROM journal WHERE account_id=? ORDER BY seq",
                                  (self._k(account_id),)).fetchall()
        return [from_dict(JournalEvent, json.loads(r[0])) for r in rows]

    def accounts(self) -> list[str]:
        keys = [r[0] for r in self._conn.execute("SELECT DISTINCT account_id FROM journal ORDER BY account_id")]
        if not self.scope:
            return [k for k in keys if "/" not in k]
        pre = f"{self.scope}/"
        return [k[len(pre):] for k in keys if k.startswith(pre)]

    def is_halted(self, account_id: str) -> bool:
        return self._conn.execute("SELECT 1 FROM journal_halts WHERE account_id=?",
                                  (self._k(account_id),)).fetchone() is not None

    def fold(self, account_id: str) -> AccountState:
        st = fold_events(account_id, self.events(account_id))
        if self.is_halted(account_id):
            from dataclasses import replace
            st = replace(st, halted=True)
        return st
