"""MongoDB Atlas qualification (A7, sections 22.3, 22.11: Q37, Q45, Q46).

    uv run python -m desk.state.mongo_check [--no-q45] [--no-q46] [--index-timeout 240]

Reads MONGODB_URI_DECISION / MONGODB_URI_EVAL / MONGODB_URI_VIEWER from the environment. Output names the
variables only; every error message is redacted of URI, host, user and password text before it is printed.

Checks (one row each, PASS / FAIL / SKIP / WARN; exit 1 on any FAIL, 2 if nothing could run):
- PING-*: ping with each configured URI.
- Q37-CONTRACT: the tests/state contract scenarios against MongoDocStore / MongoJournal (scoped).
- Q37-REPLAY: every fixture replayed into InMemoryJournal, SqliteJournal and a fresh scoped MongoJournal;
  identical engine journal hashes, identical stored events (canonical JSON), identical folded states, and a
  restart (new MongoJournal instance) that re-reads the same journal and answers DUPLICATE to every re-append.
- Q37-AUTHZ: desk_decision_rw reading desk_outcome.labels is refused (OperationFailure code 13, or AtlasError 8000 'not allowed to do action' on shared tiers).
- Q46-INSERT: desk_viewer inserting into desk_public is refused (code 13).
- Q46-STREAM (P1, WARN only): the viewer change stream sees journal appends made by the decision user.
- Q45: on a temporary collection: vector index, one chunk 1 s before and one 1 s after the cutoff, only the
  earlier returned; mutant index without available_at_ns fails the startup check; post-filter alone still
  removes the later chunk. SKIP with a note if the cluster has no Vector Search.

Cleanup touches only what this run created: journal documents of its own scopes (all prefixed with the
qualification run id), temporary collections whose names carry the run id and that did not exist before.
"""
from __future__ import annotations

import argparse
import contextlib
import os
import re
import sys
import tempfile
import threading
import time
import uuid
from collections.abc import Callable
from dataclasses import replace
from datetime import UTC, date, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

from desk.contracts.canonical import canonical_json
from desk.state.mongo_store import (
    DEFAULT_DECISION_DB,
    DEFAULT_OUTCOME_DB,
    DEFAULT_POOL,
    DEFAULT_PUBLIC_DB,
    URI_DECISION,
    URI_VARS,
    URI_VIEWER,
    MongoDocStore,
    MongoJournal,
    journal_hash,
)

UNAUTHORIZED = 13
ATLAS_ERROR = 8000  # shared/free tiers report authorization refusals as AtlasError 8000


# --------------------------------------------------------------------------- redaction
_URI_RE = re.compile(r"mongodb(?:\+srv)?://\S+", re.IGNORECASE)


def _secret_fragments() -> list[str]:
    """URI values plus their user, password and host parts (longest first), from the env vars by name."""
    frags: set[str] = set()
    for name in URI_VARS:
        uri = os.environ.get(name)
        if not uri:
            continue
        frags.add(uri)
        m = re.match(r"^[a-z+]+://(?:([^:@/]*)(?::([^@/]*))?@)?([^/?]*)", uri, re.IGNORECASE)
        if m:
            user, pw, hosts = m.group(1), m.group(2), m.group(3)
            for part in (user, pw):
                if part:
                    frags.add(part)
                    from urllib.parse import unquote
                    frags.add(unquote(part))
            for h in (hosts or "").split(","):
                if h:
                    frags.add(h)
                    frags.add(h.split(":")[0])
                    labels = h.split(":")[0].split(".")
                    if len(labels) > 2 and not all(x.isdigit() for x in labels):
                        frags.add(".".join(labels[1:]))    # cluster domain (srv records expand to shards)
    return sorted((f for f in frags if len(f) >= 3), key=len, reverse=True)


def redact(text: str) -> str:
    out = _URI_RE.sub("<uri>", str(text))
    for f in _secret_fragments():
        out = out.replace(f, "<redacted>")
    return out


def describe_error(e: BaseException) -> str:
    code = getattr(e, "code", None)
    details = getattr(e, "details", None) or {}
    name = details.get("codeName") if isinstance(details, dict) else None
    msg = redact(str(e).splitlines()[0] if str(e) else "")[:160]
    bits = [type(e).__name__] + ([f"code={code}"] if code is not None else []) + ([name] if name else [])
    return " ".join(bits) + (f": {msg}" if msg else "")


