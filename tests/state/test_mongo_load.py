"""`desk mongo load` offline on mongomock: a finished WF-0 run loaded into the three Atlas databases (22.3, 6.6).

The run is produced the real way (run_replay -> write_replay_outputs -> evaluate_run -> run_stress ->
export_public). Each env var gets its own mongomock client, so a phase writing through the wrong credential
shows up as data in the wrong client. No real cluster is contacted; fake URIs are assembled at runtime.
"""
from __future__ import annotations

import json
import math
import shutil
from datetime import UTC, datetime

import pytest

mongomock = pytest.importorskip("mongomock")

from desk.cli.main import main
from desk.cli.runcard import write_run_card
from desk.contracts.canonical import canonical_json
from desk.contracts.enums import Mode
from desk.contracts.env import RUN_COLUMNS, RUN_FILES
from desk.contracts.fixture import load_fixture
from desk.evaluation.export import PUBLIC_DECISION_COLUMNS, export_public
from desk.evaluation.labels import build_labels
from desk.evaluation.scorecard import evaluate_run
from desk.evaluation.stress import run_stress
from desk.execution.engine import run_replay
from desk.execution.outputs import write_replay_outputs
from desk.state import embed, evidence_index, mongo_load
from desk.state.journal import InMemoryJournal
from desk.state.mongo_load import RAW_QUOTE_COLUMNS, load_run
from desk.state.mongo_store import URI_DECISION, URI_EVAL, URI_VIEWER, MongoJournal, journal_hash


def _fake_uri(user: str, pw: str) -> str:
    # assembled at runtime so no credential-shaped connection string is committed (secret scanners)
    return "mongodb" + "://" + user + ":" + pw + "@" + "127.0.0.1:1/"


SECRETS = {URI_DECISION: _fake_uri("desk_decision_rw", "Dec-Pw-9f3k"),
           URI_EVAL: _fake_uri("desk_eval", "Eval-Pw-77xq")}
FORBIDDEN = ("Dec-Pw-9f3k", "Eval-Pw-77xq", "mongodb" + "://", "127.0.0.1:1", "desk_decision_rw:", "desk_eval:")


# --------------------------------------------------------------------------- the finished WF-0 run
@pytest.fixture(scope="module")
def wf0_run(tmp_path_factory):
    fx = load_fixture("WF-0")
    engine_journal = InMemoryJournal()
    mode = Mode(fx.raw.get("mode", "FIXTURE"))
    result = run_replay(fx.plans, fx.quotes, fx.config, run_id=fx.run_id, mode=mode, journal=engine_journal,
                        events=fx.events)
    runs = tmp_path_factory.mktemp("runs")
    run_dir = runs / fx.run_id
    write_replay_outputs(result, run_dir)
    write_run_card(run_dir, run_id=fx.run_id, mode=mode, cfg=fx.config, adapters={}, provider_costs={},
                   model_artifact_ids={}, sponsors=None, notes="mongo load test")
    labels = build_labels(fx.plans, fx.quotes, fx.bars, fx.config, events=fx.events,
                          actual_releases=fx.actual_releases)
    evaluate_run(run_dir, fx.config, labels=labels, forecasts=fx.move_forecasts, events=fx.events)
    run_stress(fx.plans, fx.quotes, fx.config, run_dir, labels=labels, forecasts=fx.move_forecasts,
               events=fx.events)
    (run_dir / "outcome").mkdir()
    (run_dir / "outcome" / "labels.jsonl").write_text("".join(canonical_json(lab) + "\n" for lab in labels),
                                                      encoding="utf-8")
    export_public(run_dir, run_dir / "public")
    return {"fx": fx, "run_dir": run_dir, "runs": runs, "engine_journal": engine_journal, "labels": labels}


@pytest.fixture
def env(monkeypatch):
    for k, v in SECRETS.items():
        monkeypatch.setenv(k, v)
    monkeypatch.delenv(URI_VIEWER, raising=False)
    return monkeypatch


@pytest.fixture
def clients():
    return {URI_DECISION: mongomock.MongoClient(), URI_EVAL: mongomock.MongoClient()}


def _csv_rows(path):
    import csv
    with open(path, newline="", encoding="utf-8") as fh:
        return list(csv.DictReader(fh))


def _no_secret(text: str) -> None:
    leaked = [f for f in FORBIDDEN if f in text]
    assert not leaked, f"output leaked {leaked}"


