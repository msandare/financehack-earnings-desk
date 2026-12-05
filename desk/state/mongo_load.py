"""Load a finished run directory into MongoDB Atlas (A7, sections 22.3, 4.5, 6.6, 16.3).

    uv run python -m desk mongo load --run last [--pace 0.2] [--phases decision,evaluator,public]
    uv run python -m desk mongo load --evidence DIR          # index public documents (desk.state.embed)

Three phases, each opening ONLY its own credential (22.3 users, 22.9). A phase whose variable is unset is skipped
with a note; nothing else changes.

- decision  (MONGODB_URI_DECISION -> desk_decision): ``runs`` (run card), ``opportunities`` and ``snapshots``
  (opportunities.jsonl), ``decisions`` (decisions.csv), ``broker_events`` (fills.csv), and the journal
  (journal.csv) appended through MongoJournal scoped to the run, in seq order per account. Re-loading is a
  no-op: documents are idempotent on their content hash and journal events answer DUPLICATE. ``pace_s`` sleeps
  after every newly appended event so an open change stream (desk.state.mongo_live) shows the replay "live".
  Afterwards each account is folded from Mongo and compared with journal.csv's final cash_after_cents and
  reserved_after_cents; any difference is a FAIL.
- evaluator (MONGODB_URI_EVAL -> desk_outcome): scorecard.json and stress.json into ``evaluations``, and labels
  from the run's outcome export (``labels_path`` or ``<run>/outcome/labels.jsonl``, one canonical JSON Label per
  line) into ``labels``. Absent files are skipped. This module never opens the SQLite outcome store (4.5).
- public    (MONGODB_URI_EVAL as writer -> desk_public): the files desk.evaluation.export.export_public wrote
  (``public_dir`` or ``<run>/public``; produce them with ``desk export --run <id> --public``). Derived rows only,
  rights_class kept; a file with a raw-quote column or a row without rights_class is refused (6.6). The journal,
  fills, NAV grid and leg quotes are never read by this phase.

No output, return value or error message contains a URI, host, user or password (errors pass through
desk.state.mongo_check.redact). Free-tier note: each journal append is about three operations; --pace keeps a
large run under the 100 ops/s cap.
"""
from __future__ import annotations

import csv
import heapq
import json
import os
import time
from collections.abc import Callable, Iterable, Sequence
from dataclasses import replace
from pathlib import Path
from typing import Any

from desk.contracts.codec import from_dict
from desk.contracts.enums import JournalKind, Policy
from desk.contracts.env import RUN_FILES
from desk.contracts.types import JournalEvent, OpportunityPlan
from desk.state.docstore import ConflictError
from desk.state.invariants import row_to_event
from desk.state.journal import JournalConflict
from desk.state.mongo_check import describe_error, redact
from desk.state.mongo_store import (
    DEFAULT_POOL,
    URI_DECISION,
    URI_EVAL,
    MongoConfigError,
    get_client,
    open_mongo_decision_store,
    open_mongo_outcome_store,
    open_mongo_public_store,
)

PHASES = ("decision", "evaluator", "public")
PHASE_ENV = {"decision": URI_DECISION, "evaluator": URI_EVAL, "public": URI_EVAL}

OUTCOME_EXPORT_DIR = "outcome"
OUTCOME_LABELS_FILE = "labels.jsonl"
PUBLIC_EXPORT_DIR = "public"
PUBLIC_FILES = {   # export_public output file -> desk_public collection
    "public_decisions.csv": "public_decisions",
    "public_missingness.csv": "public_missingness",
}
PUBLIC_SUMMARY_FILE = "public_summary.json"
# Columns that carry raw quote series or per-fill execution detail (6.6); the public phase refuses them.
RAW_QUOTE_COLUMNS = frozenset({
    "bid", "ask", "bid_size", "ask_size", "mid", "quote", "quotes", "leg_quotes", "frame_end", "entry_frame",
    "entry_price", "price", "exit_proceeds_cents", "entry_cost_cents", "cash_after_cents",
    "reserved_after_cents", "inventory_bid_cents", "nav_cents", "b_exit", "y", "legs",
})