# --------------------------------------------------------------------------- contract scenarios (tests/state)
def _contract_events(prefix: str, account: str = "THROUGH:CHALLENGER") -> list:
    from desk.contracts.clock import et
    from desk.contracts.enums import JournalKind
    from desk.contracts.types import JournalEvent
    S, N, pk = date(2025, 10, 27), date(2025, 10, 28), "WFZ-2025Q3|THROUGH"

    def ev(eid, kind, hhmm="15:45", session=S, **kw):
        return JournalEvent(event_id=f"{prefix}{eid}", run_id="r", account_id=kw.pop("account_id", account),
                            ts=et(session, hhmm), kind=kind, **kw)
    return [
        ev("open", JournalKind.OPEN_ACCOUNT, "00:00", cash_delta_cents=5_000_000),
        ev("res", JournalKind.RESERVE, reserved_delta_cents=333_360, position_key=pk, quantity=4),
        ev("fill", JournalKind.ENTRY_FILL, "15:47", cash_delta_cents=-332_560, reserved_delta_cents=-332_560,
           position_key=pk, quantity=4, price=Decimal("8.30"), fee_cents=560, issuer="WFZ"),
        ev("rel", JournalKind.RELEASE, "15:47", reserved_delta_cents=-800, position_key=pk),
        ev("xres", JournalKind.EXIT_RESERVE, "10:00", N, position_key=pk, quantity=4),
        ev("x1", JournalKind.EXIT_FILL, "10:01", N, cash_delta_cents=272_580, position_key=pk, quantity=3,
           price=Decimal("9.10"), fee_cents=420),
        ev("x2", JournalKind.EXIT_FILL, "10:02", N, cash_delta_cents=89_860, position_key=pk, quantity=1,
           price=Decimal("9.00"), fee_cents=140),
    ]


