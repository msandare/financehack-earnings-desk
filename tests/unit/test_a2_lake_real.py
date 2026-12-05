"""Integration checks on the real lake (skipped when the lake / raw data are absent, e.g. in CI)."""
from datetime import date
from decimal import Decimal

import pandas as pd
import pytest

from desk.lake.paths import DATA_ROOT, calendar_dir, quotes_dir

LAKE_OK = (quotes_dir() / "cbbo1m" / "ticker=NXPI" / "day=2025-10-27" / "part.parquet").exists() \
    and (calendar_dir() / "events.parquet").exists()
DATA_OK = DATA_ROOT.is_dir()
pytestmark = pytest.mark.skipif(not (LAKE_OK and DATA_OK), reason="lake not built / DESK_DATA_ROOT absent")


def test_nxpi_gate_trace():
    from desk.lake.gate import main
    assert main() == 0


def test_spot_parity_close_to_close():
    from desk.lake import api
    t = pd.Timestamp("2025-10-27 15:59", tz="America/New_York").tz_convert("UTC")
    sq = api.spot_at("NXPI", t)
    assert sq.feed == "parity_cbbo1m" and sq.issuer == "NXPI" and sq.bid <= sq.mid <= sq.ask
    close = api.daily_close("NXPI", "2025-10-27")
    assert abs(sq.mid / close - 1) < Decimal("0.01")


def test_definitions_ids_are_per_day():
    from desk.lake import api
    a = api.definitions("NXPI", "2025-10-27")
    b = api.definitions("NXPI", "2025-10-28")
    sym = "NXPI  251031C00220000"
    assert api.instrument_for_symbol("NXPI", sym, "2025-10-27") != api.instrument_for_symbol("NXPI", sym, "2025-10-28")
    assert (a["multiplier"] == 100).all() and len(b) > 0


def test_factories_g2_legs():
    from desk.contracts.clock import et
    from desk.contracts.config import load_config
    from desk.contracts.enums import LegQuoteStatus
    from desk.contracts.types import Leg
    from desk.lake.sources import open_bar_source, open_quote_source

    cfg = load_config()
    qs = open_quote_source(cfg)
    call = Leg("NXPI  251031C00220000", 989883697, "C", Decimal("220"), date(2025, 10, 31), 100)
    put = Leg("NXPI  251031P00220000", 989877091, "P", Decimal("220"), date(2025, 10, 31), 100)
    for lg in (call, put):
        q = qs.leg_quote(lg, et(date(2025, 10, 27), "15:45"))
        assert q is not None and q.status is LegQuoteStatus.OK and q.instrument_id == lg.instrument_id
    ex = qs.leg_quote(call, et(date(2025, 10, 28), "10:01"))
    assert ex is not None and ex.instrument_id == 989877251  # re-mapped by raw_symbol on N
    assert open_bar_source(cfg).close("NXPI", date(2025, 10, 28)) is not None


def test_verify_manifest():
    from desk.lake.verify import verify
    assert verify().ok