_INT_COLS = frozenset({
    "seq", "quantity", "fee_cents", "cash_delta_cents", "reserved_delta_cents", "cash_after_cents",
    "reserved_after_cents", "proposed_quantity", "authorized_quantity", "exit_quantity", "exit_proceeds_cents",
    "entry_cost_cents", "realized_pnl_cents", "sequence", "count", "rows",
})
_LIST_COLS = frozenset({"flags"})

__all__ = ["PHASES", "RAW_QUOTE_COLUMNS", "cli", "format_table", "index_evidence_dir", "load_run"]


# --------------------------------------------------------------------------- helpers
def _read_csv(path: Path) -> list[dict]:
    if not path.exists():
        return []
    with open(path, newline="", encoding="utf-8") as fh:
        return list(csv.DictReader(fh))


def _typed(row: dict) -> dict:
    """CSV cell strings -> JSON values (env.RUN_COLUMNS encoding): ints, bools, '|'-lists, '' -> None."""
    out: dict[str, Any] = {}
    for k, v in row.items():
        if v is None or v == "":
            out[k] = [] if k in _LIST_COLS else None
        elif k in _LIST_COLS:
            out[k] = v.split("|")
        elif k in _INT_COLS:
            try:
                out[k] = int(v)
            except ValueError:
                out[k] = v
        elif v in ("true", "false"):
            out[k] = v == "true"
        else:
            out[k] = v
    return out


def _read_jsonl(path: Path) -> list[dict]:
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def _unique_key(seen: dict[str, int], key: str) -> str:
    n = seen.get(key, 0)
    seen[key] = n + 1
    return key if n == 0 else f"{key}#{n}"


class _Report:
    """Rows of (phase, step, status, count, note); never holds a URI (notes are redacted on output)."""

    def __init__(self) -> None:
        self.rows: list[dict] = []

    def add(self, phase: str, step: str, status: str, count: int | None = None, note: str = "") -> None:
        self.rows.append({"phase": phase, "step": step, "status": status, "count": count, "note": redact(note)})


def _put_all(rep: _Report, phase: str, store: Any, collection: str, items: Iterable[tuple[str, dict]], *,
             immutable: bool = True, step: str | None = None) -> dict:
    written = unchanged = 0
    conflicts: list[str] = []
    for key, doc in items:
        try:
            if store.put(collection, key, doc, immutable=immutable):
                written += 1
            else:
                unchanged += 1
        except ConflictError:
            conflicts.append(key)
    total = written + unchanged + len(conflicts)
    note = f"{collection}: written {written}, unchanged {unchanged}"
    if conflicts:
        note += f", CONFLICT {len(conflicts)} (stored content differs, e.g. {conflicts[0]})"
    rep.add(phase, step or collection, "FAIL" if conflicts else "PASS", total, note)
    return {"written": written, "unchanged": unchanged, "conflicts": len(conflicts)}


def _run_identity(run_dir: Path) -> tuple[str, dict | None]:
    card_p = run_dir / RUN_FILES["run_card"]
    card = json.loads(card_p.read_text(encoding="utf-8")) if card_p.exists() else None
    if card and card.get("run_id"):
        return str(card["run_id"]), card
    for name in (RUN_FILES["journal"], RUN_FILES["decisions"]):
        rows = _read_csv(run_dir / name)
        if rows and rows[0].get("run_id"):
            return rows[0]["run_id"], card
    return run_dir.name, card


# --------------------------------------------------------------------------- journal reconstruction
def journal_events_from_run(run_dir: str | Path) -> tuple[dict[str, list[JournalEvent]], dict[str, dict]]:
    """journal.csv -> {account: [JournalEvent in seq order]} and {account: last csv row}.

    ENTRY_FILL legs are not a journal.csv column; they are restored from the plan of the same position
    (opportunities.jsonl, position_key ``event_id|policy``) so the stored payload equals the engine's event.
    """
    run_dir = Path(run_dir)
    legs_by_pos: dict[str, Any] = {}
    for p in _read_jsonl(run_dir / RUN_FILES["opportunities"]):
        plan = from_dict(OpportunityPlan, p)
        legs_by_pos[f"{plan.event_id}|{Policy(plan.policy).value}"] = plan.legs
    by_acct: dict[str, list[dict]] = {}
    for r in _read_csv(run_dir / RUN_FILES["journal"]):
        by_acct.setdefault(r["account_id"], []).append(r)
    events: dict[str, list[JournalEvent]] = {}
    last: dict[str, dict] = {}
    for acct, rows in sorted(by_acct.items()):
        rows.sort(key=lambda r: int(r["seq"]))
        evs = []
        for r in rows:
            ev = row_to_event(r)[0]
            legs = legs_by_pos.get(ev.position_key or "")
            if JournalKind(ev.kind) == JournalKind.ENTRY_FILL and legs is not None:
                ev = replace(ev, legs=legs)
            evs.append(ev)
        events[acct] = evs
        last[acct] = rows[-1]
    return events, last