def run_contract_scenarios(docs: MongoDocStore, journal_factory: Callable[[str], Any], *, prefix: str,
                           coll_prefix: str) -> list[str]:
    """The tests/state contract scenarios; returns failure descriptions ([] = pass).

    `journal_factory(scope)` returns a new journal instance on the same store (new instance = restart).
    Collections used: f"{coll_prefix}snapshots", f"{coll_prefix}runs". Event ids carry `prefix`.
    """
    from desk.contracts.enums import JournalKind
    from desk.state.docstore import ConflictError
    from desk.state.journal import JournalConflict
    fails: list[str] = []

    def check(cond: bool, what: str) -> None:
        if not cond:
            fails.append(what)

    snaps, runs = f"{coll_prefix}snapshots", f"{coll_prefix}runs"
    # docstore: idempotent + immutable
    check(docs.put(snaps, "s1", {"a": 1, "b": "x"}) is True, "docstore first put returns True")
    check(docs.put(snaps, "s1", {"b": "x", "a": 1}) is False, "docstore same canonical content is a no-op")
    try:
        docs.put(snaps, "s1", {"a": 2})
        fails.append("docstore immutable conflict not raised")
    except ConflictError:
        pass
    check(docs.get(snaps, "s1") == {"a": 1, "b": "x"}, "docstore get after conflict")
    check(docs.get(snaps, "missing") is None, "docstore get missing")
    # docstore: mutable, find, all
    docs.put(runs, "r1", {"run_id": "r1", "mode": "FIXTURE"}, immutable=False)
    check(docs.put(runs, "r1", {"run_id": "r1", "mode": "HISTORICAL"}, immutable=False) is True, "mutable put")
    docs.put(runs, "r2", {"run_id": "r2", "mode": "FIXTURE"}, immutable=False)
    check([d["run_id"] for d in docs.all(runs)] == ["r1", "r2"], "docstore all() ordered by key")
    check(docs.find(runs, mode="FIXTURE") == [{"run_id": "r2", "mode": "FIXTURE"}], "docstore find")
    check(docs.put(snaps, "k", {"x": Decimal("1.50")}) is True, "docstore Decimal put")
    docs2 = MongoDocStore(docs.uri_env, docs.db_name, client=docs._client)       # restart
    check(docs2.get(snaps, "k") == {"x": "1.5"}, "docstore restart get")
    try:
        docs2.put(snaps, "k", {"x": "2"})
        fails.append("docstore conflict after restart not raised")
    except ConflictError:
        pass

    A = "THROUGH:CHALLENGER"
    # journal: seq per account from 1
    j = journal_factory("seq")
    base = _contract_events(f"{prefix}seq-")[0]
    r1 = j.append(base)
    r2 = j.append(replace(base, event_id=f"{prefix}seq-b1", account_id="THROUGH:CASH"))
    r3 = j.append(replace(base, event_id=f"{prefix}seq-a2", kind=JournalKind.RESERVE, cash_delta_cents=0,
                          reserved_delta_cents=10))
    check((r1.seq, r2.seq, r3.seq) == (1, 1, 2), "journal seq per account starts at 1")
    check({r1.status, r2.status, r3.status} == {"APPENDED"}, "journal APPENDED status")
    check(j.accounts() == sorted([A, "THROUGH:CASH"]), "journal accounts()")
    # journal: duplicate, then conflict halts (persisted)
    j = journal_factory("dup")
    e = _contract_events(f"{prefix}dup-")[0]
    j.append(e)
    dup = j.append(e)
    check(dup.status == "DUPLICATE" and dup.seq == 1, "journal duplicate is a no-op")
    try:
        j.append(replace(e, cash_delta_cents=200))
        fails.append("journal conflict not raised")
    except JournalConflict:
        pass
    check(j.fold(A).halted is True and j.fold(A).cash_cents == 5_000_000, "journal conflict halts account")
    try:
        j.append(replace(e, event_id=f"{prefix}dup-other"))
        fails.append("append to halted account accepted")
    except JournalConflict:
        pass
    check(journal_factory("dup").is_halted(A), "journal halt persists across restart")
    # journal: Q04 duplicate broker event then restart applied once
    j = journal_factory("q04")
    events = _contract_events(f"{prefix}q04-")
    for x in events:
        j.append(x)
    check(j.append(events[2]).status == "DUPLICATE", "Q04 duplicate fill")
    before = j.fold(A)
    j2 = journal_factory("q04")
    check(j2.append(events[2]).status == "DUPLICATE", "Q04 duplicate after restart")
    after = j2.fold(A)
    check(canonical_json(before) == canonical_json(after), "Q04 fold identical after restart")
    check(after.cash_cents == 5_029_880 and after.realized_pnl_cents == 29_880, "Q04 WF-0 challenger fold")
    check(j2.events(A) == events, "journal decode round-trip exact")
    # journal: scope isolation
    ja, jb = journal_factory("scope-1"), journal_factory("scope-2")
    ja.append(replace(base, event_id=f"{prefix}sc-o1", cash_delta_cents=100))
    rb = jb.append(replace(base, event_id=f"{prefix}sc-o2", cash_delta_cents=200))
    check(rb.seq == 1, "scoped seq restarts at 1")
    check(ja.fold(A).cash_cents == 100 and jb.fold(A).cash_cents == 200, "scope isolates folds")
    check(ja.accounts() == [A], "scoped accounts()")
    return fails


