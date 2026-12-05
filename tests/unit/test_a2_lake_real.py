"""Integration checks on the real lake (skipped when not built)."""
from decimal import Decimal

import pandas as pd
import pytest

from desk.lake import api
from desk.lake.convert import partition_path

pytestmark = pytest.mark.skipif(not partition_path("cbbo-1m", "NXPI", "2025-10-27").exists(), reason="lake not built")


def test_nxpi_gate_trace():
    from desk.lake.gate import main
    assert main() == 0


def test_spot_parity_close_to_close():
    t = pd.Timestamp("2025-10-27 15:59", tz="America/New_York").tz_convert("UTC")
    sq = api.spot_at("NXPI", t)
    assert sq.source == "parity_cbbo1m" and sq.bid <= sq.mid <= sq.ask
    close = api.daily_close("NXPI", "2025-10-27")
    assert abs(sq.mid / close - 1) < Decimal("0.01")


def test_definitions_ids_are_per_day():
    a = api.definitions("NXPI", "2025-10-27")
    b = api.definitions("NXPI", "2025-10-28")
    sym = "NXPI  251031C00220000"
    assert api.instrument_for_symbol("NXPI", sym, "2025-10-27") != api.instrument_for_symbol("NXPI", sym, "2025-10-28")
    assert (a["multiplier"] == 100).all() and len(b) > 0


def test_verify_manifest():
    from desk.lake.verify import verify
    assert verify().ok