# --------------------------------------------------------------------------- decision phase
def test_load_folds_match_journal_csv_and_engine_payloads(wf0_run, env, clients):
    rd, fx = wf0_run["run_dir"], wf0_run["fx"]
    res = load_run(rd, fx.config, clients=clients)
    assert res["ok"] and res["ran"], res["rows"]
    assert res["run_id"] == fx.run_id and res["scope"] == fx.run_id

    rows = _csv_rows(rd / RUN_FILES["journal"])
    final: dict[str, dict] = {}
    for r in rows:
        if int(r["seq"]) >= int(final.get(r["account_id"], {"seq": 0})["seq"]):
            final[r["account_id"]] = r
    assert final, "WF-0 journal.csv is empty"
    fold = res["phases"]["decision"]["fold"]
    assert set(fold) == set(final)
    # independent re-read through a fresh scoped MongoJournal (restart): same cash as journal.csv, to the cent
    mj = MongoJournal(URI_DECISION, "desk_decision", scope=fx.run_id, client=clients[URI_DECISION])
    for acct, r in final.items():
        st = mj.fold(acct)
        assert st.cash_cents == int(r["cash_after_cents"]) == fold[acct]["mongo_cash_cents"], acct
        assert st.reserved_cents == int(r["reserved_after_cents"]), acct
        assert fold[acct]["match"] is True
    # the stored events are byte-identical to what the replay engine journaled (legs restored from the plan)
    accts = sorted(final)
    assert journal_hash(mj, accts) == journal_hash(wf0_run["engine_journal"], accts)

    ddb = clients[URI_DECISION]["desk_decision"]
    n_plans = sum(1 for ln in (rd / RUN_FILES["opportunities"]).read_text().splitlines() if ln.strip())
    assert ddb["runs"].count_documents({}) == 1
    assert ddb["opportunities"].count_documents({}) == n_plans > 0
    assert ddb["snapshots"].count_documents({}) >= 1
    assert ddb["decisions"].count_documents({}) == len(_csv_rows(rd / RUN_FILES["decisions"])) > 0
    assert ddb["broker_events"].count_documents({}) == len(_csv_rows(rd / RUN_FILES["fills"]))
    assert ddb["journal"].count_documents({"scope": fx.run_id}) == len(rows)


def test_each_phase_writes_only_through_its_own_credential(wf0_run, env, clients):
    res = load_run(wf0_run["run_dir"], wf0_run["fx"].config, clients=clients)
    assert res["ok"], res["rows"]
    dec_dbs = set(clients[URI_DECISION].list_database_names())
    eval_dbs = set(clients[URI_EVAL].list_database_names())
    assert dec_dbs == {"desk_decision"}
    assert eval_dbs == {"desk_outcome", "desk_public"}
    odb = clients[URI_EVAL]["desk_outcome"]
    run_id = wf0_run["fx"].run_id
    assert {d["_id"] for d in odb["evaluations"].find({}, {"_id": 1})} == {f"{run_id}|scorecard", f"{run_id}|stress"}
    assert odb["labels"].count_documents({}) == len(wf0_run["labels"]) > 0
    assert "labels" not in clients[URI_DECISION]["desk_decision"].list_collection_names()


def test_reload_is_idempotent_and_paces_only_new_appends(wf0_run, env, clients):
    rd, cfg = wf0_run["run_dir"], wf0_run["fx"].config
    slept: list[float] = []
    first = load_run(rd, cfg, clients=clients, pace_s=0.01, sleep=slept.append)
    n = first["phases"]["decision"]["journal"]["events"]
    assert first["phases"]["decision"]["journal"]["appended"] == n > 0
    assert slept == [0.01] * n
    before = {name: clients[URI_DECISION]["desk_decision"][name].count_documents({})
              for name in clients[URI_DECISION]["desk_decision"].list_collection_names()}

    slept.clear()
    second = load_run(rd, cfg, clients=clients, pace_s=0.01, sleep=slept.append)
    assert second["ok"], second["rows"]
    dj = second["phases"]["decision"]["journal"]
    assert dj["appended"] == 0 and dj["duplicate"] == n and slept == []
    for ph in ("decision", "evaluator", "public"):
        for k, v in second["phases"][ph].items():
            if isinstance(v, dict) and "written" in v:
                assert v["written"] == 0 and v["conflicts"] == 0, (ph, k, v)
    after = {name: clients[URI_DECISION]["desk_decision"][name].count_documents({}) for name in before}
    assert after == before
    assert all(f["match"] for f in second["phases"]["decision"]["fold"].values())