# --------------------------------------------------------------------------- Q37 replay
def replay_compare(mongo_journal_factory: Callable[[str], Any], *, qual_id: str,
                   fixture_ids: list[str] | None = None) -> tuple[list[str], dict]:
    """Replay each fixture into InMemory, SQLite and Mongo journals; return (failures, per-fixture hashes)."""
    from desk.contracts.enums import Mode
    from desk.contracts.fixture import all_fixture_ids, load_fixture
    from desk.execution.engine import run_replay
    from desk.state.journal import InMemoryJournal, SqliteJournal
    fails: list[str] = []
    hashes: dict[str, str] = {}
    tmp = tempfile.mkdtemp(prefix="mongo-q37-")
    for fid in fixture_ids or all_fixture_ids():
        fx = load_fixture(fid)
        run_id = f"{fx.run_id}~{qual_id}"     # event ids embed run_id: unique per qualification run
        mem, sql = InMemoryJournal(), SqliteJournal(Path(tmp) / f"{fid}.db")
        mj = mongo_journal_factory(fid)

        def go(j, fx=fx, run_id=run_id):
            return run_replay(list(fx.plans), fx.quotes, fx.config, run_id=run_id, mode=Mode.FIXTURE, journal=j,
                              events=fx.events)
        r_mem, r_sql, r_mg = go(mem), go(sql), go(mj)
        if not r_mem.journal_hash == r_sql.journal_hash == r_mg.journal_hash:
            fails.append(f"{fid}: engine journal_hash differs (memory/sqlite/mongo)")
        accts = mem.accounts()
        if not accts == sql.accounts() == mj.accounts():
            fails.append(f"{fid}: accounts differ")
        h_mem, h_sql, h_mg = journal_hash(mem, accts), journal_hash(sql, accts), journal_hash(mj, accts)
        if not h_mem == h_sql == h_mg:
            fails.append(f"{fid}: stored journal hash differs (memory/sqlite/mongo)")
        for a in accts:
            if not canonical_json(mem.fold(a)) == canonical_json(sql.fold(a)) == canonical_json(mj.fold(a)):
                fails.append(f"{fid}: folded state differs for {a}")
        if list(r_mg.halted_accounts or []) != list(r_mem.halted_accounts or []):
            fails.append(f"{fid}: halted accounts differ after mongo replay")
        mj2 = mongo_journal_factory(fid)                     # restart: new instance, same scope
        if journal_hash(mj2, accts) != h_mem:
            fails.append(f"{fid}: journal differs after restart")
        for a in accts:
            for e in mem.events(a):
                if mj2.append(e).status != "DUPLICATE":
                    fails.append(f"{fid}: re-append after restart not DUPLICATE ({a})")
                    break
        hashes[fid] = h_mg
    return fails, hashes


# --------------------------------------------------------------------------- qualification
def _row(rows: list, rid: str, status: str, note: str = "") -> None:
    rows.append({"id": rid, "status": status, "note": redact(note)})


def _client(name: str, pool: int, timeout_ms: int) -> Any:
    from pymongo import MongoClient
    return MongoClient(os.environ[name], maxPoolSize=pool, serverSelectionTimeoutMS=int(timeout_ms),
                       connectTimeoutMS=int(timeout_ms), tz_aware=True, appname="financehack-earnings-desk-qualify")


def _is_unauthorized(e: BaseException) -> bool:
    from pymongo.errors import OperationFailure
    if not isinstance(e, OperationFailure):
        return False
    code = getattr(e, "code", None)
    if code == UNAUTHORIZED:
        return True
    return code == ATLAS_ERROR and "not allowed to do action" in str(e)


