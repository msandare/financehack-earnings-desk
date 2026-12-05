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
    for c in ["event_id", "ticker", "release_date", "planned_class", "timing_class", "S", "N", "S_minus_3",
              "partition", "early_close_flag", "data_quality_flags", "edgar_accession", "timing_basis", "notes"]:
        assert c in ev.columns
    assert ev["event_id"].is_unique


def test_partition_counts(ev):
    six = ev[ev["universe"] == "six"]
    assert len(six[six["window_partition"].isin(["train", "validation", "test"])]) == 71
    assert (ev["partition"] == "cohort").sum() == 35
    assert set(ev.loc[ev["partition"] == "dev", "event_id"]) == {"COST-2025-09-25", "TXN-2025-10-21", "NXPI-2025-10-27"}
    assert set(ev.loc[ev["partition"] == "prospective", "event_id"]) == {"AVGO-2026-12-09", "COST-2026-12-10"}


def test_known_facts(ev):
    e = ev.set_index("event_id")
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
    r = ok.set_index("event_id").loc["NXPI-2025-10-27"]
    assert abs(r["move_abs"] - abs(r["close_N"] / r["close_S"] - 1)) < 1e-12
    assert r["available_at"] == pd.Timestamp("2025-10-28 20:00", tz="UTC")
