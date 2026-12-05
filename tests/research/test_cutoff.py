"""Q07: a document available one second after the cutoff is rejected by every retrieval path for this
decision and visible to the next; feature hashes differ."""
import pandas as pd
import pytest

from conftest import TXN_Q3, build_store
from desk.research.extract import extract_g1
from desk.research.store import CutoffViolation, DocumentStore
from desk.research.tools import ResearchTools, SOURCE_UNAVAILABLE

CUTOFF = pd.Timestamp("2026-01-27T14:30:00Z")
FUTURE = (CUTOFF + pd.Timedelta(seconds=1)).isoformat()

POSITIVE_FUTURE = ("SYNTHETIC FIXTURE. TI reports Q4 2025 results. DALLAS (Jan. 27, 2026) Record quarter. TI's first "
                   "quarter outlook is for revenue in the range of $5.00 billion to $5.10 billion.")


@pytest.fixture
def store():
    return build_store([
        ("src-old", "TXN", "earnings_release", "2025-10-21T20:05:00Z", TXN_Q3),
        ("src-future", "TXN", "earnings_release", FUTURE, POSITIVE_FUTURE),
        ("news-future", "TXN", "news", FUTURE, "TI record quarter beats | revenue outlook raised strongly"),
        ("news-at-cutoff", "TXN", "news", CUTOFF.isoformat(), "TI record quarter at cutoff | revenue outlook"),
        ("news-old", "TXN", "news", "2026-01-20T12:00:00Z", "TI earnings preview | revenue outlook"),
    ])


def test_future_doc_rejected_by_every_path(store):
    t = ResearchTools(store, CUTOFF)
    assert "src-future" not in [d.doc_id for d in t.list_documents("TXN")]
    assert "src-future" not in [d.doc_id for d in t.list_documents("TXN", ["earnings_release"])]
    assert isinstance(t.get_document("src-future"), type(t.get_document("nope")))
    assert t.get_document("src-future").status == SOURCE_UNAVAILABLE
    hits = t.search_documents("record quarter revenue outlook", "TXN").items
    assert all(h.doc_id != "src-future" for h in hits)
    news = t.search_news("record quarter revenue outlook", "TXN").items
    ids = {h.doc_id for h in news}
    assert "news-future" not in ids and "news-at-cutoff" not in ids  # news: published strictly before cutoff
    assert "news-old" in ids
    assert all(d.available_at <= CUTOFF for d in t.list_documents("TXN"))
    assert all(c.max_available_at is None or pd.Timestamp(c.max_available_at) <= CUTOFF for c in t.log)


def test_future_doc_visible_to_next_decision_and_feature_hash_differs(store):
    f_now, _ = extract_g1(ResearchTools(store, CUTOFF), "TXN")
    f_next, _ = extract_g1(ResearchTools(store, CUTOFF + pd.Timedelta(seconds=1)), "TXN")
    assert f_now.detail["prior_release_doc"] == "src-old"
    assert f_next.detail["prior_release_doc"] == "src-future"
    assert f_now.value != f_next.value


def test_every_call_logged_with_max_timestamp(store):
    t = ResearchTools(store, CUTOFF, job_id="j1")
    t.list_documents("TXN", ["earnings_release"])
    t.search_documents("revenue", "TXN")
    t.search_news("revenue", "TXN")
    t.past_releases("TXN")
    t.peer_releases("NXPI")
    assert [c.tool for c in t.log] == ["list_documents", "search_documents", "search_news", "past_releases",
                                       "peer_releases"]
    assert t.log[0].max_available_at == pd.Timestamp("2025-10-21T20:05:00Z").isoformat()
    assert all(c.cutoff == CUTOFF.isoformat() for c in t.log)
    # documents use available_at <= cutoff; an item exactly at the cutoff is the max a call may return
    t.list_documents("TXN")
    assert t.log[-1].max_available_at == CUTOFF.isoformat()