def qualify(cfg: Any = None, *, clients: dict[str, Any] | None = None, run_q45: bool = True,
            run_q46: bool = True, index_timeout_s: float = 240.0, server_timeout_ms: int = 15_000) -> dict:
    """Run the Atlas qualification; returns {"qual_run_id", "rows": [...], "ok", "ran"} (no URIs inside).

    `clients` maps env-var name -> client (tests inject mongomock or fakes); otherwise one client is created per
    configured variable.
    """
    from pymongo.errors import PyMongoError
    get = (lambda k, d: cfg.get(f"sponsors.mongodb.{k}", d)) if cfg is not None else (lambda k, d: d)
    dec_db, out_db, pub_db = get("decision_db", DEFAULT_DECISION_DB), get("outcome_db", DEFAULT_OUTCOME_DB), \
        get("public_db", DEFAULT_PUBLIC_DB)
    pool = int(get("max_pool_size", DEFAULT_POOL))
    qid = f"qual-{time.strftime('%Y%m%dT%H%M%S', time.gmtime())}-{uuid.uuid4().hex[:8]}"
    cprefix = f"qual_{qid.replace('-', '_')}_"
    rows: list[dict] = []
    owned = clients is None
    cl: dict[str, Any] = dict(clients or {})
    if owned:
        for name in URI_VARS:
            if os.environ.get(name):
                cl[name] = _client(name, pool, server_timeout_ms)
    scopes: list[str] = []
    created: list[tuple[Any, str]] = []          # (database, collection) created by this run
    probes: list[tuple[Any, str, str]] = []      # (database, collection, _id) inserted by this run

    def new_collection(db: Any, name: str) -> str:
        if name in db.list_collection_names():
            raise RuntimeError(f"temporary collection {name} already exists; refusing to touch it")
        created.append((db, name))
        return name

    def scoped(client: Any, suffix: str) -> MongoJournal:
        s = f"{qid}/{suffix}"
        if s not in scopes:
            scopes.append(s)
        return MongoJournal(URI_DECISION, dec_db, scope=s, client=client)

    try:
        # ---------------------------------------------------------------- pings
        alive: dict[str, bool] = {}
        for name in URI_VARS:
            if name not in cl:
                _row(rows, f"PING {name}", "SKIP", f"{name} not set")
                continue
            try:
                cl[name].admin.command("ping")
                alive[name] = True
                _row(rows, f"PING {name}", "PASS")
            except PyMongoError as e:
                alive[name] = False
                _row(rows, f"PING {name}", "FAIL", describe_error(e))
        dec = cl.get(URI_DECISION) if alive.get(URI_DECISION) else None

        # ---------------------------------------------------------------- Q37
        if dec is None:
            _row(rows, "Q37-CONTRACT", "SKIP", f"{URI_DECISION} unavailable")
            _row(rows, "Q37-REPLAY", "SKIP", f"{URI_DECISION} unavailable")
        else:
            try:
                ddb = dec[dec_db]
                new_collection(ddb, f"{cprefix}snapshots")
                new_collection(ddb, f"{cprefix}runs")
                docs = MongoDocStore(URI_DECISION, dec_db, client=dec)
                f = run_contract_scenarios(docs, lambda s: scoped(dec, f"contract/{s}"), prefix=f"{qid}:",
                                           coll_prefix=cprefix)
                _row(rows, "Q37-CONTRACT", "FAIL" if f else "PASS", "; ".join(f[:5]))
            except Exception as e:  # noqa: BLE001
                _row(rows, "Q37-CONTRACT", "FAIL", describe_error(e))
            try:
                f, hashes = replay_compare(lambda fid: scoped(dec, f"replay/{fid}"), qual_id=qid)
                note = "; ".join(f[:5]) if f else ", ".join(f"{k}={v[:12]}" for k, v in hashes.items())
                _row(rows, "Q37-REPLAY", "FAIL" if f else "PASS", note)
            except Exception as e:  # noqa: BLE001
                _row(rows, "Q37-REPLAY", "FAIL", describe_error(e))
        if dec is None:
            _row(rows, "Q37-AUTHZ", "SKIP", f"{URI_DECISION} unavailable")
        else:
            try:
                dec[out_db]["labels"].find_one({})
                _row(rows, "Q37-AUTHZ", "FAIL", f"{URI_DECISION} user could read {out_db}.labels")
            except PyMongoError as e:
                ok = _is_unauthorized(e)
                _row(rows, "Q37-AUTHZ", "PASS" if ok else "FAIL",
                     ("refused: " if ok else "unexpected error: ") + describe_error(e))

        # ---------------------------------------------------------------- Q46
        view = cl.get(URI_VIEWER) if alive.get(URI_VIEWER) else None
        if view is None:
            _row(rows, "Q46-INSERT", "SKIP", f"{URI_VIEWER} unavailable")
        else:
            coll = f"{cprefix}probe"
            pid = f"{qid}-viewer-insert"
            try:
                view[pub_db][coll].insert_one({"_id": pid, "qual_run_id": qid})
                created.append((view[pub_db], coll))
                probes.append((view[pub_db], coll, pid))
                _row(rows, "Q46-INSERT", "FAIL", f"{URI_VIEWER} user could insert into {pub_db}")
            except PyMongoError as e:
                ok = _is_unauthorized(e)
                _row(rows, "Q46-INSERT", "PASS" if ok else "FAIL",
                     ("refused: " if ok else "unexpected error: ") + describe_error(e))
        if not run_q46:
            _row(rows, "Q46-STREAM", "SKIP", "--no-q46")
        elif view is None or dec is None:
            _row(rows, "Q46-STREAM", "SKIP", "needs viewer and decision URIs")
        else:
            try:
                _row(rows, *_q46_stream(view, dec, dec_db, scoped))
            except Exception as e:  # noqa: BLE001
                _row(rows, "Q46-STREAM", "WARN", describe_error(e))

        # ---------------------------------------------------------------- Q45
        if not run_q45:
            _row(rows, "Q45", "SKIP", "--no-q45")
        elif dec is None:
            _row(rows, "Q45", "SKIP", f"{URI_DECISION} unavailable")
        else:
            try:
                _row(rows, *_q45(dec[dec_db], cprefix, new_collection, index_timeout_s))
            except Exception as e:  # noqa: BLE001
                _row(rows, "Q45", "FAIL", describe_error(e))
    finally:
        _cleanup(cl.get(URI_DECISION), dec_db, scopes, created, probes, rows)
        if owned:
            for c in cl.values():
                with contextlib.suppress(Exception):
                    c.close()
    statuses = [r["status"] for r in rows]
    ran = any(r["status"] in ("PASS", "FAIL") for r in rows if r["id"] != "CLEANUP")
    return {"qual_run_id": qid, "rows": rows, "ok": ran and "FAIL" not in statuses, "ran": ran}