def _interleave(events: dict[str, list[JournalEvent]]) -> list[JournalEvent]:
    """All accounts merged by timestamp for a "live" replay; each account keeps its own seq order."""
    lists = [list(v) for _, v in sorted(events.items())]
    return list(heapq.merge(*lists, key=lambda e: (e.ts, e.account_id)))


# --------------------------------------------------------------------------- phases
def _decision_phase(rep: _Report, run_dir: Path, cfg: Any, cli: Any, *, run_id: str, scope: str, card: dict | None,
                    pace_s: float, sleep: Callable[[float], Any]) -> dict:
    ph = "decision"
    docs, journal = open_mongo_decision_store(cfg, run_id=scope, client=cli)
    out: dict[str, Any] = {"db": docs.db_name, "scope": scope}
    run_doc = card if card is not None else {"run_id": run_id, "note": "run.json absent; loaded from run files"}
    out["runs"] = _put_all(rep, ph, docs, "runs", [(run_id, run_doc)], immutable=False)

    plans = _read_jsonl(run_dir / RUN_FILES["opportunities"])
    out["opportunities"] = _put_all(rep, ph, docs, "opportunities",
                                    [(f"{run_id}|{p['event_id']}|{p['policy']}", p) for p in plans])
    snaps = [(p["snapshot"]["snapshot_id"], p["snapshot"]) for p in plans
             if isinstance(p.get("snapshot"), dict) and p["snapshot"].get("snapshot_id")]
    out["snapshots"] = _put_all(rep, ph, docs, "snapshots", snaps)

    seen: dict[str, int] = {}
    decs = [(_unique_key(seen, f"{run_id}|{r['account_id']}|{r['event_id']}"), _typed(r))
            for r in _read_csv(run_dir / RUN_FILES["decisions"])]
    out["decisions"] = _put_all(rep, ph, docs, "decisions", decs)
    fills = [(r["broker_event_id"], {**_typed(r), "run_id": run_id})
             for r in _read_csv(run_dir / RUN_FILES["fills"])]
    out["broker_events"] = _put_all(rep, ph, docs, "broker_events", fills, step="fills")

    events, last = journal_events_from_run(run_dir)
    appended = duplicate = 0
    status, note = "PASS", ""
    try:
        for ev in _interleave(events):
            res = journal.append(ev)
            if res.status == "APPENDED":
                appended += 1
                if pace_s > 0:
                    sleep(pace_s)
            else:
                duplicate += 1
    except JournalConflict as e:
        status, note = "FAIL", f"journal conflict: {e}; "
    total = sum(len(v) for v in events.values())
    rep.add(ph, "journal", status, total,
            note + f"appended {appended}, duplicate {duplicate}, {len(events)} accounts, scope {scope}")
    out["journal"] = {"appended": appended, "duplicate": duplicate, "events": total, "accounts": len(events)}

    fold: dict[str, dict] = {}
    for acct, row in sorted(last.items()):
        st = journal.fold(acct)
        exp_cash = int(row["cash_after_cents"])
        exp_res = int(row["reserved_after_cents"]) if row.get("reserved_after_cents") not in (None, "") else None
        n_mongo = len(journal.events(acct))
        ok = (st.cash_cents == exp_cash and (exp_res is None or st.reserved_cents == exp_res)
              and n_mongo == len(events[acct]) and not st.halted)
        fold[acct] = {"csv_cash_after_cents": exp_cash, "mongo_cash_cents": st.cash_cents,
                      "csv_reserved_after_cents": exp_res, "mongo_reserved_cents": st.reserved_cents,
                      "csv_events": len(events[acct]), "mongo_events": n_mongo, "halted": st.halted, "match": ok}
    bad = [a for a, f in fold.items() if not f["match"]]
    rep.add(ph, "fold-check", "FAIL" if bad else "PASS", len(fold),
            (f"MISMATCH {', '.join(bad)}" if bad else f"{len(fold)} accounts: Mongo fold == journal.csv final cash"))
    out["fold"] = fold
    out["fold_ok"] = not bad
    return out


