"""MongoDB Atlas adapters for the decision, outcome and public stores (A7, sections 11.2, 11.4, 22.3).

Same contracts and semantics as the SQLite adapters (`desk.state.docstore`, `desk.state.journal`):

- MongoDocStore (Repository): one Mongo collection per repository collection. Each document is stored as
  ``{_id: key, hash, immutable, doc, json}`` where ``json`` is the canonical JSON text (what get() returns,
  byte-identical to SQLite) and ``doc`` the same content as a BSON sub-document (queryable).
  put() is idempotent on the content hash; a different hash on an immutable put raises ConflictError.
- MongoJournal (Journal): collection ``journal`` with unique indexes on ``event_id`` and on
  ``(account_id, seq)``; halts persisted in ``journal_halts``. The canonical JSON payload and its sha256 are
  stored so folding reads back exactly what SQLite folds. A DuplicateKeyError is resolved by reading the
  stored document and comparing payload hashes: equal -> DUPLICATE no-op, different -> halt and raise
  JournalConflict (11.4). seq is per (scoped) account from 1.

Credentials: each store reads ONE environment variable by name (22.9); its value is never logged, printed,
returned or put in a repr. One MongoClient per process and variable (maxPoolSize from
``sponsors.mongodb.max_pool_size``, default 5). Tests inject ``client=`` (for example a mongomock client).
"""
from __future__ import annotations

import json
import os
import threading
from dataclasses import replace
from datetime import UTC, datetime
from typing import Any

from desk.contracts.canonical import canonical_json, sha256_hex, to_jsonable
from desk.contracts.codec import from_dict
from desk.contracts.types import AccountState, AppendResult, JournalEvent
from desk.state.docstore import ConflictError, _canon, _matches
from desk.state.fold import fold_events
from desk.state.journal import JournalConflict, _payload

URI_DECISION = "MONGODB_URI_DECISION"
URI_EVAL = "MONGODB_URI_EVAL"
URI_VIEWER = "MONGODB_URI_VIEWER"
URI_VARS = (URI_DECISION, URI_EVAL, URI_VIEWER)

DEFAULT_DECISION_DB = "desk_decision"
DEFAULT_OUTCOME_DB = "desk_outcome"
DEFAULT_PUBLIC_DB = "desk_public"
DEFAULT_POOL = 5

JOURNAL_COLLECTION = "journal"
HALTS_COLLECTION = "journal_halts"

__all__ = [
    "URI_DECISION",
    "URI_EVAL",
    "URI_VIEWER",
    "ConflictError",
    "JournalConflict",
    "MongoConfigError",
    "MongoDocStore",
    "MongoJournal",
    "get_client",
    "open_mongo_decision_store",
    "open_mongo_outcome_store",
    "open_mongo_public_store",
]


class MongoConfigError(RuntimeError):
    """A required MongoDB environment variable is missing (the message names the variable, never a value)."""


# --------------------------------------------------------------------------- one client per process
_CLIENTS: dict[tuple[str, int], Any] = {}
_CLIENTS_LOCK = threading.Lock()


def get_client(uri_env: str, *, max_pool_size: int = DEFAULT_POOL, **kwargs: Any) -> Any:
    """Process-wide MongoClient for the URI held in env var `uri_env` (created lazily, cached).

    Raises MongoConfigError naming the variable if it is unset. The URI value never leaves this function.
    """
    key = (uri_env, int(max_pool_size))
    with _CLIENTS_LOCK:
        cli = _CLIENTS.get(key)
        if cli is not None:
            return cli
        uri = os.environ.get(uri_env)
        if not uri:
            raise MongoConfigError(f"{uri_env} is not set")
        from pymongo import MongoClient  # lazy: pymongo is an optional extra
        kwargs.setdefault("serverSelectionTimeoutMS", 10_000)
        kwargs.setdefault("appname", "financehack-earnings-desk")
        cli = MongoClient(uri, maxPoolSize=int(max_pool_size), tz_aware=True, **kwargs)
        del uri
        _CLIENTS[key] = cli
        return cli


def _int64(v: int) -> Any:
    from bson.int64 import Int64
    return Int64(int(v))