def _q46_stream(view: Any, dec: Any, dec_db: str, scoped: Callable[[Any, str], MongoJournal]) -> tuple:
    from desk.state.mongo_live import follow_journal
    got: list[dict] = []
    ready = threading.Event()
    err: list[BaseException] = []
    jr = scoped(dec, "live")

    def run() -> None:
        try:
            follow_journal(view, got.append, max_events=3, timeout_s=30, on_ready=ready.set, scope=jr.scope)
        except BaseException as e:  # noqa: BLE001
            err.append(e)
            ready.set()

    t = threading.Thread(target=run, daemon=True)
    t.start()
    ready.wait(20)
    if err:
        return ("Q46-STREAM", "WARN", "viewer change stream refused (P1; static inspector is the fallback): "
                + describe_error(err[0]))
    for e in _contract_events(f"{jr.scope}:live-")[:3]:
        jr.append(e)
    t.join(35)
    if err:
        return ("Q46-STREAM", "WARN", describe_error(err[0]))
    if len(got) >= 3 and all(g.get("collection") == "journal" for g in got):
        return ("Q46-STREAM", "PASS", f"{len(got)} journal events streamed to the viewer")
    return ("Q46-STREAM", "WARN", f"only {len(got)} of 3 events streamed within 30 s")


def _q45(ddb: Any, cprefix: str, new_collection: Callable[[Any, str], str], timeout_s: float) -> tuple:
    from datetime import datetime

    from pymongo.errors import OperationFailure, PyMongoError

    from desk.state import evidence_index as ei
    try:
        name = new_collection(ddb, f"{cprefix}evidence")
        ddb.create_collection(name)
        cutoff = datetime(2025, 10, 27, 19, 45, tzinfo=UTC)
        vec = [0.1, 0.2, 0.3, 0.4]
        common = {"issuer": "WFZ", "content_hash": "h-same", "text": "Guidance raised for the fourth quarter.",
                  "availability_basis": "ISSUER", "embedding": vec, "embedding_model": "q45-fixed",
                  "collection": name}
        early = ei.put_chunk(ddb, source_version_id="sv-early", span_start=0, span_end=40,
                             available_at=cutoff - timedelta(seconds=1), **common)
        late = ei.put_chunk(ddb, source_version_id="sv-late", span_start=0, span_end=40,
                            available_at=cutoff + timedelta(seconds=1), **common)
        try:
            ei.ensure_evidence_index(ddb, len(vec), wait=True, timeout_s=timeout_s, collection=name)
        except OperationFailure as e:
            if _is_unauthorized(e):
                return ("Q45", "FAIL", "decision user may not create search indexes: " + describe_error(e))
            return ("Q45", "SKIP", "cluster does not support Vector Search here: " + describe_error(e))
        except TimeoutError as e:
            return ("Q45", "FAIL", str(e))
        problems = ei.check_evidence_index(ddb, collection=name)
        ids: list = []
        for _ in range(15):                       # the index is eventually consistent with the inserts
            ids = [r["_id"] for r in ei.search_evidence(ddb, vec, ["WFZ"], cutoff, k=5, collection=name)]
            raw = list(ddb[name].aggregate([ei._vector_pipeline(vec, ["WFZ"], 10**30, k=5, num_candidates=50,
                                                                index_name=ei.VECTOR_INDEX, exclude_bases=(),
                                                                prefilter=False)[0]]))
            if ids and len(raw) >= 2:
                break
            time.sleep(2)
        # mutant: index definition without available_at_ns, and the post-filter alone (no pre-filter)
        mutant = ei.index_definition(len(vec), filter_fields=("issuer", "availability_basis"))
        mutant_probs = ei.index_definition_problems(mutant)
        cns = ei.cutoff_ns(cutoff)
        post_only = ei._vector_pipeline(vec, ["WFZ"], cns, k=5, num_candidates=50, index_name=ei.VECTOR_INDEX,
                                        exclude_bases=(), prefilter=False)
        post_ids = [r["_id"] for r in ddb[name].aggregate(post_only)]
        fails = []
        if problems:
            fails.append("startup check: " + "; ".join(problems))
        if ids != [early]:
            fails.append(f"search returned {len(ids)} rows (expected only the earlier chunk)")
        if late in post_ids or early not in post_ids:
            fails.append("post-filter alone did not keep only the earlier chunk")
        if not any("available_at_ns" in p for p in mutant_probs):
            fails.append("startup check passed a mutant index without available_at_ns")
        if fails:
            return ("Q45", "FAIL", "; ".join(fails))
        return ("Q45", "PASS", f"earlier chunk only; unfiltered search saw {len(raw)}; mutant check: "
                + mutant_probs[0])
    except PyMongoError as e:
        return ("Q45", "FAIL", describe_error(e))


