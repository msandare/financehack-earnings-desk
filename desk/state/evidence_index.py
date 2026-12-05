"""Point-in-time evidence index on Atlas Vector Search (A7, sections 22.3.1, 22.12, Q45).

Collection `desk_decision.evidence_chunks`, one document per passage. Vector index `evidence_vs` on `embedding`
with `filter` fields issuer, available_at_ns, availability_basis.

Query contract: search_evidence() ALWAYS injects
    filter: {available_at_ns: {$lte: cutoff_ns}, issuer: {$in: issuers}}
into `$vectorSearch` (pre-filter, applied before the HNSW traversal) and repeats the same condition in a
post-`$match` stage, and the returned rows are checked a third time in Python. Callers cannot pass a pipeline,
so a missing index field or a careless caller cannot silently drop the time boundary.
check_evidence_index() is the startup check: the index exists, is a vectorSearch index and has the filter
fields (Q45 mutant: an index without available_at_ns fails it).
"""
from __future__ import annotations

import re
import time
from collections.abc import Sequence
from datetime import UTC, datetime
from typing import Any

from desk.contracts.canonical import make_id

EVIDENCE_COLLECTION = "evidence_chunks"
VECTOR_INDEX = "evidence_vs"
VECTOR_PATH = "embedding"
FILTER_FIELDS = ("issuer", "available_at_ns", "availability_basis")
RECONSTRUCTED_WEB = "RECONSTRUCTED_WEB"
MAX_K = 100
MAX_CANDIDATES = 10_000

__all__ = [
    "EVIDENCE_COLLECTION",
    "FILTER_FIELDS",
    "VECTOR_INDEX",
    "build_lexical_pipeline",
    "build_vector_pipeline",
    "check_evidence_index",
    "cutoff_ns",
    "ensure_evidence_index",
    "index_definition",
    "index_definition_problems",
    "put_chunk",
    "search_evidence",
    "search_evidence_lexical",
]


def cutoff_ns(dt: datetime) -> int:
    """Exact int64 nanoseconds since the epoch for a tz-aware datetime."""
    if not isinstance(dt, datetime) or dt.tzinfo is None:
        raise ValueError("cutoff must be a timezone-aware datetime")
    delta = dt.astimezone(UTC) - datetime(1970, 1, 1, tzinfo=UTC)
    return (delta.days * 86_400 + delta.seconds) * 1_000_000_000 + delta.microseconds * 1_000


def index_definition(dims: int, *, similarity: str = "cosine",
                     filter_fields: Sequence[str] = FILTER_FIELDS) -> dict:
    if int(dims) <= 0:
        raise ValueError("dims must be positive")
    fields: list[dict] = [{"type": "vector", "path": VECTOR_PATH, "numDimensions": int(dims),
                           "similarity": similarity}]
    fields += [{"type": "filter", "path": f} for f in filter_fields]
    return {"fields": fields}


def index_definition_problems(definition: dict | None, *, index_type: str | None = "vectorSearch") -> list[str]:
    """Pure check of a search-index definition (as returned in `latestDefinition`)."""
    if definition is None:
        return [f"index {VECTOR_INDEX} missing"]
    probs: list[str] = []
    if index_type is not None and index_type != "vectorSearch":
        probs.append(f"index {VECTOR_INDEX} has type {index_type!r}, expected 'vectorSearch'")
    fields = definition.get("fields") or []
    if not any(f.get("type") == "vector" and f.get("path") == VECTOR_PATH for f in fields):
        probs.append(f"index {VECTOR_INDEX} lacks vector field {VECTOR_PATH!r}")
    have = {f.get("path") for f in fields if f.get("type") == "filter"}
    for f in FILTER_FIELDS:
        if f not in have:
            probs.append(f"index {VECTOR_INDEX} lacks filter field {f!r}")
    return probs


def _list_index(coll: Any, name: str) -> dict | None:
    for ix in coll.list_search_indexes(name):
        if ix.get("name") == name:
            return ix
    return None


def check_evidence_index(db: Any, *, collection: str = EVIDENCE_COLLECTION, name: str = VECTOR_INDEX,
                         require_queryable: bool = True) -> list[str]:
    """Startup check. Returns a list of problems; [] means the boundary is enforceable by the index."""
    try:
        ix = _list_index(db[collection], name)
    except Exception as e:  # noqa: BLE001 - report, never raise from a startup check
        return [f"cannot list search indexes on {collection}: {type(e).__name__}"]
    if ix is None:
        return [f"index {name} missing on {collection}"]
    definition = ix.get("latestDefinition") or ix.get("definition")
    probs = index_definition_problems(definition, index_type=ix.get("type", "vectorSearch"))
    if require_queryable and ix.get("queryable") is False:
        probs.append(f"index {name} is not queryable yet (status {ix.get('status')})")
    return probs


