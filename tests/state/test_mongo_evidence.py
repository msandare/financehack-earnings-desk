"""22.3.1 / Q45 offline: the evidence search pipeline always carries the point-in-time boundary.

Pipeline builders and the startup check are tested without a server; the lexical fallback also runs on mongomock.
"""
from __future__ import annotations

import inspect
from datetime import UTC, datetime, timedelta

import pytest

from desk.state import evidence_index as ei

CUT = datetime(2025, 10, 27, 19, 45, tzinfo=UTC)
CUT_NS = 1_761_594_300_000_000_000
VEC = [0.1, 0.2, 0.3, 0.4]


def _boundary_ok(cond: dict, issuers: list[str]) -> bool:
    return cond.get("available_at_ns") == {"$lte": CUT_NS} and cond.get("issuer") == {"$in": issuers}


def test_cutoff_ns_is_exact_integer_nanoseconds():
    assert ei.cutoff_ns(CUT) == CUT_NS
    assert ei.cutoff_ns(CUT + timedelta(microseconds=7)) == CUT_NS + 7_000
    with pytest.raises(ValueError):
        ei.cutoff_ns(datetime(2025, 10, 27, 19, 45))                      # naive


def test_vector_pipeline_always_has_prefilter_and_post_match():
    pipe = ei.build_vector_pipeline(VEC, ["WFZ", "NXPI"], CUT, k=8, num_candidates=100)
    vs = pipe[0]["$vectorSearch"]
    assert vs["index"] == "evidence_vs" and vs["path"] == "embedding" and vs["limit"] == 8
    assert vs["numCandidates"] == 100 and vs["queryVector"] == VEC
    conds = vs["filter"]["$and"]
    merged = {k: v for c in conds for k, v in c.items()}
    assert _boundary_ok(merged, ["WFZ", "NXPI"])
    assert _boundary_ok(pipe[1]["$match"], ["WFZ", "NXPI"])               # post-filter repeats the boundary
    assert pipe[2] == {"$addFields": {"score": {"$meta": "vectorSearchScore"}}}
    assert pipe[3] == {"$project": {"embedding": 0}} and len(pipe) == 4


def test_pipeline_cutoff_follows_argument_and_exclusions_apply_twice():
    pipe = ei.build_vector_pipeline(VEC, "WFZ", CUT - timedelta(seconds=1), exclude_bases=[ei.RECONSTRUCTED_WEB])
    conds = pipe[0]["$vectorSearch"]["filter"]["$and"]
    assert {"available_at_ns": {"$lte": CUT_NS - 1_000_000_000}} in conds
    assert {"issuer": {"$in": ["WFZ"]}} in conds
    assert {"availability_basis": {"$nin": ["RECONSTRUCTED_WEB"]}} in conds
    assert pipe[1]["$match"]["availability_basis"] == {"$nin": ["RECONSTRUCTED_WEB"]}


@pytest.mark.parametrize("bad", [{"issuers": []}, {"issuers": [""]}, {"k": 0}, {"k": 200},
                                 {"num_candidates": 2}, {"cutoff": datetime(2025, 10, 27)}])
def test_pipeline_rejects_unsafe_arguments(bad):
    kw = {"query_vector": VEC, "issuers": ["WFZ"], "cutoff": CUT, "k": 8, "num_candidates": 100} | bad
    with pytest.raises(ValueError):
        ei.build_vector_pipeline(**kw)


def test_callers_cannot_pass_a_pipeline():
    for fn in (ei.search_evidence, ei.search_evidence_lexical, ei.build_vector_pipeline):
        params = inspect.signature(fn).parameters
        assert not any(p in params for p in ("pipeline", "filter", "stages", "prefilter", "match"))


class _FakeColl:
    def __init__(self, rows=(), indexes=()):
        self.rows, self.indexes, self.seen, self.created = list(rows), list(indexes), [], []

    def aggregate(self, pipeline):
        self.seen.append(pipeline)
        return iter(self.rows)

    def list_search_indexes(self, name=None):
        return iter([i for i in self.indexes if name is None or i["name"] == name])

    def create_search_index(self, model):
        self.created.append(model)


class _FakeDb(dict):
    def __missing__(self, key):
        self[key] = _FakeColl()
        return self[key]

    def list_collection_names(self):
        return list(self)

    def create_collection(self, name):
        self[name] = _FakeColl()