def _evaluator_phase(rep: _Report, run_dir: Path, cfg: Any, cli: Any, *, run_id: str,
                     labels_path: Path | None) -> dict:
    ph = "evaluator"
    store = open_mongo_outcome_store(cfg, client=cli)
    out: dict[str, Any] = {"db": store.db_name}
    items = []
    for kind, name in (("scorecard", RUN_FILES["scorecard_json"]), ("stress", RUN_FILES["stress"])):
        p = run_dir / name
        if p.exists():
            items.append((f"{run_id}|{kind}", {"run_id": run_id, "kind": kind,
                                               "body": json.loads(p.read_text(encoding="utf-8"))}))
        else:
            rep.add(ph, kind, "SKIP", None, f"{name} absent (run `desk {'evaluate' if kind == 'scorecard' else 'stress'}`"
                                            " first)")
    if items:
        out["evaluations"] = _put_all(rep, ph, store, "evaluations", items, immutable=False)
    lp = labels_path if labels_path is not None else run_dir / OUTCOME_EXPORT_DIR / OUTCOME_LABELS_FILE
    labels = _read_jsonl(lp)
    if labels:
        seen: dict[str, int] = {}
        out["labels"] = _put_all(rep, ph, store, "labels",
                                 [(_unique_key(seen, f"{lab.get('event_id')}|{lab.get('policy')}"), lab)
                                  for lab in labels], immutable=False)
    else:
        rep.add(ph, "labels", "SKIP", None, f"no outcome export at {lp.name} (labels stay in the outcome store)")
    return out


def _public_phase(rep: _Report, run_dir: Path, cfg: Any, cli: Any, *, run_id: str, public_dir: Path | None) -> dict:
    ph = "public"
    pdir = public_dir if public_dir is not None else run_dir / PUBLIC_EXPORT_DIR
    if not (pdir / PUBLIC_SUMMARY_FILE).exists() and not (pdir / "public_decisions.csv").exists():
        rep.add(ph, "export", "SKIP", None, f"no public export in {pdir.name}/ (run `desk export --run "
                                            f"{run_id} --public` first)")
        return {"skipped": "no public export"}
    planned: list[tuple[str, list[tuple[str, dict]]]] = []
    refused: list[str] = []
    for fname, coll in PUBLIC_FILES.items():
        p = pdir / fname
        if not p.exists():
            continue
        with open(p, newline="", encoding="utf-8") as fh:
            reader = csv.DictReader(fh)
            rows = list(reader)
            cols = set(reader.fieldnames or ())
        raw = sorted(cols & RAW_QUOTE_COLUMNS)
        if raw:
            refused.append(f"{fname} has raw-quote columns {raw}")
            continue
        if "rights_class" not in cols or any(not r.get("rights_class") for r in rows):
            refused.append(f"{fname} rows lack rights_class")
            continue
        seen: dict[str, int] = {}
        planned.append((coll, [(_unique_key(seen, "|".join([run_id] + [str(r.get(k) or "") for k in
                                                              ("account_id", "event_id", "scope", "partition", "policy", "reason")
                                                              if k in r])), {**_typed(r), "run_id": run_id})
                               for r in rows]))
    summary_p = pdir / PUBLIC_SUMMARY_FILE
    summary = json.loads(summary_p.read_text(encoding="utf-8")) if summary_p.exists() else None
    if summary is not None and not summary.get("rights_class"):
        refused.append(f"{PUBLIC_SUMMARY_FILE} lacks rights_class")
    if refused:
        rep.add(ph, "export", "FAIL", None, "refused (6.6): " + "; ".join(refused))
        return {"refused": refused}
    store = open_mongo_public_store(cfg, writer=True, client=cli)
    out: dict[str, Any] = {"db": store.db_name}
    for coll, items in planned:
        out[coll] = _put_all(rep, ph, store, coll, items, immutable=False)
    if summary is not None:
        out["public_summaries"] = _put_all(rep, ph, store, "public_summaries", [(run_id, summary)], immutable=False)
    return out