def _dt_ns(dt: datetime) -> int:
    """Exact integer nanoseconds since the epoch for a tz-aware datetime (no float rounding)."""
    if dt.tzinfo is None:
        raise ValueError("naive datetime not allowed; use timezone-aware UTC")
    delta = dt.astimezone(UTC) - datetime(1970, 1, 1, tzinfo=UTC)
    return (delta.days * 86_400 + delta.seconds) * 1_000_000_000 + delta.microseconds * 1_000


def _duplicate_key_error() -> type[BaseException]:
    from pymongo.errors import DuplicateKeyError
    return DuplicateKeyError


_INT64_MIN, _INT64_MAX = -(2 ** 63), 2 ** 63 - 1


def _safe_key(k: str) -> bool:
    return bool(k) and "." not in k and not k.startswith("$") and "\x00" not in k


def _bson_safe(v: Any) -> bool:
    if isinstance(v, dict):
        return all(_safe_key(k) and _bson_safe(x) for k, x in v.items())
    if isinstance(v, list):
        return all(_bson_safe(x) for x in v)
    if isinstance(v, int) and not isinstance(v, bool):
        return _INT64_MIN <= v <= _INT64_MAX
    return True


# --------------------------------------------------------------------------- Repository
class MongoDocStore:
    """contracts.protocols.Repository on MongoDB (same semantics as SqliteDocStore)."""

    def __init__(self, uri_env: str = URI_DECISION, db_name: str = DEFAULT_DECISION_DB, *, client: Any = None,
                 max_pool_size: int = DEFAULT_POOL):
        self.uri_env = uri_env
        self.db_name = db_name
        self._client = client if client is not None else get_client(uri_env, max_pool_size=max_pool_size)
        self._db = self._client[db_name]
        self._lock = threading.Lock()

    def __repr__(self) -> str:
        return f"MongoDocStore(uri_env={self.uri_env!r}, db_name={self.db_name!r})"

    @property
    def db(self) -> Any:
        return self._db

    def close(self) -> None:
        """No-op: the client is shared per process."""

    def put(self, collection: str, key: str, doc: dict, *, immutable: bool = True) -> bool:
        text, h, parsed = _canon(doc)
        coll = self._db[collection]
        rec = {"_id": key, "hash": h, "immutable": bool(immutable), "doc": parsed, "json": text}
        if not _bson_safe(parsed):
            del rec["doc"]     # keys BSON cannot hold as fields, or ints beyond int64: keep the JSON text only
        dup = _duplicate_key_error()
        with self._lock:
            for _ in range(3):
                cur = coll.find_one({"_id": key}, {"hash": 1, "immutable": 1})
                if cur is not None:
                    if cur["hash"] == h:
                        return False
                    if immutable or cur.get("immutable", True):
                        raise ConflictError(f"{collection}/{key}: content hash differs from stored document")
                    res = coll.replace_one({"_id": key, "hash": cur["hash"]}, rec)
                    if res.matched_count == 1:
                        return True
                    continue   # changed underneath us: re-read
                try:
                    coll.insert_one(rec)
                    return True
                except dup:
                    continue   # concurrent insert of the same key: re-read and compare
            raise ConflictError(f"{collection}/{key}: concurrent writers")

    def get(self, collection: str, key: str) -> dict | None:
        cur = self._db[collection].find_one({"_id": key}, {"json": 1})
        return json.loads(cur["json"]) if cur else None

    def all(self, collection: str) -> list[dict]:
        return [json.loads(d["json"]) for d in self._db[collection].find({}, {"json": 1}).sort("_id", 1)]

    def find(self, collection: str, **equals: object) -> list[dict]:
        # Server-side pre-filter on simple scalar fields, then the exact SQLite matcher on the canonical JSON.
        q: dict[str, Any] = {}
        for k, v in equals.items():
            jv = to_jsonable(v)
            if _safe_key(k) and (jv is None or isinstance(jv, (str, bool)) or
                                 (isinstance(jv, int) and _INT64_MIN <= jv <= _INT64_MAX)):
                q[f"doc.{k}"] = jv
        if q:
            q = {"$or": [q, {"doc": {"$exists": False}}]}
        rows = self._db[collection].find(q, {"json": 1}).sort("_id", 1)
        return [d for d in (json.loads(r["json"]) for r in rows) if _matches(d, equals)]


