"""22.3.2 / Q46 offline: the change-stream follower (fake client; mongomock has no change streams)."""
from __future__ import annotations

import pytest

from desk.state.mongo_live import follow_journal


class _Stream:
    def __init__(self, changes):
        self.changes = list(changes)

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def try_next(self):
        return self.changes.pop(0) if self.changes else None


class _Db:
    def __init__(self, changes):
        self.changes, self.calls = changes, []

    def watch(self, pipeline, **kw):
        self.calls.append((pipeline, kw))
        return _Stream(self.changes)

    def __getattr__(self, name):          # any write method would be a bug: the follower is read-only
        raise AssertionError(f"follow_journal must not call {name}")


class _Client:
    def __init__(self, db):
        self.db = db

    def __getitem__(self, name):
        assert name == "desk_decision"
        return self.db


def _jchange(seq):
    return {"operationType": "insert", "ns": {"db": "desk_decision", "coll": "journal"}, "documentKey": {"_id": seq},
            "fullDocument": {"account": "THROUGH:CASH", "account_id": "r/THROUGH:CASH", "seq": seq, "kind": "MARK",
                             "cash_delta_cents": 0, "scope": "r", "payload": f'{{"event_id":"e{seq}"}}'}}


def test_follow_journal_streams_journal_and_snapshots_then_stops():
    snap = {"operationType": "insert", "ns": {"coll": "snapshots"}, "documentKey": {"_id": "s1"},
            "fullDocument": {"_id": "s1", "json": '{"snapshot_id":"s1"}', "hash": "h"}}
    db = _Db([_jchange(1), snap, _jchange(2), _jchange(3)])
    got, ready = [], []
    n = follow_journal(_Client(db), got.append, max_events=3, timeout_s=5, on_ready=lambda: ready.append(1))
    assert n == 3 and ready == [1]
    assert got[0]["collection"] == "journal" and got[0]["seq"] == 1 and got[0]["event"] == {"event_id": "e1"}
    assert got[1] == {"collection": "snapshots", "operation": "insert", "key": "s1",
                      "document": {"snapshot_id": "s1"}}
    match = db.calls[0][0][0]["$match"]
    assert match["ns.coll"] == {"$in": ["journal", "snapshots"]}


def test_follow_journal_timeout_and_scope_filter():
    db = _Db([])
    assert follow_journal(_Client(db), lambda c: None, timeout_s=0.2, scope="run-7") == 0
    assert {"fullDocument.scope": "run-7"} in db.calls[0][0][0]["$match"]["$or"]


@pytest.mark.parametrize("env", ["MONGODB_URI_DECISION", "MONGODB_URI_EVAL"])
def test_follow_journal_refuses_non_viewer_credentials(env):
    with pytest.raises(ValueError, match="MONGODB_URI_VIEWER"):
        follow_journal(env, lambda c: None, max_events=1)
