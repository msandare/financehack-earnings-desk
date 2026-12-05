"""A8: run-directory writers, replay_fixtures and audit_run."""
from __future__ import annotations

import csv
import json
from decimal import Decimal as D

from desk.contracts.codec import from_dict
from desk.contracts.config import load_config
from desk.contracts.enums import Mode
from desk.contracts.env import RUN_COLUMNS
from desk.contracts.fixture import all_fixture_ids, load_fixture
from desk.contracts.types import OpportunityPlan
from desk.execution.cli import AUDIT_CHECKS, audit_run, replay_fixtures
from desk.execution.engine import run_replay
from desk.execution.outputs import encode_cell, write_replay_outputs


def _read(p):
    with open(p, newline="") as fh:
        return list(csv.reader(fh))


def test_encoding_rules():
    from datetime import date

    from desk.contracts.clock import et
    assert encode_cell(D("8.40")) == "8.4" and encode_cell(True) == "true" and encode_cell(None) == ""
    assert encode_cell(et(date(2025, 10, 27), "15:45")) == "2025-10-27T19:45:00.000000Z"
    assert encode_cell(("A", "B")) == "A|B"


def test_outputs_columns_and_content(tmp_path):
    fx = load_fixture("WF-0")
    r = run_replay(fx.plans, fx.quotes, fx.config, run_id=fx.run_id, mode=Mode.FIXTURE)
    paths = write_replay_outputs(r, tmp_path)
    for name in ("decisions.csv", "journal.csv", "fills.csv", "nav.csv", "event_rows.csv"):
        rows = _read(tmp_path / name)
        assert rows[0] == RUN_COLUMNS[name]
    assert len(_read(paths["journal"])) - 1 == len(r.journal_rows)
    dec = list(csv.DictReader(paths["decisions"].read_text().splitlines()))
    ch = next(x for x in dec if x["account_id"] == "THROUGH:CHALLENGER")
    assert ch["primary_reason"] == "FILLED_CLOSED" and ch["flags"] == "ASK_ABOVE_LIMIT_AT_T0"
    assert ch["nav_complete"] == "true" and ch["realized_pnl_cents"] == "29880" and ch["entry_price"] == "8.3"
    opps = [from_dict(OpportunityPlan, json.loads(x)) for x in paths["opportunities"].read_text().splitlines()]
    assert opps == fx.plans
    types = {json.loads(x)["type"] for x in paths["events_log"].read_text().splitlines()}
    assert {"opportunity.evaluated", "decision.sealed", "order.filled", "order.expired", "account.folded"} <= types
    if "decisions_parquet" in paths:
        import pyarrow.parquet as pq
        t = pq.read_table(paths["decisions_parquet"])
        assert t.column_names == RUN_COLUMNS["decisions.csv"] and t.num_rows == len(r.decisions)


def test_empty_run_writes_valid_files(tmp_path):
    r = run_replay([], load_fixture("WF-0").quotes, load_config(), run_id="empty", mode=Mode.FIXTURE)
    paths = write_replay_outputs(r, tmp_path)
    for name in ("decisions.csv", "journal.csv", "fills.csv", "nav.csv", "event_rows.csv"):
        assert _read(tmp_path / name) == [RUN_COLUMNS[name]]
    assert paths["opportunities"].read_text() == ""
    assert audit_run(tmp_path, list(AUDIT_CHECKS)) == []


def test_replay_fixtures_all_pass(tmp_path):
    out = replay_fixtures(all_fixture_ids(), tmp_path)
    assert [x[0] for x in out] == all_fixture_ids()
    for fid, run_dir, mismatches in out:
        assert mismatches == [], (fid, mismatches)
        assert (run_dir / "journal.csv").exists()
        assert audit_run(run_dir, list(AUDIT_CHECKS)) == []


def test_audit_detects_tampering(tmp_path):
    ((_fid, run_dir, _),) = replay_fixtures(["WF-0"], tmp_path)
    jp = run_dir / "journal.csv"
    rows = list(csv.DictReader(jp.read_text().splitlines()))
    cols = RUN_COLUMNS["journal.csv"]
    # duplicate a fill row and move an entry fill to t0
    fill = next(r for r in rows if r["kind"] == "ENTRY_FILL")
    bad = [dict(r) for r in rows]
    bad.insert(bad.index(fill) + 1, dict(fill))
    for r in bad:
        if r["kind"] == "ENTRY_FILL":
            r["ts"] = "2025-10-27T19:45:00.000000Z"
            break
    with open(jp, "w", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=cols, lineterminator="\n")
        w.writeheader()
        w.writerows(bad)
    fp = run_dir / "fills.csv"
    frows = _read(fp)
    with open(fp, "w", newline="") as fh:
        csv.writer(fh, lineterminator="\n").writerows(frows + [frows[1]])
    problems = audit_run(run_dir, list(AUDIT_CHECKS))
    joined = "\n".join(problems)
    assert "dedup:" in joined and "clock:" in joined and "balances:" in joined and "invariants:" in joined


def test_replay_writes_decision_store_collections(tmp_path):
    from desk.state.stores import open_decision_store
    fx = load_fixture("WF-0")
    docs, journal = open_decision_store(tmp_path / "decision.db")
    r = run_replay(fx.plans, fx.quotes, fx.config, run_id=fx.run_id, mode=Mode.FIXTURE, journal=journal, docs=docs)
    assert len(docs.all("opportunities")) == 1
    assert len(docs.all("broker_events")) == len(r.fills)
    assert len(docs.all("intents")) == 4 + 3          # 4 entry authorizations, 3 exit intents
    docs2, journal2 = open_decision_store(tmp_path / "decision.db")   # restart: idempotent replay
    r2 = run_replay(fx.plans, fx.quotes, fx.config, run_id=fx.run_id, mode=Mode.FIXTURE, journal=journal2,
                    docs=docs2)
    assert r2.journal_hash == r.journal_hash and r2.invariant_failures == []


def test_replay_refuses_to_mix_runs_in_one_unscoped_journal(tmp_path):
    import pytest

    from desk.state.journal import SqliteJournal
    fx = load_fixture("GF-2")
    j = SqliteJournal(tmp_path / "j.db")
    run_replay(fx.plans, fx.quotes, fx.config, run_id="run-a", mode=Mode.FIXTURE, journal=j)
    with pytest.raises(ValueError, match="per-run journal"):
        run_replay(fx.plans, fx.quotes, fx.config, run_id="run-b", mode=Mode.FIXTURE, journal=j)
    rb = run_replay(fx.plans, fx.quotes, fx.config, run_id="run-b", mode=Mode.FIXTURE,
                    journal=SqliteJournal(tmp_path / "j.db", scope="run-b"))
    assert rb.invariant_failures == [] and rb.states["THROUGH:RESEARCH"].cash_cents == 4_997_720