# --------------------------------------------------------------------------- Journal
class MongoJournal:
    """contracts.protocols.Journal on MongoDB (same semantics as SqliteJournal, including `scope`).

    `scope` (e.g. the run_id) isolates accounts of different runs: account "THROUGH:CASH" of scope "r1" is
    stored with account_id "r1/THROUGH:CASH" and seq restarts at 1 per scope. Single writer per account.
    """

    def __init__(self, uri_env: str = URI_DECISION, db_name: str = DEFAULT_DECISION_DB, scope: str | None = None,
                 *, client: Any = None, max_pool_size: int = DEFAULT_POOL, ensure_indexes: bool = True):
        self.uri_env = uri_env
        self.db_name = db_name
        self.scope = scope
        self._client = client if client is not None else get_client(uri_env, max_pool_size=max_pool_size)
        self._db = self._client[db_name]
        self._j = self._db[JOURNAL_COLLECTION]
        self._h = self._db[HALTS_COLLECTION]
        self._lock = threading.Lock()
        self._next_seq: dict[str, int] = {}
        if ensure_indexes:
            self._ensure_indexes()

    def _ensure_indexes(self) -> None:
        from pymongo.errors import OperationFailure
        try:
            self._j.create_index([("event_id", 1)], unique=True, name="event_id_unique")
            self._j.create_index([("account_id", 1), ("seq", 1)], unique=True, name="account_seq_unique")
            self._j.create_index([("scope", 1), ("account_id", 1)], name="scope_account")
        except OperationFailure as e:
            if getattr(e, "code", None) != 13:      # read-only users (desk_eval, desk_viewer) cannot create
                raise

    def __repr__(self) -> str:
        return f"MongoJournal(uri_env={self.uri_env!r}, db_name={self.db_name!r}, scope={self.scope!r})"

    def close(self) -> None:
        """No-op: the client is shared per process."""

    def _k(self, account_id: str) -> str:
        return f"{self.scope}/{account_id}" if self.scope else account_id

    def _halt(self, key: str, reason: str) -> None:
        self._h.update_one({"_id": key}, {"$setOnInsert": {"reason": reason, "scope": self.scope,
                                                          "at": datetime.now(UTC)}}, upsert=True)

    def _resolve_existing(self, event: JournalEvent, h: str) -> AppendResult | None:
        """Existing event_id: equal hash -> DUPLICATE; different -> halt both accounts, raise JournalConflict."""
        cur = self._j.find_one({"event_id": event.event_id}, {"account_id": 1, "seq": 1, "hash": 1})
        if cur is None:
            return None
        if cur["hash"] == h:
            return AppendResult(event_id=event.event_id, seq=int(cur["seq"]), status="DUPLICATE")
        for a in sorted({cur["account_id"], self._k(event.account_id)}):
            self._halt(a, f"conflicting payload for event_id {event.event_id}")
        raise JournalConflict(f"event_id {event.event_id}: payload differs from stored event")

    def _max_seq(self, key: str) -> int:
        top = self._j.find_one({"account_id": key}, {"seq": 1}, sort=[("seq", -1)])
        return int(top["seq"]) if top else 0

    def append(self, event: JournalEvent) -> AppendResult:
        text, h = _payload(event)
        key = self._k(event.account_id)
        dup = _duplicate_key_error()
        with self._lock:
            halt = self._h.find_one({"_id": key}, {"reason": 1})
            if halt is not None:
                res = self._resolve_existing(event, h)     # SQLite checks the event_id before the halt
                if res is not None:
                    return res
                raise JournalConflict(f"account {event.account_id} is halted: {halt['reason']}")
            for _ in range(5):
                seq = self._next_seq.get(key) or self._max_seq(key) + 1
                rec = {
                    "event_id": event.event_id, "account_id": key, "account": event.account_id,
                    "scope": self.scope, "seq": _int64(seq), "run_id": event.run_id,
                    "ts": event.ts.astimezone(UTC), "ts_ns": _int64(_dt_ns(event.ts)),
                    "kind": to_jsonable(event.kind), "cash_delta_cents": _int64(event.cash_delta_cents),
                    "reserved_delta_cents": _int64(event.reserved_delta_cents), "issuer": event.issuer,
                    "position_key": event.position_key, "hash": h, "payload": text,
                }
                try:
                    self._j.insert_one(rec)
                except dup:
                    res = self._resolve_existing(event, h)
                    if res is not None:
                        return res
                    self._next_seq.pop(key, None)          # (account_id, seq) taken: re-read the tail
                    continue
                self._next_seq[key] = seq + 1
                return AppendResult(event_id=event.event_id, seq=seq, status="APPENDED")
            raise JournalConflict(f"account {event.account_id}: could not allocate seq (concurrent writer?)")

    def events(self, account_id: str) -> list[JournalEvent]:
        rows = self._j.find({"account_id": self._k(account_id)}, {"payload": 1}).sort("seq", 1)
        return [from_dict(JournalEvent, json.loads(r["payload"])) for r in rows]

    def accounts(self) -> list[str]:
        keys = sorted(set(self._j.distinct("account", {"scope": self.scope})))
        return keys

    def is_halted(self, account_id: str) -> bool:
        return self._h.find_one({"_id": self._k(account_id)}, {"_id": 1}) is not None

    def fold(self, account_id: str) -> AccountState:
        st = fold_events(account_id, self.events(account_id))
        if self.is_halted(account_id):
            st = replace(st, halted=True)
        return st

    def payload_hashes(self, account_id: str) -> list[str]:
        """sha256 of each stored canonical payload, in seq order (Q37 comparison helper)."""
        rows = self._j.find({"account_id": self._k(account_id)}, {"hash": 1}).sort("seq", 1)
        return [r["hash"] for r in rows]

    def delete_scope(self) -> int:
        """Delete this journal's own scope (qualification cleanup). Refuses on an unscoped journal."""
        if not self.scope:
            raise ValueError("delete_scope() needs a scoped journal")
        n = self._j.delete_many({"scope": self.scope}).deleted_count
        self._h.delete_many({"scope": self.scope})
        self._next_seq.clear()
        return int(n)


