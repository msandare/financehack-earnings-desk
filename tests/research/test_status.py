"""Q14 and status semantics: SOURCE_UNAVAILABLE (fetch failed) vs NO_MATCH (search done, nothing) vs UNKNOWN."""
import pandas as pd

from conftest import NO_GUIDE, TXN_Q3, build_store
from desk.research.extract import extract_g1
from desk.research.tools import NO_MATCH, SOURCE_UNAVAILABLE, ResearchTools, YouComNews

CUT = pd.Timestamp("2026-01-01T14:30:00Z")


def test_fetch_failure_is_source_unavailable():
    s = build_store([("src-txn", "TXN", "earnings_release", "2025-10-21T20:05:00Z", TXN_Q3)], corrupt={"src-txn"})
    f, _ = extract_g1(ResearchTools(s, CUT), "TXN")
    assert f.status == SOURCE_UNAVAILABLE


def test_completed_search_without_guidance_is_no_match():
    s = build_store([("src-tgt", "TGT", "earnings_release", "2025-11-19T12:00:00Z", NO_GUIDE)])
    f, claims = extract_g1(ResearchTools(s, CUT), "TGT")
    assert f.status == NO_MATCH and f.value is None and claims == []
    assert f.evidence_ids == ["src-tgt"]  # the scoped search is cited


def test_no_archived_release_is_source_unavailable():
    s = build_store([("src-txn", "TXN", "earnings_release", "2026-03-01T20:05:00Z", TXN_Q3)])
    f, _ = extract_g1(ResearchTools(s, CUT), "TXN")
    assert f.status == SOURCE_UNAVAILABLE


def test_only_off_cycle_release_is_no_match():
    off = "SYNTHETIC FIXTURE. Target announces executive leadership changes. MINNEAPOLIS, Feb 10, 2026."
    s = build_store([("src-off", "TGT", "earnings_release", "2025-12-01T20:05:00Z", off)])
    f, _ = extract_g1(ResearchTools(s, CUT), "TGT")
    assert f.status == NO_MATCH and f.evidence_ids == ["src-off"]


def test_cost_g1_unknown_by_rule():
    s = build_store([("src-txn", "TXN", "earnings_release", "2025-10-21T20:05:00Z", TXN_Q3)])
    f, _ = extract_g1(ResearchTools(s, CUT), "COST")
    assert (f.status, f.reason) == ("UNKNOWN", "NO_QUARTERLY_GUIDANCE")


def test_stale_prior_release_unknown():
    s = build_store([("src-txn", "TXN", "earnings_release", "2025-01-21T20:05:00Z", TXN_Q3)])
    f, _ = extract_g1(ResearchTools(s, CUT), "TXN", release_date=pd.Timestamp("2026-01-27").date())
    assert f.status == "UNKNOWN" and f.reason.startswith("STALE_PRIOR_RELEASE")


def test_conflicting_guidance_unknown():
    text = TXN_Q3 + " Correction: TI's fourth quarter outlook is for revenue in the range of $4.30 billion to $4.60 billion."
    s = build_store([("src-txn", "TXN", "earnings_release", "2025-10-21T20:05:00Z", text)])
    f, _ = extract_g1(ResearchTools(s, CUT), "TXN")
    assert (f.status, f.reason) == ("UNKNOWN", "CONFLICTING_GUIDANCE")


def test_news_provider_without_key_is_source_unavailable(monkeypatch):
    monkeypatch.delenv("YDC_API_KEY", raising=False)
    monkeypatch.delenv("YOUCOM_API_KEY", raising=False)
    s = build_store([("src-txn", "TXN", "earnings_release", "2025-10-21T20:05:00Z", TXN_Q3)])
    t = ResearchTools(s, CUT, news_providers=[YouComNews()])
    assert t.search_news("TI outlook", "TXN").status == SOURCE_UNAVAILABLE


def test_news_search_nothing_is_no_match():
    s = build_store([("src-txn", "TXN", "earnings_release", "2025-10-21T20:05:00Z", TXN_Q3)])
    assert ResearchTools(s, CUT).search_news("zebra", "TXN").status == NO_MATCH


def test_syndicated_story_one_evidence_family():
    head = "Peer wins single customer order | details"
    s = build_store([(f"news-{i}", "NXPI", "news", f"2025-10-2{i}T12:00:00Z", head) for i in range(5)])
    r = ResearchTools(s, CUT).search_news("customer order", "NXPI")
    assert len(r.items) == 1 and r.items[0].doc_id == "news-0"  # earliest copy kept


def test_d1_sales_disclosure():
    from desk.research.extract import extract_d1
    nov = ("SYNTHETIC FIXTURE. Costco Wholesale Corporation reports November sales results. Costco today reported net "
           "sales of $26.5 billion for the retail month of November, the four weeks ended November 30, 2025. Net sales "
           "for the first 12 weeks were $66.0 billion.")
    s = build_store([("m1", "COST", "monthly_sales_release", "2025-12-03T21:15:00Z", nov)])
    d1, claims = extract_d1(ResearchTools(s, pd.Timestamp("2025-12-11T14:30:00Z")), "COST",
                            pd.Timestamp("2025-09-25T20:15:00Z"))
    assert (d1.value, d1.status) == (1, "OBSERVED") and claims[0].verbatim_span.lower().startswith("net sales for the first 12")
    d1, _ = extract_d1(ResearchTools(s, pd.Timestamp("2025-12-03T14:30:00Z")), "COST", pd.Timestamp("2025-09-25T20:15:00Z"))
    assert (d1.value, d1.status) == (0, NO_MATCH)
