"""Live inspector feed: change streams on desk_decision.journal and .snapshots (A7, section 22.3.2, Q46, P1).

Read-only by construction: follow_journal() only opens a change stream and never writes. When given an env-var
name it accepts only MONGODB_URI_VIEWER (the desk_viewer user); the static inspector remains the fallback.
Change streams need a replica set (any Atlas cluster). Gated by `sponsors.mongodb.change_streams`.
"""
from __future__ import annotations

import json
import time
from collections.abc import Callable, Sequence
from typing import Any

from desk.state.mongo_store import DEFAULT_DECISION_DB, DEFAULT_POOL, URI_VIEWER, get_client

WATCHED = ("journal", "snapshots")
_JOURNAL_FIELDS = ("account", "account_id", "seq", "event_id", "kind", "ts", "cash_delta_cents",
                   "reserved_delta_cents", "issuer", "position_key", "run_id", "scope")


def _summarize(change: dict) -> dict:
    ns = change.get("ns") or {}
    coll = ns.get("coll")
    full = change.get("fullDocument") or {}
    out: dict[str, Any] = {"collection": coll, "operation": change.get("operationType"),
                           "key": (change.get("documentKey") or {}).get("_id")}
    if coll == "journal":
        for f in _JOURNAL_FIELDS:
            if f in full:
                v = full[f]
                out[f] = int(v) if f in ("seq", "cash_delta_cents", "reserved_delta_cents") else v
        if "payload" in full:
            out["event"] = json.loads(full["payload"])
    elif full:
        out["document"] = json.loads(full["json"]) if "json" in full else {k: v for k, v in full.items()
                                                                          if k != "_id"}
    return out


def follow_journal(viewer_client_or_uri_env: Any, callback: Callable[[dict], Any], *,
                   max_events: int | None = None, timeout_s: float | None = None,
                   db_name: str = DEFAULT_DECISION_DB, collections: Sequence[str] = WATCHED,
                   on_ready: Callable[[], Any] | None = None, max_pool_size: int = DEFAULT_POOL,
                   scope: str | None = None) -> int:
    """Stream inserts/replaces on `collections` to `callback(summary_dict)`; return the number delivered.

    `viewer_client_or_uri_env` is a MongoClient (tests, qualification) or the name "MONGODB_URI_VIEWER".
    Stops after `max_events` or `timeout_s` seconds (whichever first; both None = until interrupted).
    `on_ready()` is called once the stream is open (so writers started afterwards are observed).
    `scope` restricts journal events to one scoped journal (e.g. a run id).
    """
    if isinstance(viewer_client_or_uri_env, str):
        if viewer_client_or_uri_env != URI_VIEWER:
            raise ValueError(f"follow_journal reads with the viewer credential only ({URI_VIEWER})")
        client = get_client(URI_VIEWER, max_pool_size=max_pool_size)
    else:
        client = viewer_client_or_uri_env
    match: dict[str, Any] = {"ns.coll": {"$in": list(collections)},
                             "operationType": {"$in": ["insert", "replace", "update"]}}
    if scope is not None:
        match["$or"] = [{"ns.coll": {"$ne": "journal"}}, {"fullDocument.scope": scope}]
    deadline = None if timeout_s is None else time.monotonic() + float(timeout_s)
    n = 0
    with client[db_name].watch([{"$match": match}], full_document="updateLookup",
                               max_await_time_ms=500) as stream:
        if on_ready is not None:
            on_ready()
        while True:
            if max_events is not None and n >= max_events:
                break
            if deadline is not None and time.monotonic() >= deadline:
                break
            change = stream.try_next()
            if change is None:
                continue
            callback(_summarize(change))
            n += 1
    return n
