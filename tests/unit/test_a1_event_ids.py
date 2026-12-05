"""A1 event-id rules (pure; no data needed)."""
from datetime import date

import pytest

from desk.providers.events.event_ids import assign_event_ids, fiscal_quarter, legacy_event_id


@pytest.mark.parametrize("issuer,rd,eid,fp", [
    ("NXPI", date(2025, 10, 27), "NXPI-2025Q3", "Q3 2025"),
    ("NXPI", date(2026, 2, 3), "NXPI-2025Q4", "Q4 2025"),
    ("TXN", date(2026, 1, 27), "TXN-2025Q4", "Q4 2025"),
    ("TXN", date(2025, 4, 23), "TXN-2025Q1", "Q1 2025"),
    ("ADI", date(2026, 2, 18), "ADI-2026Q1", "Q1 2026"),
    ("ADI", date(2025, 11, 25), "ADI-2025Q4", "Q4 2025"),
    ("WMT", date(2026, 2, 19), "WMT-2026Q4", "Q4 2026"),
    ("WMT", date(2026, 5, 14), "WMT-2027Q1", "Q1 2027"),
    ("WMT", date(2026, 11, 19), "WMT-2027Q3", "Q3 2027"),
    ("TGT", date(2026, 3, 4), "TGT-2025Q4", "Q4 2025"),
    ("TGT", date(2026, 11, 18), "TGT-2026Q3", "Q3 2026"),
    ("COST", date(2025, 9, 25), "COST-2025Q4", "Q4 2025"),
    ("COST", date(2026, 3, 5), "COST-2026Q2", "Q2 2026"),
    ("COST", date(2026, 5, 28), "COST-2026Q3", "Q3 2026"),
    ("COST", date(2026, 12, 10), "COST-2027Q1", "Q1 2027"),
    ("AVGO", date(2026, 12, 9), "AVGO-2026Q4", "Q4 2026"),
])
def test_known_fiscal_calendars(issuer, rd, eid, fp):
    got = assign_event_ids([(issuer, rd)])[(issuer, rd)]
    assert (got["event_id"], got["fiscal_period"], got["approx"]) == (eid, fp, False)
    assert got["legacy_event_id"] == legacy_event_id(issuer, rd) == f"{issuer}-{rd:%Y-%m-%d}"


def test_cohort_quarter_of_release_minus_25_days_flagged():
    assert fiscal_quarter("NKE", date(2026, 10, 1)) == (2026, 3, True)   # 2026-09-06 -> Q3
    assert fiscal_quarter("MSFT", date(2026, 1, 20)) == (2025, 4, True)  # 2025-12-26 -> Q4 2025


def test_cohort_collision_bumped_and_unique():
    rows = [("XYZ", date(2026, 4, 28)), ("XYZ", date(2026, 7, 20))]  # both -> 2026Q2 by the 25-day rule
    m = assign_event_ids(rows)
    assert m[rows[0]]["event_id"] == "XYZ-2026Q2" and m[rows[1]]["event_id"] == "XYZ-2026Q3"


def test_known_issuer_collision_raises():
    with pytest.raises(ValueError):
        assign_event_ids([("TXN", date(2026, 1, 5)), ("TXN", date(2026, 3, 30))])