# --------------------------------------------------------------------------- entry points
def _client(env: str, cfg: Any, clients: dict[str, Any] | None) -> Any:
    if clients is not None and env in clients:
        return clients[env]
    pool = DEFAULT_POOL
    if cfg is not None and hasattr(cfg, "get"):
        pool = int(cfg.get("sponsors.mongodb.max_pool_size") or DEFAULT_POOL)
    return get_client(env, max_pool_size=pool)


def load_run(run_dir: str | Path, cfg: Any, *, scope: str | None = None, pace_s: float = 0.0,
             public_dir: str | Path | None = None, phases: Sequence[str] = PHASES,
             labels_path: str | Path | None = None, clients: dict[str, Any] | None = None,
             sleep: Callable[[float], Any] = time.sleep) -> dict:
    """Load one finished run directory; returns {run_id, scope, rows, phases, ok, ran} (no URI anywhere).

    A phase runs only if its env var (PHASE_ENV) is set; `clients` maps an env-var name to an injected client
    (tests use mongomock), otherwise desk.state.mongo_store.get_client opens it.
    """
    run_dir = Path(run_dir)
    unknown = [p for p in phases if p not in PHASES]
    if unknown:
        raise ValueError(f"unknown phases {unknown}; choose from {', '.join(PHASES)}")
    run_id, card = _run_identity(run_dir)
    scope = scope or run_id
    rep = _Report()
    result: dict[str, Any] = {"run_id": run_id, "scope": scope, "phases": {}}
    for ph in PHASES:
        env = PHASE_ENV[ph]
        if ph not in phases:
            rep.add(ph, "-", "SKIP", None, "not selected (--phases)")
            result["phases"][ph] = {"status": "SKIP", "note": "not selected"}
            continue
        if not os.environ.get(env):
            rep.add(ph, "-", "SKIP", None, f"{env} not set")
            result["phases"][ph] = {"status": "SKIP", "note": f"{env} not set"}
            continue
        n0 = len(rep.rows)
        try:
            cli = _client(env, cfg, clients)
            if ph == "decision":
                body = _decision_phase(rep, run_dir, cfg, cli, run_id=run_id, scope=scope, card=card,
                                       pace_s=float(pace_s), sleep=sleep)
            elif ph == "evaluator":
                body = _evaluator_phase(rep, run_dir, cfg, cli, run_id=run_id,
                                        labels_path=Path(labels_path) if labels_path else None)
            else:
                body = _public_phase(rep, run_dir, cfg, cli, run_id=run_id,
                                     public_dir=Path(public_dir) if public_dir else None)
        except (MongoConfigError, OSError, ValueError, KeyError, RuntimeError) as e:
            rep.add(ph, "-", "FAIL", None, describe_error(e))
            body = {"error": describe_error(e)}
        except Exception as e:  # noqa: BLE001 - pymongo errors: report redacted, never raise a URI-bearing message
            rep.add(ph, "-", "FAIL", None, describe_error(e))
            body = {"error": describe_error(e)}
        statuses = {r["status"] for r in rep.rows[n0:]}
        body["status"] = "FAIL" if "FAIL" in statuses else ("PASS" if "PASS" in statuses else "SKIP")
        result["phases"][ph] = body
    result["rows"] = rep.rows
    result["ran"] = any(b.get("status") in ("PASS", "FAIL") for b in result["phases"].values())
    result["ok"] = result["ran"] and all(b.get("status") != "FAIL" for b in result["phases"].values())
    return result