def ensure_evidence_index(db: Any, dims: int, *, wait: bool = False, timeout_s: float = 300.0,
                          collection: str = EVIDENCE_COLLECTION, name: str = VECTOR_INDEX,
                          similarity: str = "cosine") -> str:
    """Create (or update to) the `evidence_vs` vectorSearch index; optionally wait until it is queryable."""
    from pymongo.operations import SearchIndexModel
    definition = index_definition(dims, similarity=similarity)
    if collection not in db.list_collection_names():
        db.create_collection(collection)
    coll = db[collection]
    cur = _list_index(coll, name)
    if cur is None:
        coll.create_search_index(SearchIndexModel(definition=definition, name=name, type="vectorSearch"))
    elif index_definition_problems(cur.get("latestDefinition"), index_type=cur.get("type")):
        coll.update_search_index(name, definition)
    if wait:
        deadline = time.monotonic() + timeout_s
        while time.monotonic() < deadline:
            ix = _list_index(coll, name)
            if ix is not None and ix.get("queryable") and not index_definition_problems(ix.get("latestDefinition")):
                return name
            time.sleep(2.0)
        raise TimeoutError(f"search index {name} not queryable after {timeout_s:.0f}s")
    return name


def chunk_id(source_version_id: str, span_start: int, span_end: int, embedding_model: str) -> str:
    return make_id("evidence_chunk", source_version_id, int(span_start), int(span_end), embedding_model)


def put_chunk(db: Any, *, issuer: str, source_version_id: str, content_hash: str, span_start: int, span_end: int,
              text: str, available_at: datetime, availability_basis: str, embedding: Sequence[float],
              embedding_model: str, collection: str = EVIDENCE_COLLECTION, chunk_key: str | None = None) -> str:
    """Insert one passage (idempotent on its id; a different content hash under the same id raises)."""
    from bson.int64 import Int64
    from pymongo.errors import DuplicateKeyError

    from desk.state.docstore import ConflictError
    cid = chunk_key or chunk_id(source_version_id, span_start, span_end, embedding_model)
    doc = {"_id": cid, "issuer": issuer, "source_version_id": source_version_id, "content_hash": content_hash,
           "span_start": int(span_start), "span_end": int(span_end), "text": text,
           "available_at": available_at.astimezone(UTC), "available_at_ns": Int64(cutoff_ns(available_at)),
           "availability_basis": availability_basis, "embedding": [float(x) for x in embedding],
           "embedding_model": embedding_model}
    coll = db[collection]
    try:
        coll.insert_one(doc)
    except DuplicateKeyError:
        cur = coll.find_one({"_id": cid}, {"content_hash": 1, "available_at_ns": 1, "issuer": 1})
        if cur is None or (cur["content_hash"], int(cur["available_at_ns"]), cur["issuer"]) != \
                (content_hash, cutoff_ns(available_at), issuer):
            raise ConflictError(f"{collection}/{cid}: stored chunk differs") from None
    return cid


# --------------------------------------------------------------------------- query contract
def _boundary(issuers: Sequence[str], cutoff: datetime) -> tuple[list[str], int]:
    if isinstance(issuers, str):
        issuers = [issuers]
    iss = [str(i) for i in issuers]
    if not iss or any(not i for i in iss):
        raise ValueError("issuers must be a non-empty list of issuer symbols")
    return iss, cutoff_ns(cutoff)


def _post_match(iss: list[str], cns: int) -> dict:
    return {"$match": {"available_at_ns": {"$lte": cns}, "issuer": {"$in": list(iss)}}}


def build_vector_pipeline(query_vector: Sequence[float], issuers: Sequence[str], cutoff: datetime, *, k: int = 8,
                          num_candidates: int = 100, index_name: str = VECTOR_INDEX,
                          exclude_bases: Sequence[str] = ()) -> list[dict]:
    """The only $vectorSearch pipeline the desk runs: pre-filter + post-$match on the same boundary."""
    iss, cns = _boundary(issuers, cutoff)
    return _vector_pipeline(query_vector, iss, cns, k=k, num_candidates=num_candidates, index_name=index_name,
                            exclude_bases=exclude_bases, prefilter=True)


