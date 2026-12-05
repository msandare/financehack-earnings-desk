"""Checks on the built calendar artifacts (skipped when the lake has not been built)."""
from datetime import date

import pandas as pd
import pytest

from desk.lake.paths import calendar_dir

EV = calendar_dir() / "events.parquet"
pytestmark = pytest.mark.skipif(not EV.exists(), reason="run `python -m desk.providers.events build` first")


@pytest.fixture(scope="module")
def ev():
    return pd.read_parquet(EV)


def test_schema(ev):
    for c in ["event_id", "legacy_event_id", "fiscal_period", "fiscal_flags", "ticker", "release_date", "planned_class", "timing_class", "S", "N", "S_minus_3",
              "partition", "early_close_flag", "data_quality_flags", "edgar_accession", "timing_basis", "notes"]:
        assert c in ev.columns
    assert ev["event_id"].is_unique


def test_partition_counts(ev):
    six = ev[ev["universe"] == "six"]
    assert len(six[six["window_partition"].isin(["train", "validation", "test"])]) == 71
    assert (ev["partition"] == "cohort").sum() == 35
    assert set(ev.loc[ev["partition"] == "dev", "event_id"]) == {"COST-2025Q4", "TXN-2025Q3", "NXPI-2025Q3"}
    assert set(ev.loc[ev["partition"] == "prospective", "event_id"]) == {"AVGO-2026Q4", "COST-2027Q1"}


def test_known_facts(ev):
    e = ev.set_index("legacy_event_id")
    assert "COST-2024-06-06" not in e.index and "COST-2024-05-30" in e.index
    assert "TGT-2026-02-11" not in e.index  # off-cycle pre-announcement
    n = e.loc["NXPI-2025-10-27"]
    assert (n["planned_class"], n["S"], n["N"], n["S_minus_3"]) == ("AMC", date(2025, 10, 27), date(2025, 10, 28), date(2025, 10, 22))
    assert "DEGRADED_2025-10-22" in n["data_quality_flags"]
    assert "DEGRADED_2025-10-22" in e.loc["TXN-2025-10-21", "data_quality_flags"]
    w = e.loc["WMT-2026-11-19"]
    assert (w["planned_class"], w["S"], w["N"]) == ("BMO", date(2026, 11, 18), date(2026, 11, 19))
    for tk, cls in {"COST": "AMC", "TXN": "AMC", "NXPI": "AMC", "WMT": "BMO", "TGT": "BMO", "ADI": "BMO"}.items():
        sub = ev[(ev["ticker"] == tk) & (ev["window_partition"].isin(["train", "validation", "test"]))]
        assert (sub["planned_class"] == cls).all(), tk


def test_history_supports_ratio_feature(ev):
    six = ev[(ev["universe"] == "six") & (ev["release_date"] < date(2024, 1, 1))]
    assert six.groupby("ticker").size().min() >= 8


def test_resolved_moves():
    p = calendar_dir() / "resolved_moves.parquet"
    if not p.exists():
        pytest.skip("moves not built")
    m = pd.read_parquet(p)
    ok = m[m["status"] == "OK"]
    assert (ok["move_abs"] >= 0).all()
    r = ok.set_index("event_id").loc["NXPI-2025Q3"]
    assert r["legacy_event_id"] == "NXPI-2025-10-27"
    assert abs(r["move_abs"] - abs(r["close_N"] / r["close_S"] - 1)) < 1e-12
    assert r["available_at"] == pd.Timestamp("2025-10-28 20:00", tz="UTC")


def test_event_id_map_matches_events(ev):
    p = calendar_dir() / "event_id_map.parquet"
    assert p.exists()
    m = pd.read_parquet(p)
    assert m["event_id"].is_unique and m["legacy_event_id"].is_unique
    j = ev.merge(m, on="legacy_event_id", suffixes=("", "_map"))
    assert len(j) == len(ev) and (j["event_id"] == j["event_id_map"]).all()
    assert (ev.loc[ev["universe"] == "cohort", "fiscal_flags"] == "FISCAL_PERIOD_APPROX").all()
    assert (ev.loc[ev["universe"] == "six", "fiscal_flags"] == "").all()


def test_load_calendar_factory_contains_g2_event():
    from desk.contracts.config import load_config
    from desk.contracts.enums import Partition, ReleaseClass, TimingClass
    from desk.contracts.types import PlannedEvent
    from desk.providers.events.calendar import load_calendar

    cal = load_calendar(load_config())
    train = cal.events([Partition.TRAIN])
    assert all(isinstance(e, PlannedEvent) and e.partition is Partition.TRAIN for e in train)
    nx = [e for e in train if e.event_id == "NXPI-2025Q3"]
    assert len(nx) == 1
    e = nx[0]
    assert (e.fiscal_period, e.planned_class, e.timing_class) == ("Q3 2025", ReleaseClass.AMC, TimingClass.INFERRED)
    assert (e.planned_s, e.planned_n, e.runup_s_minus_3) == (date(2025, 10, 27), date(2025, 10, 28), date(2025, 10, 22))
    assert e.notice_id is None and e.notice_available_at is None
    assert {x.event_id for x in cal.events(["prospective"])} == {"AVGO-2026Q4", "COST-2027Q1"}
    assert len(cal.events(["shared"])) == 35 == len(cal.events(["cohort"]))
    assert cal.event("NXPI-2025-10-27") == e
