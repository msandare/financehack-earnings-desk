"""Q37/Q45/Q46 qualification runner offline: runs on mongomock, cleans up only its own data, never leaks a URI."""
from __future__ import annotations

import json

import pytest

from desk.state import mongo_check as mc


def _fake_uri(user: str, pw: str, query: str = "") -> str:
    # assembled at runtime so no credential-shaped connection string is committed (secret scanners)
    return "mongodb" + "://" + user + ":" + pw + "@" + "127.0.0.1:1/" + query


SECRETS = {
    "MONGODB_URI_DECISION": _fake_uri("desk_decision_rw", "Dec-Pw-9f3k", "?serverSelectionTimeoutMS=300"),
    "MONGODB_URI_EVAL": _fake_uri("desk_eval", "Eval-Pw-77xq"),
    "MONGODB_URI_VIEWER": _fake_uri("desk_viewer", "View-Pw-k2m4"),
}
FORBIDDEN = ("Dec-Pw-9f3k", "Eval-Pw-77xq", "View-Pw-k2m4", "mongodb" + "://", "127.0.0.1:1", "desk_decision_rw:")


def test_redact_removes_uri_user_password_and_host(monkeypatch):
    for k, v in SECRETS.items():
        monkeypatch.setenv(k, v)
    msg = f"failed {SECRETS['MONGODB_URI_EVAL']} at 127.0.0.1:1 for desk_eval with Eval-Pw-77xq"
    out = mc.redact(msg)
    assert not any(f in out for f in FORBIDDEN) and "desk_eval" not in out
    out2 = mc.describe_error(RuntimeError(msg))
    assert out2.startswith("RuntimeError") and not any(f in out2 for f in FORBIDDEN)


def test_main_against_unreachable_cluster_prints_names_only(monkeypatch, capsys):
    pytest.importorskip("pymongo")
    for k, v in SECRETS.items():
        monkeypatch.setenv(k, v)
    code = mc.main(["--no-q45", "--no-q46", "--server-timeout-ms", "300"])
    out = capsys.readouterr()
    text = out.out + out.err
    assert code == 1 and "FAIL" in text and "PING MONGODB_URI_DECISION" in text
    assert not any(f in text for f in FORBIDDEN)


def test_main_without_env_reports_names_and_exits_2(monkeypatch, capsys):
    for k in SECRETS:
        monkeypatch.delenv(k, raising=False)
    assert mc.main(["--no-q45", "--no-q46"]) == 2
    text = capsys.readouterr().out
    assert "MONGODB_URI_DECISION" in text and "not set" in text


def test_qualify_on_mongomock_passes_q37_and_cleans_up_only_its_own_data():
    mongomock = pytest.importorskip("mongomock")
    cli = mongomock.MongoClient()
    from datetime import date

    from desk.contracts.clock import et
    from desk.contracts.enums import JournalKind
    from desk.contracts.types import JournalEvent
    from desk.state.mongo_store import MongoDocStore, MongoJournal
    # pre-existing data that qualification must not touch
    MongoJournal(client=cli, scope="real-run").append(JournalEvent(
        event_id="real-1", run_id="real", account_id="THROUGH:CASH", ts=et(date(2025, 10, 27), "00:00"),
        kind=JournalKind.OPEN_ACCOUNT, cash_delta_cents=5))
    MongoDocStore(client=cli).put("snapshots", "keep", {"a": 1})
    cli["desk_public"]["exports"].insert_one({"_id": "keep"})

    res = mc.qualify(None, clients={k: cli for k in SECRETS}, run_q45=True, run_q46=True, index_timeout_s=1)
    rows = {r["id"]: r for r in res["rows"]}
    assert rows["Q37-CONTRACT"]["status"] == "PASS", rows["Q37-CONTRACT"]
    assert rows["Q37-REPLAY"]["status"] == "PASS", rows["Q37-REPLAY"]
    # mongomock has no access control: the credential-boundary checks must FAIL, not silently pass
    assert rows["Q37-AUTHZ"]["status"] == "FAIL" and rows["Q46-INSERT"]["status"] == "FAIL"
    assert rows["Q46-STREAM"]["status"] in ("WARN", "PASS") and rows["Q45"]["status"] in ("FAIL", "SKIP")
    assert rows["CLEANUP"]["status"] == "PASS" and res["ok"] is False

    qid = res["qual_run_id"]
    j = cli["desk_decision"]["journal"]
    assert j.count_documents({"scope": {"$regex": f"^{qid}"}}) == 0
    assert j.count_documents({"event_id": "real-1"}) == 1
    assert MongoDocStore(client=cli).get("snapshots", "keep") == {"a": 1}
    for db in ("desk_decision", "desk_public"):
        assert not [c for c in cli[db].list_collection_names() if c.startswith("qual_")]
    assert cli["desk_public"]["exports"].count_documents({}) == 1
    assert not any(f in json.dumps(res) for f in FORBIDDEN)
