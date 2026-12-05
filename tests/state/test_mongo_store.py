"""A7 / 22.3 / Q37 offline: the tests/state contract scenarios against MongoDocStore and MongoJournal (mongomock).

The SQLite contract tests in test_a7_state.py are re-run verbatim with Mongo-backed fixtures, plus restart,
halt persistence, scope isolation and fold/journal-hash equality with SqliteJournal on WF-0 and GF-1..3.
"""
from __future__ import annotations

import importlib.util
import json
from dataclasses import replace
from pathlib import Path

import pytest

mongomock = pytest.importorskip("mongomock")

from desk.contracts.canonical import canonical_json, sha256_hex
from desk.contracts.enums import JournalKind
from desk.state.docstore import ConflictError
from desk.state.journal import JournalConflict, SqliteJournal
from desk.state.mongo_check import replay_compare, run_contract_scenarios
from desk.state.mongo_store import (
    MongoConfigError,
    MongoDocStore,
    MongoJournal,
    get_client,
    journal_hash,
    open_mongo_decision_store,
    open_mongo_outcome_store,
    open_mongo_public_store,
)


def _load_a7():
    spec = importlib.util.spec_from_file_location("_a7_state_contract", Path(__file__).with_name("test_a7_state.py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


a7 = _load_a7()
A = a7.A


@pytest.fixture
def client():
    return mongomock.MongoClient()


# --------------------------------------------------------------------------- the SQLite contract tests, verbatim
def test_contract_docstore_put_is_idempotent_and_immutable(client):
    a7.test_docstore_put_is_idempotent_and_immutable(MongoDocStore(client=client))


def test_contract_docstore_mutable_find_all(client):
    a7.test_docstore_mutable_find_all(MongoDocStore(client=client))


def test_contract_journal_seq_starts_at_one_per_account(client):
    a7.test_journal_seq_starts_at_one_per_account(MongoJournal(client=client))


def test_contract_journal_duplicate_and_conflict_halts(client):
    a7.test_journal_duplicate_and_conflict_halts(MongoJournal(client=client))


def test_contract_scenarios_used_by_live_qualification(client):
    docs = MongoDocStore(client=client)
    fails = run_contract_scenarios(docs, lambda s: MongoJournal(scope=f"q/{s}", client=client), prefix="q:",
                                   coll_prefix="tmp_")
    assert fails == []


# --------------------------------------------------------------------------- restart / persistence
def test_docstore_survives_restart_and_stores_canonical_json(client):
    MongoDocStore(client=client).put("snapshots", "k", {"x": a7.D("1.50"), "b": [1, "z"]})
    s2 = MongoDocStore(client=client)                         # restart = new instance on the same database
    assert s2.get("snapshots", "k") == {"b": [1, "z"], "x": "1.5"}
    with pytest.raises(ConflictError):
        s2.put("snapshots", "k", {"x": "2"})
    raw = client["desk_decision"]["snapshots"].find_one({"_id": "k"})
    assert raw["json"] == canonical_json({"x": a7.D("1.50"), "b": [1, "z"]})
    assert raw["hash"] == sha256_hex(raw["json"]) and raw["doc"] == {"b": [1, "z"], "x": "1.5"}


def test_mutable_then_immutable_put_conflicts(client):
    s = MongoDocStore(client=client)
    s.put("runs", "r", {"a": 1})                               # immutable by default
    with pytest.raises(ConflictError):
        s.put("runs", "r", {"a": 2}, immutable=False)        # stored immutable wins, as in SQLite


def test_q04_duplicate_broker_event_then_restart_applied_once(client):
    j = MongoJournal(client=client)
    events = a7.wf0_challenger_events()
    for e in events:
        j.append(e)
    fill = events[2]
    assert j.append(fill).status == "DUPLICATE"
    before = j.fold(A)
    j2 = MongoJournal(client=client)                          # restart
    assert j2.append(fill).status == "DUPLICATE"
    after = j2.fold(A)
    assert canonical_json(before) == canonical_json(after)
    assert after.cash_cents == 5_029_880 and after.realized_pnl_cents == 29_880
    assert j2.events(A) == events
    # continuing after restart allocates the next seq
    r = j2.append(a7.ev("after", JournalKind.MARK, "10:05", a7.date(2025, 10, 28), position_key=a7.PK))
    assert (r.status, r.seq) == ("APPENDED", len(events) + 1)


def test_conflict_halt_persists_across_restart(client):
    j = MongoJournal(client=client)
    e = a7.ev("x", JournalKind.OPEN_ACCOUNT, cash_delta_cents=1)
    j.append(e)
    with pytest.raises(JournalConflict):
        j.append(replace(e, note="changed"))
    j2 = MongoJournal(client=client)
    assert j2.is_halted(A) and j2.fold(A).halted
    assert j2.append(e).status == "DUPLICATE"                # existing id answers before the halt, as SQLite
    with pytest.raises(JournalConflict):
        j2.append(a7.ev("y", JournalKind.RESERVE, reserved_delta_cents=1))


def test_scope_isolates_runs_and_stale_seq_cache_recovers(client):
    j1, j2 = MongoJournal(client=client, scope="run-1"), MongoJournal(client=client, scope="run-2")
    j1.append(a7.ev("o1", JournalKind.OPEN_ACCOUNT, cash_delta_cents=100))
    assert j2.append(a7.ev("o2", JournalKind.OPEN_ACCOUNT, cash_delta_cents=200)).seq == 1
    assert j1.fold(A).cash_cents == 100 and j2.fold(A).cash_cents == 200
    assert j1.accounts() == [A] and MongoJournal(client=client).accounts() == []
    # a second writer instance on the same scope makes j1's cached next seq stale: the unique
    # (account_id, seq) index rejects the insert and j1 re-reads the tail instead of overwriting
    other = MongoJournal(client=client, scope="run-1")
    assert other.append(a7.ev("o1b", JournalKind.RESERVE, reserved_delta_cents=5)).seq == 2
    assert j1.append(a7.ev("o1c", JournalKind.RESERVE, reserved_delta_cents=7)).seq == 3
    assert [e.event_id for e in j1.events(A)] == ["o1", "o1b", "o1c"]


def test_journal_document_shape_and_indexes(client):
    j = MongoJournal(client=client, scope="s")
    e = a7.wf0_challenger_events()[2]
    j.append(e)
    coll = client["desk_decision"]["journal"]
    d = coll.find_one({"event_id": e.event_id})
    from bson.int64 import Int64
    assert d["payload"] == canonical_json(e) and d["hash"] == sha256_hex(canonical_json(e))
    assert d["account_id"] == f"s/{A}" and d["account"] == A and d["scope"] == "s" and d["kind"] == "ENTRY_FILL"
    assert isinstance(d["cash_delta_cents"], Int64) and d["cash_delta_cents"] == -332_560
    assert isinstance(d["seq"], Int64) and d["seq"] == 1 and isinstance(d["ts_ns"], Int64)
    info = coll.index_information()
    assert info["event_id_unique"]["unique"] and info["account_seq_unique"]["unique"]
    assert info["account_seq_unique"]["key"] == [("account_id", 1), ("seq", 1)]
    # payload stored by Mongo is byte-identical to the SQLite payload
    import sqlite3
    sj = SqliteJournal(":memory:")
    sj.append(e)
    assert sqlite3.Connection.execute(sj._conn, "SELECT payload FROM journal").fetchone()[0] == d["payload"]


def test_delete_scope_only_touches_own_scope(client):
    mine, theirs = MongoJournal(client=client, scope="qual-x/a"), MongoJournal(client=client, scope="prod-run")
    mine.append(a7.ev("m", JournalKind.OPEN_ACCOUNT, cash_delta_cents=1))
    theirs.append(a7.ev("t", JournalKind.OPEN_ACCOUNT, cash_delta_cents=1))
    assert mine.delete_scope() == 1
    assert mine.events(A) == [] and len(theirs.events(A)) == 1
    with pytest.raises(ValueError):
        MongoJournal(client=client).delete_scope()


# --------------------------------------------------------------------------- Q37 offline: fold equality on fixtures
def test_q37_fixture_replays_identical_to_sqlite_and_memory(client):
    fails, hashes = replay_compare(lambda fid: MongoJournal(client=client, scope=f"q37/{fid}"), qual_id="offline")
    assert fails == []
    assert set(hashes) == {"WF-0", "GF-1", "GF-2", "GF-3"}


def test_q37_fixture_run_id_journal_matches_sqlite(client, tmp_path):
    from desk.contracts.enums import Mode
    from desk.contracts.fixture import load_fixture
    from desk.execution.engine import run_replay
    fx = load_fixture("WF-0")
    sj, mj = SqliteJournal(tmp_path / "wf0.db", scope=fx.run_id), MongoJournal(client=client, scope=fx.run_id)
    r_s = run_replay(list(fx.plans), fx.quotes, fx.config, run_id=fx.run_id, mode=Mode.FIXTURE, journal=sj)
    r_m = run_replay(list(fx.plans), fx.quotes, fx.config, run_id=fx.run_id, mode=Mode.FIXTURE, journal=mj)
    assert r_s.journal_hash == r_m.journal_hash
    assert journal_hash(sj) == journal_hash(mj)
    for a in sj.accounts():
        assert canonical_json(sj.fold(a)) == canonical_json(mj.fold(a))
    if fx.expected.get("journal_hash"):
        assert r_m.journal_hash == fx.expected["journal_hash"]


# --------------------------------------------------------------------------- factories and secrets
def test_factories_use_config_names_and_injected_client(client):
    from desk.contracts.config import load_config
    cfg = load_config()
    docs, j = open_mongo_decision_store(cfg, run_id="r9", client=client)
    assert (docs.db_name, j.db_name, j.scope, docs.uri_env) == ("desk_decision", "desk_decision", "r9",
                                                                 "MONGODB_URI_DECISION")
    out = open_mongo_outcome_store(cfg, client=client)
    assert (out.db_name, out.uri_env) == ("desk_outcome", "MONGODB_URI_EVAL")
    pub_r, pub_w = open_mongo_public_store(cfg, client=client), open_mongo_public_store(cfg, writer=True,
                                                                                        client=client)
    assert (pub_r.db_name, pub_r.uri_env, pub_w.uri_env) == ("desk_public", "MONGODB_URI_VIEWER",
                                                             "MONGODB_URI_EVAL")


def test_missing_env_names_variable_only(monkeypatch):
    monkeypatch.delenv("MONGODB_URI_EVAL", raising=False)
    with pytest.raises(MongoConfigError, match="^MONGODB_URI_EVAL is not set$"):
        get_client("MONGODB_URI_EVAL")


def test_store_reprs_and_client_cache_never_expose_uri(monkeypatch):
    secret = "mongodb+srv" + "://" + "desk_decision_rw:Pw-S3cret-Value" + "@" + "cluster9.abcde.example.net/"
    monkeypatch.setenv("MONGODB_URI_DECISION", secret)
    import desk.state.mongo_store as ms
    monkeypatch.setattr(ms, "_CLIENTS", {})
    created = {}

    class FakeMongoClient:   # stands in for pymongo.MongoClient (no network, no DNS)
        def __init__(self, uri, **kw):
            created["uri_seen"] = uri == secret
            created["kw"] = kw

        def __getitem__(self, name):
            return mongomock.MongoClient()[name]

    import pymongo
    monkeypatch.setattr(pymongo, "MongoClient", FakeMongoClient)
    c1 = get_client("MONGODB_URI_DECISION", max_pool_size=5)
    assert get_client("MONGODB_URI_DECISION", max_pool_size=5) is c1            # one client per process
    assert created["uri_seen"] and created["kw"]["maxPoolSize"] == 5
    docs, j = MongoDocStore(), MongoJournal(scope="s")
    for text in (repr(docs), repr(j), str(vars(docs).get("uri_env")), json.dumps(list(ms._CLIENTS.keys()))):
        assert "Pw-S3cret-Value" not in text and "mongodb+srv" not in text and "cluster9" not in text


def test_unsafe_keys_and_big_ints_round_trip_via_json(client):
    s = MongoDocStore(client=client)
    weird = {"a.b": 1, "$x": "y", "big": 2 ** 70, "k": "v"}
    assert s.put("claims", "w", weird) is True and s.put("claims", "w", dict(weird)) is False
    s.put("claims", "n", {"k": "v", "big": 1})
    assert s.get("claims", "w") == json.loads(canonical_json(weird))
    assert [d["big"] for d in s.find("claims", k="v")] == [1, 2 ** 70]
    assert s.find("claims", big=2 ** 70) == [s.get("claims", "w")]
    assert "doc" not in client["desk_decision"]["claims"].find_one({"_id": "w"})
