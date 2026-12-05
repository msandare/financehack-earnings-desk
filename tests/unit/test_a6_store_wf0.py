"""A6 contract integration: contract MoveForecast records, the load_move_forecasts factory, WF-0 expected WIS,
prospective relabel-reseal. No lake data needed (tmp paths); the real-lake check skips when the lake is absent."""
import json
from datetime import datetime, timezone
from decimal import Decimal

import pandas as pd
import pytest

from desk.contracts.config import load_config
from desk.contracts.enums import ForecastSource, ForecastStatus
from desk.contracts.fixture import load_fixture
from desk.contracts.types import QUANTILE_KEYS, MoveForecast
from desk.forecast.config import ForecastConfig, default_lake_root
from desk.forecast.record import IssuedForecast, canonical_json, from_canonical, make_forecast, sha256_hex, to_row
from desk.forecast.scoring import wis, wis_by_source, wis_exact
from desk.forecast.store import load_issued_forecasts, load_move_forecasts, move_forecasts_path

T = datetime(2026, 10, 21, 19, 30, tzinfo=timezone.utc)
GOOD = {0.10: 0.01, 0.25: 0.02, 0.50: 0.03, 0.75: 0.05, 0.90: 0.08}


def _mk(eid="NXPI-2025Q3", source="AGENT", q=GOOD, **kw):
    return make_forecast(event_id=eid, source=source, issued_at=T, quantiles=q, im_f=kw.pop("im_f", 0.05),
                         model_id="m", prompt_hash="p", contamination="NONE", **kw)


def test_record_is_contract_type():
    f = _mk(flags=("K=12",))
    assert isinstance(f, IssuedForecast) and isinstance(f.record, MoveForecast)
    assert f.source is ForecastSource.AGENT and f.status is ForecastStatus.OK
    assert tuple(f.quantiles) == QUANTILE_KEYS and f.flags == ("K=12",)
    assert f.forecast_id.startswith("mf-")
    back = from_canonical(canonical_json(f))
    assert back == f
    # im_f None is allowed by the contract; recorded as missing, never imputed
    assert _mk(im_f=None).im_f is None


def test_wf0_expected_wis_exact():
    fx = load_fixture("WF-0")
    exp = fx.expected["wis"]
    m = {lab["event_id"]: Decimal(lab["m"]) for lab in fx.expected["labels"]}
    by = {str(f.source): f for f in fx.move_forecasts}
    assert wis_exact(by["AGENT"].quantiles, m["WFZ-2025Q3"]) == Decimal(exp["AGENT"])
    assert wis_exact(by["HIST_BASELINE"].quantiles, m["WFZ-2025Q3"]) == Decimal(exp["HIST_BASELINE"])
    rep = wis_by_source(fx.move_forecasts, m)
    assert rep["AGENT"] == Decimal(exp["AGENT"]) and rep["HIST_BASELINE"] == Decimal(exp["HIST_BASELINE"])
    assert rep["paired_diff"] == Decimal(exp["paired_diff"])
    # the float scorer used by the cohort report agrees
    assert wis({float(k): float(v) for k, v in by["AGENT"].quantiles.items()}, 0.06) == pytest.approx(0.0109, abs=1e-15)


def test_wf0_records_roundtrip_through_parquet_factory(tmp_path):
    fx = load_fixture("WF-0")
    out = tmp_path / "forecast"
    out.mkdir()
    rows = [to_row(IssuedForecast(f, ("WF0",))) for f in fx.move_forecasts]
    pd.DataFrame(rows).to_parquet(out / "move_forecasts.parquet", index=False)
    cfg = load_config().with_overrides({"forecast": {"lake_root": str(tmp_path)}})
    assert move_forecasts_path(cfg) == out / "move_forecasts.parquet"
    got = load_move_forecasts(cfg)
    from desk.forecast.record import decode_record
    from desk.contracts.canonical import to_jsonable
    want = [decode_record(to_jsonable(f)) for f in fx.move_forecasts]
    assert sorted(got, key=lambda f: str(f.source)) == sorted(want, key=lambda f: str(f.source))
    assert all(type(f) is MoveForecast for f in got)
    assert {f.flags for f in load_issued_forecasts(cfg)} == {("WF0",)}


def test_factory_env_lake_root(tmp_path, monkeypatch):
    for v in ("LAKE_ROOT", "DESK_LAKE_ROOT"):
        monkeypatch.delenv(v, raising=False)
    monkeypatch.setenv("DESK_LAKE_DIR", str(tmp_path))
    assert default_lake_root() == tmp_path
    with pytest.raises(FileNotFoundError):
        load_move_forecasts(load_config())
    (tmp_path / "forecast").mkdir()
    pd.DataFrame([to_row(_mk()), to_row(_mk(source="HIST_BASELINE"))]).to_parquet(
        tmp_path / "forecast" / "move_forecasts.parquet", index=False)
    got = load_move_forecasts(load_config())
    assert {str(f.source) for f in got} == {"AGENT", "HIST_BASELINE"} and got[0].event_id == "NXPI-2025Q3"


def test_relabel_reseal_keeps_old_file_and_issued_at(tmp_path):
    from desk.forecast.prospective import relabel_sealed, seal
    cfg = ForecastConfig(lake_root=tmp_path, data_root=tmp_path)
    old = _mk(eid="AVGO-2026-12-09", source="HIST_BASELINE", flags=("PROSPECTIVE",))
    s_old = seal(cfg, old)
    now = datetime(2026, 12, 5, 17, 10, tzinfo=timezone.utc)
    r = relabel_sealed(cfg, "AVGO-2026-12-09", "AVGO-2026Q4", "HIST_BASELINE", now=now)
    assert r["status"] == "RELABELED" and r["relabel_of"] == s_old["sha256"]
    d = tmp_path / "forecast" / "prospective"
    assert sha256_hex((d / "AVGO-2026-12-09__HIST_BASELINE.json").read_text()) == s_old["sha256"]
    new = from_canonical((d / "AVGO-2026Q4__HIST_BASELINE.json").read_text())
    assert new.event_id == "AVGO-2026Q4" and new.issued_at == old.issued_at and new.quantiles == old.quantiles
    assert f"RELABEL_OF_SHA256={s_old['sha256']}" in new.flags and "LEGACY_EVENT_ID=AVGO-2026-12-09" in new.flags
    hashes = (d / "HASHES.txt").read_text()
    assert s_old["sha256"] in hashes and r["sha256"] in hashes
    # write-once: second call returns the same hash
    assert relabel_sealed(cfg, "AVGO-2026-12-09", "AVGO-2026Q4", "HIST_BASELINE")["sha256"] == r["sha256"]


@pytest.mark.skipif(not move_forecasts_path().exists(), reason="no local lake (CI)")
def test_real_lake_factory_loads():
    got = load_move_forecasts(load_config())
    assert got and all(isinstance(f, MoveForecast) for f in got)
    assert {str(f.source) for f in got} <= {"AGENT", "HIST_BASELINE"}
    assert len({(f.event_id, str(f.source), f.model_id) for f in got}) == len(got)