# --------------------------------------------------------------------------- skipping and output hygiene
def test_phases_skip_cleanly_when_their_env_var_is_unset(wf0_run, env, clients):
    env.delenv(URI_EVAL)
    res = load_run(wf0_run["run_dir"], wf0_run["fx"].config, clients=clients)
    assert res["phases"]["decision"]["status"] == "PASS"
    for ph in ("evaluator", "public"):
        assert res["phases"][ph] == {"status": "SKIP", "note": f"{URI_EVAL} not set"}
    assert clients[URI_EVAL].list_database_names() == []
    assert res["ok"]

    env.delenv(URI_DECISION)
    env.setenv(URI_EVAL, SECRETS[URI_EVAL])
    res = load_run(wf0_run["run_dir"], wf0_run["fx"].config, clients={URI_EVAL: clients[URI_EVAL]})
    assert res["phases"]["decision"] == {"status": "SKIP", "note": f"{URI_DECISION} not set"}
    assert res["phases"]["evaluator"]["status"] == res["phases"]["public"]["status"] == "PASS"

    env.delenv(URI_EVAL)
    res = load_run(wf0_run["run_dir"], wf0_run["fx"].config, clients=clients)
    assert res["ran"] is False and res["ok"] is False


def test_phases_flag_and_missing_evaluator_files(wf0_run, env, clients, tmp_path):
    rd = tmp_path / "bare"
    shutil.copytree(wf0_run["run_dir"], rd)
    for name in ("scorecard.json", "stress.json"):
        (rd / name).unlink()
    shutil.rmtree(rd / "outcome")
    shutil.rmtree(rd / "public")
    res = load_run(rd, wf0_run["fx"].config, clients=clients, phases=["evaluator", "public"])
    assert res["phases"]["decision"]["status"] == "SKIP"
    assert res["phases"]["evaluator"]["status"] == "SKIP" and res["phases"]["public"]["status"] == "SKIP"
    notes = " ".join(r["note"] for r in res["rows"])
    assert "scorecard.json absent" in notes and "desk export --run" in notes
    with pytest.raises(ValueError):
        load_run(rd, wf0_run["fx"].config, clients=clients, phases=["outcome"])


def test_cli_prints_table_without_any_uri(wf0_run, env, clients, monkeypatch, capsys, tmp_path):
    monkeypatch.setattr(mongo_load, "get_client", lambda name, **kw: clients[name])
    code = main(["mongo", "load", "--run", str(wf0_run["run_dir"]), "--runs-dir", str(tmp_path / "runs")])
    out = capsys.readouterr()
    text = out.out + out.err
    assert code == 0, text
    assert "fold-check" in text and "RESULT: PASS" in text and "PHASE" in text
    _no_secret(text)


def test_cli_redacts_driver_errors_that_carry_the_uri(wf0_run, env, clients, monkeypatch, capsys, tmp_path):
    class _Boom:
        def __getitem__(self, name):
            raise RuntimeError(f"authentication failed for {SECRETS[URI_EVAL]} (user desk_eval, Eval-Pw-77xq)")

    monkeypatch.setattr(mongo_load, "get_client",
                        lambda name, **kw: _Boom() if name == URI_EVAL else clients[name])
    code = main(["mongo", "load", "--run", str(wf0_run["run_dir"]), "--runs-dir", str(tmp_path / "runs")])
    out = capsys.readouterr()
    text = out.out + out.err
    assert code == 1 and "FAIL" in text and "RuntimeError" in text
    _no_secret(text)


def test_cli_without_env_exits_2_and_names_variables(wf0_run, monkeypatch, capsys, tmp_path):
    for k in (*SECRETS, URI_VIEWER):
        monkeypatch.delenv(k, raising=False)
    assert main(["mongo", "load", "--run", str(wf0_run["run_dir"]), "--runs-dir", str(tmp_path / "r")]) == 2
    text = capsys.readouterr().out
    assert f"{URI_DECISION} not set" in text and f"{URI_EVAL} not set" in text
    assert main(["mongo", "check", "--no-q45", "--no-q46", "--runs-dir", str(tmp_path / "r")]) == 2
    assert "not set" in capsys.readouterr().out


# --------------------------------------------------------------------------- public phase (6.6)
def test_public_phase_writes_derived_rows_only(wf0_run, env, clients):
    res = load_run(wf0_run["run_dir"], wf0_run["fx"].config, clients=clients, phases=["public"])
    assert res["phases"]["public"]["status"] == "PASS", res["rows"]
    pdb = clients[URI_EVAL]["desk_public"]
    raw_cols = (set(RUN_COLUMNS["journal.csv"]) | set(RUN_COLUMNS["fills.csv"]) | set(RUN_COLUMNS["nav.csv"])
                | set(RUN_COLUMNS["decisions.csv"])) - set(PUBLIC_DECISION_COLUMNS)
    n = 0
    for name in pdb.list_collection_names():
        for d in pdb[name].find({}):
            body = json.loads(d["json"])
            keys = set(body)
            assert not keys & RAW_QUOTE_COLUMNS, (name, keys & RAW_QUOTE_COLUMNS)
            if name == "public_decisions":
                assert keys <= set(PUBLIC_DECISION_COLUMNS) | {"run_id"}, keys - set(PUBLIC_DECISION_COLUMNS)
                assert not keys & raw_cols
                n += 1
            assert body.get("rights_class"), name
    assert n == len(_csv_rows(wf0_run["run_dir"] / "public" / "public_decisions.csv")) > 0
    assert "public_summaries" in pdb.list_collection_names()


