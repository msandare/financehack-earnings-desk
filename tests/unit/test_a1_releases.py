from datetime import date, datetime

from desk.providers.events.releases import resolve_filing
from desk.providers.events.sessions import ET


def _a(y, m, d, hh, mm):
    return datetime(y, m, d, hh, mm, tzinfo=ET)


def test_amc_agree():
    rd, cls, st, _ = resolve_filing(_a(2025, 10, 21, 16, 5), [(date(2025, 10, 21), "AMC")])
    assert (rd, cls, st) == (date(2025, 10, 21), "AMC", "OK")


def test_bmo_agree():
    rd, cls, st, _ = resolve_filing(_a(2025, 11, 20, 6, 58), [(date(2025, 11, 20), "BMO")])
    assert (rd, cls, st) == (date(2025, 11, 20), "BMO", "OK")


def test_nxpi_next_morning_filing_is_previous_session_amc():
    rd, cls, st, basis = resolve_filing(_a(2025, 10, 28, 6, 41), [(date(2025, 10, 27), "AMC")])
    assert (rd, cls, st) == (date(2025, 10, 27), "AMC", "OK")
    assert "upper bound" in basis


def test_next_day_intraday_filing_with_yahoo_prev_amc():  # COST 2022-03-04 pattern
    rd, cls, st, _ = resolve_filing(_a(2022, 3, 4, 12, 47), [(date(2022, 3, 3), "AMC")])
    assert (rd, cls, st) == (date(2022, 3, 3), "AMC", "OK")


def test_off_cycle_when_no_yahoo_date():
    rd, cls, st, _ = resolve_filing(_a(2026, 2, 11, 6, 30), [])
    assert st == "OFF_CYCLE" and rd is None


def test_disagreeing_class_is_ambiguous():
    rd, cls, st, _ = resolve_filing(_a(2023, 1, 24, 16, 22), [(date(2023, 1, 24), "BMO")])
    assert st == "AMBIGUOUS" and rd is None


def test_yahoo_earlier_than_filing_is_ambiguous():
    rd, cls, st, _ = resolve_filing(_a(2022, 10, 13, 17, 3), [(date(2022, 10, 11), "AMC")])
    assert st == "AMBIGUOUS"


def test_yahoo_later_than_filing_flagged_for_second_pass():
    rd, cls, st, _ = resolve_filing(_a(2024, 5, 30, 16, 26), [(date(2024, 6, 6), "BMO")])
    assert (rd, st) == (date(2024, 5, 30), "OK_YAHOO_DATE_ERROR")