def _cleanup(dec: Any, dec_db: str, scopes: list[str], created: list, probes: list, rows: list) -> None:
    notes: list[str] = []
    try:
        if dec is not None and scopes:
            for s in scopes:
                MongoJournal(URI_DECISION, dec_db, scope=s, client=dec).delete_scope()
        for db, coll, pid in probes:
            db[coll].delete_one({"_id": pid})
        for db, coll in created:
            if coll in db.list_collection_names():
                db.drop_collection(coll)
    except Exception as e:  # noqa: BLE001
        notes.append(describe_error(e))
    _row(rows, "CLEANUP", "WARN" if notes else "PASS",
         "; ".join(notes) or f"{len(scopes)} journal scopes, {len(created)} temporary collections removed")


# --------------------------------------------------------------------------- CLI
def format_table(result: dict) -> str:
    w = max([len(r["id"]) for r in result["rows"]] + [4])
    lines = [f"MongoDB Atlas qualification {result['qual_run_id']}", f"{'ID'.ljust(w)}  STATUS  NOTE"]
    lines += [f"{r['id'].ljust(w)}  {r['status'].ljust(6)}  {r['note']}" for r in result["rows"]]
    return redact("\n".join(lines))


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m desk.state.mongo_check", description=__doc__.splitlines()[0])
    ap.add_argument("--no-q45", action="store_true", help="skip the Vector Search check")
    ap.add_argument("--no-q46", action="store_true", help="skip the change-stream check")
    ap.add_argument("--index-timeout", type=float, default=240.0, help="seconds to wait for the vector index")
    ap.add_argument("--server-timeout-ms", type=int, default=15_000, help="server selection timeout per URI")
    args = ap.parse_args(argv)
    from desk.contracts.config import load_config
    cfg = load_config()
    missing = [n for n in URI_VARS if not os.environ.get(n)]
    if missing:
        print("not set: " + ", ".join(missing))
    res = qualify(cfg, run_q45=not args.no_q45, run_q46=not args.no_q46, index_timeout_s=args.index_timeout,
                  server_timeout_ms=args.server_timeout_ms)
    print(format_table(res))
    if not res["ran"]:
        print("nothing ran: set the MONGODB_URI_* variables (see section 22.9)")
        return 2
    print("RESULT: " + ("PASS" if res["ok"] else "FAIL"))
    return 0 if res["ok"] else 1


def cli(args: Any, cfg: Any) -> int:
    """`desk mongo check` (desk.cli registry target): main() with the CLI's loaded config and options."""
    missing = [n for n in URI_VARS if not os.environ.get(n)]
    if missing:
        print("not set: " + ", ".join(missing))
    res = qualify(cfg, run_q45=not getattr(args, "no_q45", False), run_q46=not getattr(args, "no_q46", False),
                  index_timeout_s=float(getattr(args, "index_timeout", 240.0)),
                  server_timeout_ms=int(getattr(args, "server_timeout_ms", 15_000)))
    print(format_table(res))
    if not res["ran"]:
        print("nothing ran: set the MONGODB_URI_* variables (see section 22.9)")
        return 2
    print("RESULT: " + ("PASS" if res["ok"] else "FAIL"))
    return 0 if res["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