def _vector_pipeline(query_vector: Sequence[float], iss: list[str], cns: int, *, k: int, num_candidates: int,
                     index_name: str, exclude_bases: Sequence[str], prefilter: bool) -> list[dict]:
    k, nc = int(k), int(num_candidates)
    if not 1 <= k <= MAX_K or not k <= nc <= MAX_CANDIDATES:
        raise ValueError(f"need 1 <= k <= {MAX_K} and k <= num_candidates <= {MAX_CANDIDATES}")
    qv = [float(x) for x in query_vector]
    if not qv:
        raise ValueError("empty query vector")
    conds: list[dict] = [{"available_at_ns": {"$lte": cns}}, {"issuer": {"$in": list(iss)}}]
    if exclude_bases:
        conds.append({"availability_basis": {"$nin": list(exclude_bases)}})
    vs: dict[str, Any] = {"index": index_name, "path": VECTOR_PATH, "queryVector": qv, "numCandidates": nc,
                          "limit": k}
    if prefilter:   # False only in the Q45 mutant simulation (mongo_check); never reachable via the public API
        vs["filter"] = {"$and": conds}
    post = _post_match(iss, cns)
    if exclude_bases:
        post["$match"]["availability_basis"] = {"$nin": list(exclude_bases)}
    return [{"$vectorSearch": vs}, post, {"$addFields": {"score": {"$meta": "vectorSearchScore"}}},
            {"$project": {VECTOR_PATH: 0}}]


def _final_check(rows: list[dict], iss: list[str], cns: int) -> list[dict]:
    allowed = set(iss)
    return [r for r in rows if r.get("issuer") in allowed and r.get("available_at_ns") is not None
            and int(r["available_at_ns"]) <= cns]


def search_evidence(db: Any, query_vector: Sequence[float], issuers: Sequence[str], cutoff: datetime, k: int = 8,
                    num_candidates: int = 100, *, collection: str = EVIDENCE_COLLECTION,
                    index_name: str = VECTOR_INDEX, exclude_bases: Sequence[str] = ()) -> list[dict]:
    """Top-k passages of `issuers` available at or before `cutoff` (tz-aware), most similar first."""
    iss, cns = _boundary(issuers, cutoff)
    pipe = _vector_pipeline(query_vector, iss, cns, k=k, num_candidates=num_candidates, index_name=index_name,
                            exclude_bases=exclude_bases, prefilter=True)
    return _final_check(list(db[collection].aggregate(pipe)), iss, cns)


_TOKEN = re.compile(r"[A-Za-z0-9]{2,}")


def build_lexical_pipeline(text: str, issuers: Sequence[str], cutoff: datetime, *, k: int = 8,
                           exclude_bases: Sequence[str] = (), scan_limit: int = 500) -> list[dict]:
    """Lexical fallback pipeline: boundary $match, term match, then the same post-$match boundary."""
    iss, cns = _boundary(issuers, cutoff)
    terms = sorted({t.lower() for t in _TOKEN.findall(text or "")})
    if not terms:
        raise ValueError("lexical query has no terms")
    pre: dict[str, Any] = {"available_at_ns": {"$lte": cns}, "issuer": {"$in": list(iss)},
                           "$or": [{"text": {"$regex": re.escape(t), "$options": "i"}} for t in terms]}
    post = _post_match(iss, cns)
    if exclude_bases:
        pre["availability_basis"] = {"$nin": list(exclude_bases)}
        post["$match"]["availability_basis"] = {"$nin": list(exclude_bases)}
    return [{"$match": pre}, post, {"$sort": {"available_at_ns": -1, "_id": 1}}, {"$limit": int(scan_limit)},
            {"$project": {VECTOR_PATH: 0}}]


def search_evidence_lexical(db: Any, text: str, issuers: Sequence[str], cutoff: datetime, k: int = 8, *,
                            collection: str = EVIDENCE_COLLECTION, exclude_bases: Sequence[str] = ()) -> list[dict]:
    """Fallback when Vector Search is unavailable: term-overlap ranking under the same time boundary."""
    iss, cns = _boundary(issuers, cutoff)
    pipe = build_lexical_pipeline(text, iss, cutoff, k=k, exclude_bases=exclude_bases)
    rows = _final_check(list(db[collection].aggregate(pipe)), iss, cns)
    terms = {t.lower() for t in _TOKEN.findall(text or "")}
    for r in rows:
        words = [w.lower() for w in _TOKEN.findall(r.get("text") or "")]
        r["score"] = sum(1 for w in words if w in terms) / max(1, len(words)) + \
            len(terms & set(words)) / max(1, len(terms))
    rows.sort(key=lambda r: (-r["score"], -int(r["available_at_ns"]), str(r.get("_id"))))
    return rows[: int(k)]
