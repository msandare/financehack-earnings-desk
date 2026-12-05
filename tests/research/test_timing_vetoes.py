"""T1 timing evidence, release class from own timestamp, SCHEDULE_REVISED (Q28), TIMING_UNRESOLVED."""
from datetime import date, time

import pandas as pd

from conftest import NXPI_Q3, TXN_Q3, build_store
from desk.research.extract import extract_t1
from desk.research.run import research_cutoff
from desk.research.timing import CALL_TIME_RE, call_class, call_time_et, release_class_from_instant, release_timing
from desk.research.tools import ResearchTools
from desk.research.vetoes import SCHEDULE_REVISED, TIMING_UNRESOLVED, research_vetoes, schedule_refresh


def test_class_boundaries():
    assert release_class_from_instant(pd.Timestamp("2026-10-21T20:00:00Z")) == "AMC"      # 16:00:00 ET
    assert release_class_from_instant(pd.Timestamp("2026-10-21T13:30:00Z")) == "INTRADAY"  # 09:30:00 ET
    assert release_class_from_instant(pd.Timestamp("2026-10-21T13:29:59Z")) == "BMO"
    assert release_class_from_instant(pd.Timestamp("2026-11-24T12:03:00Z")) == "BMO"      # after DST end


def test_nxpi_next_morning_filing_is_amc_on_dateline():
    rt = release_timing(pd.Timestamp("2025-10-28T10:41:31Z"), NXPI_Q3)
    assert (rt.release_date, rt.release_class, rt.basis) == (date(2025, 10, 27), "AMC", "DATELINE_PRIOR_DAY")
    rt = release_timing(pd.Timestamp("2025-10-21T20:05:00Z"), TXN_Q3)
    assert (rt.release_date, rt.release_class) == (date(2025, 10, 21), "AMC")


def test_call_time_parsing():
    m = CALL_TIME_RE.search("will host a conference call at 3:30 p.m. Central time today")
    assert call_time_et(m) == time(16, 30) and call_class(call_time_et(m)) == "AMC"
    m = CALL_TIME_RE.search("Conference Call Scheduled for Today at 10:00 am ET")
    assert call_time_et(m) == time(10, 0) and call_class(time(10, 0)) == "BMO"


def test_research_cutoff_is_0930_et_on_session():
    assert research_cutoff("2026-10-21") == pd.Timestamp("2026-10-21T13:30:00Z")   # EDT
    assert research_cutoff("2026-11-23") == pd.Timestamp("2026-11-23T14:30:00Z")   # EST after Nov 1


NOTICE_1 = ("SYNTHETIC FIXTURE. Acme Corp will report fourth quarter results after the market close on "
            "December 3, 2026; the conference call is at 5:00 p.m. ET.")
NOTICE_2 = ("SYNTHETIC FIXTURE. Acme Corp postpones its fourth quarter results release. Acme will now report "
            "results after the market close on December 10, 2026.")


def test_q28_afternoon_postponement_blocks_at_refresh_but_not_research():
    s = build_store([
        ("n1", "TXN", "advance_notice", "2026-11-20T13:00:00Z", NOTICE_1),
        ("n2", "TXN", "advance_notice", "2026-12-03T19:10:00Z", NOTICE_2),   # 14:10 ET
    ])
    t_r = pd.Timestamp("2026-12-03T14:30:00Z")
    t1, _ = extract_t1(ResearchTools(s, t_r), "TXN", date(2026, 12, 3), "AMC")
    assert t1.value == "CONFIRMED" and research_vetoes(t1, [], "2026-12-03", "AMC") == []
    t0 = pd.Timestamp("2026-12-03T20:45:00Z")
    assert schedule_refresh(s, "TXN", "2026-11-20T13:00:00Z", t0 - pd.Timedelta(seconds=60),
                            "2026-12-03", "AMC") == [SCHEDULE_REVISED]
    # before the superseding notice exists, the refresh is clean
    assert schedule_refresh(s, "TXN", "2026-11-20T13:00:00Z", pd.Timestamp("2026-12-03T19:00:00Z"),
                            "2026-12-03", "AMC") == []


def test_conflicting_issuer_timing_unresolved():
    bmo = "SYNTHETIC FIXTURE. Acme Corp will report results before the market opens on December 3, 2026."
    s = build_store([
        ("n1", "TXN", "advance_notice", "2026-11-20T13:00:00Z", NOTICE_1),
        ("n2", "TXN", "advance_notice", "2026-11-21T13:00:00Z", bmo),
    ])
    t1, _ = extract_t1(ResearchTools(s, pd.Timestamp("2026-12-02T14:30:00Z")), "TXN", date(2026, 12, 3), "AMC")
    codes = research_vetoes(t1, [], "2026-12-03", "AMC")
    assert TIMING_UNRESOLVED in codes and SCHEDULE_REVISED in codes


def test_third_party_news_never_confirms():
    s = build_store([("news-1", "TXN", "news", "2026-11-20T13:00:00Z",
                      "TI to report Q4 results on Dec 3 after the market close | preview")])
    t1, _ = extract_t1(ResearchTools(s, pd.Timestamp("2026-12-02T14:30:00Z")), "TXN", date(2026, 12, 3), "AMC")
    assert t1.value == "UNCONFIRMED"
    assert t1.detail["notices"] and t1.detail["notices"][0]["basis"] == "THIRD_PARTY"