def index_evidence_dir(evidence_dir: str | Path, cfg: Any, *, dims: int | None = None, issuer: str | None = None,
                       clients: dict[str, Any] | None = None) -> dict:
    """Index a directory of public documents into desk_decision.evidence_chunks with the decision credential."""
    from desk.state import embed
    rep = _Report()
    out: dict[str, Any] = {"rows": rep.rows, "ran": False, "ok": False}
    if not os.environ.get(URI_DECISION):
        rep.add("evidence", "-", "SKIP", None, f"{URI_DECISION} not set")
        return out
    try:
        docs, problems = embed.load_documents(evidence_dir, issuer=issuer)
        for pr in problems:
            rep.add("evidence", "document", "SKIP", None, pr)
        cli = _client(URI_DECISION, cfg, clients)
        store, _ = open_mongo_decision_store(cfg, client=cli)
        d = int(dims or (cfg.get("sponsors.mongodb.embedding_dims") if cfg is not None and hasattr(cfg, "get")
                         else None) or embed.DEFAULT_DIMS)
        res = embed.index_documents(store.db, docs, dims=d)
        rep.add("evidence", "chunks", "PASS", res["chunks"],
                f"{res['documents']} documents, written {res['written']}, unchanged {res['unchanged']}, "
                f"model {res['embedding_model']}")
        rep.add("evidence", "index", res["index_status"], None, res["index_note"])
        out.update(res)
        out["ran"] = True
    except Exception as e:  # noqa: BLE001 - report redacted
        rep.add("evidence", "-", "FAIL", None, describe_error(e))
        out["ran"] = True
    out["ok"] = out["ran"] and all(r["status"] != "FAIL" for r in rep.rows)
    return out


def format_table(result: dict, title: str = "") -> str:
    rows = result["rows"]
    w1 = max([len(r["phase"]) for r in rows] + [5])
    w2 = max([len(r["step"]) for r in rows] + [4])
    lines = [title] if title else []
    lines.append(f"{'PHASE'.ljust(w1)}  {'STEP'.ljust(w2)}  STATUS  {'COUNT'.rjust(5)}  NOTE")
    for r in rows:
        cnt = "" if r["count"] is None else str(r["count"])
        lines.append(f"{r['phase'].ljust(w1)}  {r['step'].ljust(w2)}  {r['status'].ljust(6)}  {cnt.rjust(5)}  "
                     f"{r['note']}")
    return redact("\n".join(lines))


def _split(v: Any) -> list[str]:
    if v is None:
        return []
    if isinstance(v, (list, tuple)):
        return [str(x) for x in v]
    return [x.strip() for x in str(v).split(",") if x.strip()]


def cli(args: Any, cfg: Any) -> int:
    """`desk mongo load`: exit 0 all ran phases PASS, 1 any FAIL, 2 nothing ran / run not found."""
    evidence = getattr(args, "evidence", None)
    run_ref = getattr(args, "run", None)
    results: list[dict] = []
    if evidence:
        res = index_evidence_dir(evidence, cfg, dims=getattr(args, "dims", None), issuer=getattr(args, "issuer", None))
        print(format_table(res, f"mongo load --evidence {Path(evidence).name}"))
        results.append(res)
    if run_ref is not None or not evidence:
        from desk.cli.runcard import default_runs_root, resolve_run
        rd = getattr(args, "run_dir", None)
        if rd is None:
            root = getattr(args, "runs_dir", None) or default_runs_root(None)
            try:
                rd = resolve_run(root, run_ref or "last")
            except FileNotFoundError as e:
                print(f"desk mongo load: {redact(str(e))}")
                return 2
        try:
            res = load_run(rd, cfg, scope=getattr(args, "scope", None), pace_s=float(getattr(args, "pace", 0) or 0),
                           public_dir=getattr(args, "public_dir", None),
                           phases=_split(getattr(args, "phases", None)) or PHASES,
                           labels_path=getattr(args, "labels", None))
        except ValueError as e:
            print(f"desk mongo load: {redact(str(e))}")
            return 2
        print(format_table(res, f"mongo load run {res['run_id']} (journal scope {res['scope']})"))
        results.append(res)
    if not any(r["ran"] for r in results):
        print("nothing ran: set MONGODB_URI_DECISION and/or MONGODB_URI_EVAL (section 22.9)")
        return 2
    ok = all(r["ok"] for r in results if r["ran"])
    print("RESULT: " + ("PASS" if ok else "FAIL"))
    return 0 if ok else 1