def test_public_phase_refuses_an_export_with_raw_quote_columns(wf0_run, env, clients, tmp_path):
    pub = tmp_path / "pub"
    shutil.copytree(wf0_run["run_dir"] / "public", pub)
    rows = _csv_rows(pub / "public_decisions.csv")
    import csv
    with open(pub / "public_decisions.csv", "w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, [*rows[0].keys(), "entry_price"])
        w.writeheader()
        for r in rows:
            w.writerow({**r, "entry_price": "1.23"})
    res = load_run(wf0_run["run_dir"], wf0_run["fx"].config, clients=clients, phases=["public"], public_dir=pub)
    assert res["phases"]["public"]["status"] == "FAIL" and not res["ok"]
    assert "entry_price" in " ".join(r["note"] for r in res["rows"])
    assert "desk_public" not in clients[URI_EVAL].list_database_names()


# --------------------------------------------------------------------------- demo embedding + evidence index
def test_demo_embedding_is_deterministic_normalized_and_sized():
    a = embed.embed_text("Revenue grew 12% and guidance was raised", 256)
    assert a == embed.embed_text("Revenue grew 12% and guidance was raised", 256)
    assert len(a) == 256 and math.isclose(sum(x * x for x in a), 1.0, rel_tol=1e-9)
    assert len(embed.embed_text("x y z", dims=64)) == 64
    b = embed.embed_text("Inventory write-down and a lowered outlook", 256)
    sim = sum(x * y for x, y in zip(a, b))
    assert sim < sum(x * y for x, y in zip(a, embed.embed_text("revenue grew and guidance raised", 256)))
    assert not any(embed.embed_text("!!! ---", 32))
    with pytest.raises(ValueError):
        embed.embed_text("x", 0)


def test_chunking_keeps_offsets_and_size():
    text = " ".join(f"word{i}" for i in range(600))
    chunks = embed.chunk_text(text, 800)
    assert len(chunks) > 1
    for s, e, piece in chunks:
        assert text[s:e] == piece and 0 < len(piece) <= 800
    assert chunks[0][0] == 0 and chunks[-1][1] == len(text)


CUT = datetime(2025, 10, 27, 22, 0, tzinfo=UTC)
EARLY = "2025-10-27T20:05:11Z"       # 8-K accepted before the decision cutoff
LATE = "2025-10-28T12:30:00Z"        # accepted after it


def _filing(root, issuer, acc, when, body):
    d = root / issuer / acc
    d.mkdir(parents=True)
    (d / "_meta.json").write_text(json.dumps({"accession": acc, "acceptance_datetime": when, "items": "2.02"}))
    paras = "".join(f"<p>{body} paragraph {i} with revenue guidance and margin commentary.</p>" for i in range(30))
    (d / "ex99-1.htm").write_text(f"<html><head><style>x{{}}</style></head><body>{paras}</body></html>")
    return d


@pytest.fixture
def evidence_dir(tmp_path):
    root = tmp_path / "edgar"
    _filing(root, "WFZ", "0000000000-25-000001", EARLY, "WFZ third quarter results")
    _filing(root, "WFZ", "0000000000-25-000002", LATE, "WFZ restated results")
    _filing(root, "NXPI", "0000000000-25-000003", EARLY, "NXPI third quarter results")
    naive = root / "WFZ" / "0000000000-25-000004"
    naive.mkdir()
    (naive / "_meta.json").write_text(json.dumps({"accession": "x", "acceptance_datetime": "2025-10-27T16:05:11"}))
    (naive / "ex99-1.txt").write_text("no timezone on this one")
    (root / "WFZ" / "orphan.txt").write_text("no meta")
    return root


def test_evidence_index_writes_point_in_time_chunks(evidence_dir, env, clients, monkeypatch):
    calls = []
    monkeypatch.setattr(evidence_index, "ensure_evidence_index",
                        lambda db, dims, **kw: calls.append(dims) or evidence_index.VECTOR_INDEX)
    res = mongo_load.index_evidence_dir(evidence_dir, None, dims=128, clients=clients)
    assert res["ok"] and res["documents"] == 3 and res["chunks"] > 3 and calls == [128]
    notes = " ".join(r["note"] for r in res["rows"])
    assert "no timezone" in notes and "no sibling _meta.json" in notes
    assert clients[URI_EVAL].list_database_names() == []       # decision credential only
    coll = clients[URI_DECISION]["desk_decision"][evidence_index.EVIDENCE_COLLECTION]
    docs, _ = embed.load_documents(evidence_dir)
    texts = {d["source_version_id"]: d["text"] for d in docs}
    for c in coll.find({}):
        assert texts[c["source_version_id"]][c["span_start"]:c["span_end"]] == c["text"]
        assert len(c["text"]) <= embed.CHUNK_CHARS and len(c["embedding"]) == 128
        assert c["availability_basis"] == embed.EDGAR_BASIS and c["embedding_model"].endswith("-d128")
        when = EARLY if c["source_version_id"].split(":")[1] != "0000000000-25-000002" else LATE
        assert c["available_at_ns"] == evidence_index.cutoff_ns(datetime.fromisoformat(when))
        assert "<p>" not in c["text"] and "x{}" not in c["text"]
    again = mongo_load.index_evidence_dir(evidence_dir, None, dims=128, clients=clients)
    assert again["written"] == 0 and again["unchanged"] == res["chunks"]


def test_index_without_vector_search_is_a_warning_not_a_failure(evidence_dir, env, clients):
    res = mongo_load.index_evidence_dir(evidence_dir, None, dims=64, clients=clients)   # mongomock: no search API
    assert res["ok"] and res["index_status"] == "WARN" and res["chunks"] > 0


class _ServerIgnoringPrefilter:
    """A collection whose $vectorSearch 'returns' every stored chunk (as if the pre-filter were dropped)."""

    def __init__(self, coll):
        self.coll, self.seen = coll, []

    def aggregate(self, pipeline):
        self.seen.append(pipeline)
        return iter(list(self.coll.find({}, {"embedding": 0})))


def test_search_over_indexed_chunks_returns_only_available_at_or_before_cutoff(evidence_dir, env, clients):
    mongo_load.index_evidence_dir(evidence_dir, None, dims=256, clients=clients)
    ddb = clients[URI_DECISION]["desk_decision"]
    coll = ddb[evidence_index.EVIDENCE_COLLECTION]
    cut_ns = evidence_index.cutoff_ns(CUT)
    assert coll.count_documents({"available_at_ns": {"$gt": cut_ns}}) > 0          # leaks exist to be removed
    qv = embed.embed_text("third quarter revenue guidance", 256)

    pipe = evidence_index.build_vector_pipeline(qv, ["WFZ"], CUT, k=8, num_candidates=100)
    merged = {k: v for c in pipe[0]["$vectorSearch"]["filter"]["$and"] for k, v in c.items()}
    assert merged["available_at_ns"] == {"$lte": cut_ns} and merged["issuer"] == {"$in": ["WFZ"]}
    assert pipe[1]["$match"] == {"available_at_ns": {"$lte": cut_ns}, "issuer": {"$in": ["WFZ"]}}
    assert len(pipe[0]["$vectorSearch"]["queryVector"]) == 256

    fake = _ServerIgnoringPrefilter(coll)
    rows = evidence_index.search_evidence({evidence_index.EVIDENCE_COLLECTION: fake}, qv, ["WFZ"], CUT, k=8)
    assert rows and all(r["issuer"] == "WFZ" and int(r["available_at_ns"]) <= cut_ns for r in rows)
    assert fake.seen and fake.seen[0][1]["$match"]["available_at_ns"] == {"$lte": cut_ns}

    lex = evidence_index.search_evidence_lexical(ddb, "third quarter revenue", ["WFZ"], CUT, k=50)
    assert lex and all(int(r["available_at_ns"]) <= cut_ns and r["issuer"] == "WFZ" for r in lex)
    assert not any("restated" in r["text"] for r in lex)


def test_cli_evidence_only_needs_no_run(evidence_dir, env, clients, monkeypatch, capsys, tmp_path):
    monkeypatch.setattr(mongo_load, "get_client", lambda name, **kw: clients[name])
    code = main(["mongo", "load", "--evidence", str(evidence_dir), "--dims", "64",
                 "--runs-dir", str(tmp_path / "empty-runs")])
    out = capsys.readouterr()
    text = out.out + out.err
    assert code == 0, text
    assert "chunks" in text and "RESULT: PASS" in text and "fold-check" not in text
    _no_secret(text)
