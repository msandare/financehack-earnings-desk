"""A7: document store, journal (idempotency, conflicts, restart), fold, invariants, store factory."""
from __future__ import annotations

from dataclasses import replace
from datetime import date
from decimal import Decimal as D

import pytest

from desk.contracts.canonical import canonical_json
from desk.contracts.clock import et
from desk.contracts.enums import JournalKind
from desk.contracts.types import DecisionRecord, JournalEvent
from desk.state.docstore import ConflictError, InMemoryDocStore, SqliteDocStore
from desk.state.fold import allocate_basis, fold_events
from desk.state.invariants import check_invariants
from desk.state.journal import InMemoryJournal, JournalConflict, SqliteJournal
from desk.state.stores import open_decision_store

S = date(2025, 10, 27)
A = "THROUGH:CHALLENGER"
PK = "WFZ-2025Q3|THROUGH"


def ev(eid: str, kind: JournalKind, ts_hhmm: str = "15:45", session: date = S, **kw) -> JournalEvent:
    return JournalEvent(event_id=eid, run_id="r", account_id=kw.pop("account_id", A), ts=et(session, ts_hhmm),
                        kind=kind, **kw)


def wf0_challenger_events() -> list[JournalEvent]:
    N = date(2025, 10, 28)
    return [
        ev("open", JournalKind.OPEN_ACCOUNT, "00:00", cash_delta_cents=5_000_000),
        ev("res", JournalKind.RESERVE, reserved_delta_cents=333_360, position_key=PK, quantity=4),
        ev("fill", JournalKind.ENTRY_FILL, "15:47", cash_delta_cents=-332_560, reserved_delta_cents=-332_560,
           position_key=PK, quantity=4, price=D("8.30"), fee_cents=560, issuer="WFZ"),
        ev("rel", JournalKind.RELEASE, "15:47", reserved_delta_cents=-800, position_key=PK),
        ev("xres", JournalKind.EXIT_RESERVE, "10:00", N, position_key=PK, quantity=4),
        ev("x1", JournalKind.EXIT_FILL, "10:01", N, cash_delta_cents=272_580, position_key=PK, quantity=3,
           price=D("9.10"), fee_cents=420),
        ev("x2", JournalKind.EXIT_FILL, "10:02", N, cash_delta_cents=89_860, position_key=PK, quantity=1,
           price=D("9.00"), fee_cents=140),
    ]


# --------------------------------------------------------------------------- docstore
@pytest.fixture(params=["memory", "sqlite"])
def store(request, tmp_path):
    return InMemoryDocStore() if request.param == "memory" else SqliteDocStore(tmp_path / "d.db")


def test_docstore_put_is_idempotent_and_immutable(store):
    assert store.put("snapshots", "s1", {"a": 1, "b": "x"}) is True
    assert store.put("snapshots", "s1", {"b": "x", "a": 1}) is False      # same canonical content
    with pytest.raises(ConflictError):
        store.put("snapshots", "s1", {"a": 2})
    assert store.get("snapshots", "s1") == {"a": 1, "b": "x"}
    assert store.get("snapshots", "missing") is None


def test_docstore_mutable_find_all(store):
    store.put("runs", "r1", {"run_id": "r1", "mode": "FIXTURE"}, immutable=False)
    assert store.put("runs", "r1", {"run_id": "r1", "mode": "HISTORICAL"}, immutable=False) is True
    store.put("runs", "r2", {"run_id": "r2", "mode": "FIXTURE"}, immutable=False)
    assert [d["run_id"] for d in store.all("runs")] == ["r1", "r2"]
    assert store.find("runs", mode="FIXTURE") == [{"run_id": "r2", "mode": "FIXTURE"}]
    assert store.find("runs", mode="HISTORICAL")[0]["run_id"] == "r1"
    assert store.all("nothing") == []


def test_sqlite_docstore_survives_restart(tmp_path):
    p = tmp_path / "d.db"
    SqliteDocStore(p).put("snapshots", "k", {"x": D("1.50")})
    s2 = SqliteDocStore(p)
    assert s2.get("snapshots", "k") == {"x": "1.5"}
    with pytest.raises(ConflictError):
        s2.put("snapshots", "k", {"x": "2"})


# --------------------------------------------------------------------------- journal
@pytest.fixture(params=["memory", "sqlite"])
def journal(request, tmp_path):
    return InMemoryJournal() if request.param == "memory" else SqliteJournal(tmp_path / "j.db")