def test_cutoff_is_immutable(store):
    t = ResearchTools(store, CUTOFF)
    with pytest.raises(AttributeError):
        t.cutoff = CUTOFF + pd.Timedelta(days=30)


def test_storage_layer_recheck_raises():
    rows = pd.DataFrame({"available_at": [CUTOFF + pd.Timedelta(seconds=1)]})
    with pytest.raises(CutoffViolation):
        DocumentStore._check(rows, CUTOFF)


def test_bm25_idf_ignores_future_documents(store):
    """Ranking statistics come only from eligible documents, so a future doc cannot shift scores."""
    a = ResearchTools(store, CUTOFF).search_documents("outlook revenue", "TXN").items
    s2 = build_store([("src-old", "TXN", "earnings_release", "2025-10-21T20:05:00Z", TXN_Q3)])
    b = ResearchTools(s2, CUTOFF).search_documents("outlook revenue", "TXN").items
    assert [(h.doc_id, h.score) for h in a] == [(h.doc_id, h.score) for h in b]


def test_past_releases_only_labels_resolved_before_cutoff():
    s = build_store([
        ("r1", "TXN", "earnings_release", "2025-07-22T20:03:00Z", TXN_Q3.replace("Q3 2025", "Q2 2025")),
        ("r2", "TXN", "earnings_release", "2025-10-21T20:05:00Z", TXN_Q3),
    ])
    moves = pd.DataFrame({"ticker": ["TXN", "TXN"], "release_date": ["2025-07-22", "2025-10-21"],
                          "move_abs": [0.13, 0.05],
                          "available_at": pd.to_datetime(["2025-07-23T20:00:00Z", "2025-10-22T20:00:00Z"])})
    # decision on 2025-10-22 at 15:45 ET: r2's reaction move closes at 16:00 that day -> not visible (Q35)
    t = ResearchTools(s, pd.Timestamp("2025-10-22T19:45:00Z"), resolved_moves=moves)
    rel = {r["release_date"]: r for r in t.past_releases("TXN")}
    assert rel["2025-07-22"]["move_abs"] == 0.13
    assert rel["2025-10-21"]["move_abs"] is None


def test_news_timestamp_rule_benzinga_txn_example():
    """A6 finding: Benzinga 'Texas Instruments Q3 EPS $2.62 Beats' is stamped 16:02 'UTC' on 2026-10-21 but the
    release was 20:01 UTC. Corrected available_at must be after the release and after t0 (15:45 ET = 19:45 UTC)."""
    from desk.research.index import news_available_at
    at, basis = news_available_at("Benzinga", 1792598536)
    assert at == pd.Timestamp("2026-10-21T20:02:16Z") and basis == "PROVIDER_PUBLISH_TIME_ET_CORRECTED"
    assert at > pd.Timestamp("2026-10-21T19:45:00Z")
    # EST period: +5 h
    assert news_available_at("Benzinga", int(pd.Timestamp("2026-01-27T16:00:00Z").timestamp()))[0] == \
        pd.Timestamp("2026-01-27T21:00:00Z")
    assert news_available_at("Yahoo", 1792616160)[0] == pd.Timestamp("2026-10-21T20:56:00Z")
    assert news_available_at("ChartMill", 1792664941)[0] == pd.Timestamp("2026-10-22T10:29:01Z") + pd.Timedelta(hours=5)


def test_benzinga_outcome_story_not_visible_before_release():
    from desk.research.index import news_available_at
    at, _ = news_available_at("Benzinga", 1792598536)
    s = build_store([("news-bz", "TXN", "news", at.isoformat(),
                      "Texas Instruments Q3 EPS $2.62 Beats $2.41 Estimate | sales beat")])
    t = ResearchTools(s, pd.Timestamp("2026-10-21T19:45:00Z"))
    assert t.search_news("Texas Instruments EPS beats", "TXN").items == []