def journal_hash(journal: Any, accounts: list[str] | None = None) -> str:
    """sha256 over the canonical JSON of {account: [events in seq order]} (adapter-independent)."""
    accts = accounts if accounts is not None else journal.accounts()
    return sha256_hex(canonical_json({a: journal.events(a) for a in accts}))


# --------------------------------------------------------------------------- factories
def _mongo_cfg(cfg: Any, key: str, default: Any) -> Any:
    if cfg is None:
        return default
    v = cfg.get(f"sponsors.mongodb.{key}") if hasattr(cfg, "get") else None
    return default if v is None else v


def open_mongo_decision_store(cfg: Any, *, run_id: str | None = None, client: Any = None
                              ) -> tuple[MongoDocStore, MongoJournal]:
    """Decision store on `sponsors.mongodb.decision_db` with MONGODB_URI_DECISION (desk_decision_rw).

    Pass run_id when several runs share the database: the journal is then scoped to that run (as
    desk.state.stores.open_decision_store does for SQLite).
    """
    db = _mongo_cfg(cfg, "decision_db", DEFAULT_DECISION_DB)
    pool = int(_mongo_cfg(cfg, "max_pool_size", DEFAULT_POOL))
    cli = client if client is not None else get_client(URI_DECISION, max_pool_size=pool)
    return (MongoDocStore(URI_DECISION, db, client=cli),
            MongoJournal(URI_DECISION, db, scope=run_id, client=cli))


def open_mongo_outcome_store(cfg: Any, *, client: Any = None) -> MongoDocStore:
    """Outcome store on `sponsors.mongodb.outcome_db` with MONGODB_URI_EVAL (evaluator process only)."""
    db = _mongo_cfg(cfg, "outcome_db", DEFAULT_OUTCOME_DB)
    pool = int(_mongo_cfg(cfg, "max_pool_size", DEFAULT_POOL))
    cli = client if client is not None else get_client(URI_EVAL, max_pool_size=pool)
    return MongoDocStore(URI_EVAL, db, client=cli)


def open_mongo_public_store(cfg: Any, *, writer: bool = False, client: Any = None) -> MongoDocStore:
    """desk_public store: MONGODB_URI_EVAL when writer=True (export), else MONGODB_URI_VIEWER (read-only)."""
    db = _mongo_cfg(cfg, "public_db", DEFAULT_PUBLIC_DB)
    pool = int(_mongo_cfg(cfg, "max_pool_size", DEFAULT_POOL))
    env = URI_EVAL if writer else URI_VIEWER
    cli = client if client is not None else get_client(env, max_pool_size=pool)
    return MongoDocStore(env, db, client=cli)