def test_journal_seq_starts_at_one_per_account(journal):
    r1 = journal.append(ev("a1", JournalKind.OPEN_ACCOUNT, cash_delta_cents=100))
    r2 = journal.append(ev("b1", JournalKind.OPEN_ACCOUNT, cash_delta_cents=100, account_id="THROUGH:CASH"))
    r3 = journal.append(ev("a2", JournalKind.RESERVE, reserved_delta_cents=10))
    assert (r1.seq, r2.seq, r3.seq) == (1, 1, 2)
    assert {r1.status, r2.status, r3.status} == {"APPENDED"}
    assert journal.accounts() == sorted([A, "THROUGH:CASH"])
    assert [e.event_id for e in journal.events(A)] == ["a1", "a2"]


def test_journal_duplicate_and_conflict_halts(journal):
    e = ev("fill", JournalKind.OPEN_ACCOUNT, cash_delta_cents=100)
    journal.append(e)
    dup = journal.append(e)
    assert dup.status == "DUPLICATE" and dup.seq == 1
    assert journal.fold(A).cash_cents == 100
    with pytest.raises(JournalConflict):
        journal.append(replace(e, cash_delta_cents=200))
    assert journal.fold(A).halted is True
    assert journal.fold(A).cash_cents == 100
    with pytest.raises(JournalConflict):
        journal.append(ev("other", JournalKind.RESERVE, reserved_delta_cents=1))


def test_q04_duplicate_broker_event_then_restart_applied_once(tmp_path):
    p = tmp_path / "j.db"
    j = SqliteJournal(p)
    events = wf0_challenger_events()
    for e in events:
        j.append(e)
    fill = events[2]
    assert j.append(fill).status == "DUPLICATE"
    before = j.fold(A)
    j2 = SqliteJournal(p)                                   # restart
    assert j2.append(fill).status == "DUPLICATE"
    after = j2.fold(A)
    assert canonical_json(before) == canonical_json(after)
    assert after.cash_cents == 5_029_880 and after.realized_pnl_cents == 29_880
    assert len(j2.events(A)) == len(events)
    assert j2.events(A) == events                          # decode round-trip is exact


def test_sqlite_journal_conflict_halt_persists(tmp_path):
    p = tmp_path / "j.db"
    j = SqliteJournal(p)
    e = ev("x", JournalKind.OPEN_ACCOUNT, cash_delta_cents=1)
    j.append(e)
    with pytest.raises(JournalConflict):
        j.append(replace(e, note="changed"))
    assert SqliteJournal(p).is_halted(A)


# --------------------------------------------------------------------------- fold
def test_allocation_rule():
    assert allocate_basis(332_560, 4, 3) == 249_420
    assert allocate_basis(83_140, 1, 1) == 83_140
    assert allocate_basis(100, 3, 1) == 33 and allocate_basis(67, 2, 2) == 67


def test_fold_wf0_challenger():
    events = wf0_challenger_events()
    st = fold_events(A, events)
    assert (st.starting_cents, st.cash_cents, st.reserved_cents, st.realized_pnl_cents) == \
        (5_000_000, 5_029_880, 0, 29_880)
    assert st.last_seq == 7 and st.open_positions == ()
    mid = fold_events(A, events[:6])
    assert mid.realized_pnl_cents == 23_160                  # split [23,160, 6,720]
    pos = mid.open_positions[0]
    assert (pos.quantity_open, pos.cost_basis_cents, pos.quantity_reserved_for_exit) == (1, 83_140, 1)
    assert mid.starting_cents + mid.realized_pnl_cents == mid.cash_cents + mid.open_cost_basis_cents
    assert canonical_json(fold_events(A, events)) == canonical_json(st)   # deterministic


# --------------------------------------------------------------------------- invariants
def _row(e: JournalEvent, seq: int, cash_after: int, reserved_after: int) -> dict:
    return {"seq": seq, "event_id": e.event_id, "run_id": e.run_id, "account_id": e.account_id, "ts": e.ts,
            "kind": e.kind.value, "cash_delta_cents": e.cash_delta_cents,
            "reserved_delta_cents": e.reserved_delta_cents, "position_key": e.position_key, "quantity": e.quantity,
            "price": e.price, "fee_cents": e.fee_cents, "ref": e.ref, "issuer": e.issuer, "note": e.note,
            "cash_after_cents": cash_after, "reserved_after_cents": reserved_after}


def _decision(account_id=A, event_id="WFZ-2025Q3", reason="FILLED_CLOSED") -> dict:
    return {"account_id": account_id, "event_id": event_id, "policy": "THROUGH", "primary_reason": reason}


def test_invariants_clean_and_byte_for_byte_state():
    events = wf0_challenger_events()
    st = fold_events(A, events)
    assert check_invariants({A: events}, [_decision()], 5_000_000, states={A: st}) == []
    bad_state = replace(st, cash_cents=st.cash_cents + 1)
    fails = check_invariants({A: events}, [_decision()], 5_000_000, states={A: bad_state})
    assert [f["invariant"] for f in fails] == ["INV-6"]