def test_search_evidence_sends_boundary_and_drops_leaks_returned_by_server():
    leak = {"_id": "late", "issuer": "WFZ", "available_at_ns": CUT_NS + 1_000_000_000}
    other = {"_id": "other", "issuer": "AMC", "available_at_ns": CUT_NS - 1}
    good = {"_id": "early", "issuer": "WFZ", "available_at_ns": CUT_NS - 1_000_000_000}
    db = _FakeDb()
    db["evidence_chunks"] = coll = _FakeColl(rows=[leak, other, good])
    out = ei.search_evidence(db, VEC, ["WFZ"], CUT)
    assert [r["_id"] for r in out] == ["early"]
    sent = coll.seen[0]
    assert "filter" in sent[0]["$vectorSearch"] and _boundary_ok(sent[1]["$match"], ["WFZ"])


def _ix(fields, queryable=True, typ="vectorSearch"):
    return {"name": "evidence_vs", "type": typ, "queryable": queryable, "status": "READY",
            "latestDefinition": {"fields": fields}}


def test_startup_check_accepts_full_index_and_rejects_q45_mutant():
    good = ei.index_definition(4)["fields"]
    db = _FakeDb()
    db["evidence_chunks"] = _FakeColl(indexes=[_ix(good)])
    assert ei.check_evidence_index(db) == []
    mutant = ei.index_definition(4, filter_fields=("issuer", "availability_basis"))["fields"]
    db["evidence_chunks"] = _FakeColl(indexes=[_ix(mutant)])
    probs = ei.check_evidence_index(db)
    assert probs and any("available_at_ns" in p for p in probs)
    db["evidence_chunks"] = _FakeColl(indexes=[])
    assert ei.check_evidence_index(db) == ["index evidence_vs missing on evidence_chunks"]
    db["evidence_chunks"] = _FakeColl(indexes=[_ix(good, queryable=False)])
    assert ei.check_evidence_index(db) and ei.check_evidence_index(db, require_queryable=False) == []
    db["evidence_chunks"] = _FakeColl(indexes=[_ix(good, typ="search")])
    assert any("vectorSearch" in p for p in ei.check_evidence_index(db))


def test_ensure_index_creates_vector_search_model_with_filter_fields():
    pytest.importorskip("pymongo")
    db = _FakeDb()
    assert ei.ensure_evidence_index(db, 1536) == "evidence_vs"
    model = db["evidence_chunks"].created[0]
    doc = model.document
    assert doc["name"] == "evidence_vs" and doc["type"] == "vectorSearch"
    fields = doc["definition"]["fields"]
    assert {"type": "vector", "path": "embedding", "numDimensions": 1536, "similarity": "cosine"} in fields
    assert {f["path"] for f in fields if f["type"] == "filter"} == {"issuer", "available_at_ns",
                                                                     "availability_basis"}


def test_lexical_pipeline_has_boundary_before_and_after():
    pipe = ei.build_lexical_pipeline("guidance raised", ["WFZ"], CUT)
    assert _boundary_ok(pipe[0]["$match"], ["WFZ"]) and _boundary_ok(pipe[1]["$match"], ["WFZ"])
    with pytest.raises(ValueError):
        ei.build_lexical_pipeline("  ", ["WFZ"], CUT)


def test_q45_lexical_fallback_on_mongomock_returns_only_the_earlier_chunk():
    mongomock = pytest.importorskip("mongomock")
    db = mongomock.MongoClient()["desk_decision"]
    common = {"issuer": "WFZ", "content_hash": "same", "text": "Guidance raised for the fourth quarter.",
              "availability_basis": "ISSUER", "embedding": VEC, "embedding_model": "m"}
    early = ei.put_chunk(db, source_version_id="a", span_start=0, span_end=10,
                         available_at=CUT - timedelta(seconds=1), **common)
    ei.put_chunk(db, source_version_id="b", span_start=0, span_end=10, available_at=CUT + timedelta(seconds=1),
                 **common)
    ei.put_chunk(db, source_version_id="c", span_start=0, span_end=10, available_at=CUT - timedelta(days=1),
                 **(common | {"issuer": "AMC"}))
    assert ei.put_chunk(db, source_version_id="a", span_start=0, span_end=10,
                        available_at=CUT - timedelta(seconds=1), **common) == early          # idempotent
    out = ei.search_evidence_lexical(db, "guidance raised", ["WFZ"], CUT)
    assert [r["_id"] for r in out] == [early]
    assert "embedding" not in out[0]
    stored = db["evidence_chunks"].find_one({"_id": early})
    assert int(stored["available_at_ns"]) == CUT_NS - 1_000_000_000
