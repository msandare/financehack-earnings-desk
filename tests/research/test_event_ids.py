"""Event ids are opaque: a regenerated run under new ids replaces the rows of the legacy ids they supersede."""
import pandas as pd

from desk.research.config import ResearchPaths
from desk.research.run import _merge_write, replaced_ids


def test_new_ids_replace_legacy_rows(tmp_path):
    paths = ResearchPaths(data_root=tmp_path / "raw", lake_root=tmp_path / "lake")
    (paths.lake_root / "calendar").mkdir(parents=True)
    pd.DataFrame({"event_id": ["NXPI-2025Q3"], "legacy_event_id": ["NXPI-2025-10-27"]}).to_parquet(
        paths.lake_root / "calendar" / "event_id_map.parquet")
    out = tmp_path / "features.parquet"
    pd.DataFrame({"event_id": ["NXPI-2025-10-27", "TXN-2025-10-21"], "policy": ["THROUGH"] * 2, "v": [1, 2]}
                 ).to_parquet(out)
    events = pd.DataFrame({"event_id": ["NXPI-2025Q3"], "ticker": ["NXPI"]})   # no legacy column: map is used
    ids = replaced_ids(events, paths)
    assert ids == {"NXPI-2025Q3", "NXPI-2025-10-27"}
    new = pd.DataFrame({"event_id": ["NXPI-2025Q3"], "policy": ["THROUGH"], "v": [3]})
    got = _merge_write(new, out, ids, ["event_id", "policy"])
    assert sorted(got["event_id"]) == ["NXPI-2025Q3", "TXN-2025-10-21"]   # untouched events survive


def test_legacy_column_on_calendar(tmp_path):
    paths = ResearchPaths(data_root=tmp_path, lake_root=tmp_path)
    ev = pd.DataFrame({"event_id": ["WMT-FY2026Q3"], "legacy_event_id": ["WMT-2025-11-20"]})
    assert replaced_ids(ev, paths) == {"WMT-FY2026Q3", "WMT-2025-11-20"}