def test_invariants_detect_each_violation():
    events = wf0_challenger_events()
    # 1: available cash negative
    over = [events[0], replace(events[1], reserved_delta_cents=6_000_000)]
    assert "INV-1" in {f["invariant"] for f in check_invariants({A: over}, [_decision()], 5_000_000)}
    # 3: duplicate broker event id
    dup = events + [replace(events[6], event_id="x1")]
    inv = {f["invariant"] for f in check_invariants({A: dup}, [_decision()], 5_000_000)}
    assert "INV-3" in inv and "INV-4" in inv               # also oversold (4 + 1 > 4)
    # 2: starting equity mismatch
    assert "INV-2" in {f["invariant"] for f in check_invariants({A: events}, [_decision()], 4_000_000)}
    # 5: two rows / invalid reason / missing row
    two = [_decision(), _decision(reason="LIMIT_EXPIRED")]
    assert "INV-5" in {f["invariant"] for f in check_invariants({A: events}, two, 5_000_000)}
    assert "INV-5" in {f["invariant"] for f in check_invariants({A: events}, [_decision(reason="NOPE")], 5_000_000)}
    missing = [_decision(), _decision(account_id="THROUGH:CASH", event_id="OTHER", reason="CASH_ACCOUNT")]
    assert "INV-5" in {f["invariant"] for f in check_invariants({A: events}, missing, 5_000_000)}
    # 6: stored running balance differs from the fold
    rows = []
    cash = res = 0
    for i, e in enumerate(events, start=1):
        cash += e.cash_delta_cents
        res += e.reserved_delta_cents
        rows.append(_row(e, i, cash, res))
    assert check_invariants({A: rows}, [_decision()], 5_000_000) == []
    rows[3]["cash_after_cents"] += 1
    assert {f["invariant"] for f in check_invariants({A: rows}, [_decision()], 5_000_000)} == {"INV-6"}


def test_invariants_accept_csv_strings():
    events = wf0_challenger_events()
    rows = []
    cash = res = 0
    for i, e in enumerate(events, start=1):
        cash += e.cash_delta_cents
        res += e.reserved_delta_cents
        r = _row(e, i, cash, res)
        rows.append({k: ("" if v is None else str(v) if not hasattr(v, "isoformat") else
                         v.strftime("%Y-%m-%dT%H:%M:%S.%fZ")) for k, v in r.items()})
    assert check_invariants({A: rows}, [_decision()], {A: 5_000_000}) == []


def test_invariants_accept_decision_records():
    from desk.contracts.enums import Action, Arm, Partition, Policy, PrimaryReason
    rec = DecisionRecord(run_id="r", account_id=A, arm=Arm.CHALLENGER, policy=Policy.THROUGH, event_id="WFZ-2025Q3",
                         issuer="WFZ", partition=Partition.FIXTURE, snapshot_id=None, v=None, limit=None,
                         proposed_quantity=0, authorized_quantity=0, action=Action.PASS,
                         primary_reason=PrimaryReason.FILLED_CLOSED, flags=(), entry_frame=None, entry_price=None,
                         exit_quantity=0, exit_proceeds_cents=0, entry_cost_cents=0, realized_pnl_cents=0,
                         research_cost_usd=D(0), nav_complete=True)
    assert check_invariants({A: wf0_challenger_events()}, [rec], 5_000_000) == []


# --------------------------------------------------------------------------- store factory
def test_open_decision_store_env_path(tmp_path, monkeypatch):
    p = tmp_path / "sub" / "decision.db"
    monkeypatch.setenv("DESK_DECISION_DB", str(p))
    docs, j = open_decision_store()
    docs.put("runs", "r", {"x": 1})
    j.append(ev("o", JournalKind.OPEN_ACCOUNT, cash_delta_cents=5))
    docs2, j2 = open_decision_store(p)
    assert docs2.get("runs", "r") == {"x": 1}
    assert j2.fold(A).cash_cents == 5
    import sqlite3
    mode = sqlite3.connect(p).execute("PRAGMA journal_mode").fetchone()[0]
    assert mode.lower() == "delete"


def test_sqlite_journal_scope_isolates_runs(tmp_path):
    p = tmp_path / "shared.db"
    j1, j2 = SqliteJournal(p, scope="run-1"), SqliteJournal(p, scope="run-2")
    j1.append(ev("o1", JournalKind.OPEN_ACCOUNT, cash_delta_cents=100))
    r = j2.append(ev("o2", JournalKind.OPEN_ACCOUNT, cash_delta_cents=200))
    assert r.seq == 1
    assert j1.fold(A).cash_cents == 100 and j2.fold(A).cash_cents == 200
    assert j1.accounts() == [A] and SqliteJournal(p, scope="run-1").events(A)[0].event_id == "o1"
    _, j3 = open_decision_store(p, run_id="run-2")
    assert j3.fold(A).cash_cents == 200
