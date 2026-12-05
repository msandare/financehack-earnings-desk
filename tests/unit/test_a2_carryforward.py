"""Plan 6.3 price conversion and 6.4 carry-forward rules on synthetic records (Q33, Q34)."""
from datetime import date
from decimal import Decimal

import pandas as pd
import pytest

from desk.lake import api
from desk.lake.convert import INT64_MAX, nanos_to_decimal

DAY = "2026-03-10"  # regular full session (EDT)
OTHER = "2026-03-09"


def ts(day, hhmm):
    return pd.Timestamp(f"{day} {hhmm}", tz="America/New_York").tz_convert("UTC")


def _defs_df(ids, day):
    return pd.DataFrame({
        "ts_recv_ns": [ts(day, "06:30").value] * len(ids), "instrument_id": ids,
        "raw_symbol": [f"XYZ   260320{'C' if i % 2 else 'P'}00100000" for i in ids],
        "right": ["C" if i % 2 else "P" for i in ids], "strike": [Decimal("100")] * len(ids),
        "expiration": [date(2026, 3, 20)] * len(ids), "multiplier": [100] * len(ids),
        "multiplier_source": ["occ_standard_root"] * len(ids), "security_update_action": ["A"] * len(ids),
    })


def _rec(iid, t, bid, ask, bsz=5, asz=5):
    bn = None if bid is None else int(Decimal(bid) * 10**9)
    an = None if ask is None else int(Decimal(ask) * 10**9)
    return dict(instrument_id=iid, ts_recv_ns=t.value, bid_px_nanos=bn, ask_px_nanos=an,
                bid_px=nanos_to_decimal(bn), ask_px=nanos_to_decimal(an), bid_sz=bsz, ask_sz=asz)


@pytest.fixture
def lake(monkeypatch):
    defs = {DAY: _defs_df([1, 2, 3, 4, 5], DAY), OTHER: _defs_df([1, 2, 9], OTHER)}
    recs = {DAY: pd.DataFrame([
        _rec(1, ts(DAY, "15:40"), "2.40", "2.60"),
        _rec(2, ts(DAY, "15:44"), "2.30", "2.50", 3, 7),
        _rec(3, ts(DAY, "15:44"), "2.50", "2.40"),          # crossed -> inadmissible
        _rec(4, ts(DAY, "15:44"), None, "0.05", 0, 10),     # empty bid -> ZERO_BID_LEG
        _rec(5, ts(DAY, "09:30"), "1.00", "1.10"),          # frame ending at the open is pre-market
    ]).sort_values(["instrument_id", "ts_recv_ns"]).reset_index(drop=True),
        OTHER: pd.DataFrame([_rec(9, ts(OTHER, "15:59"), "1.00", "1.10")])}
    monkeypatch.setattr(api, "_defs", lambda tk, d: defs.get(d, pd.DataFrame()))
    monkeypatch.setattr(api, "_cbbo", lambda tk, d: recs.get(d, pd.DataFrame()))
    monkeypatch.setattr(api, "KNOWN_GAPS", [])
    return defs, recs


def test_price_conversion_exact_and_sentinel():
    assert nanos_to_decimal(2_400_000_000) == Decimal("2.4")
    assert nanos_to_decimal(1) == Decimal("1E-9")
    assert nanos_to_decimal(INT64_MAX) is None


def test_package_carry_forward(lake):
    q = api.package_quote("XYZ", 1, 2, ts(DAY, "15:45"))
    assert q.bid == Decimal("4.70") and q.ask == Decimal("5.10")
    assert (q.bid_size, q.ask_size) == (3, 5)
    assert q.time_since_last_record_s == 300  # staler leg recorded 15:40
    assert q.frame_end == ts(DAY, "15:45").to_pydatetime()


def test_record_after_k_not_used(lake):
    assert api.package_quote("XYZ", 1, 2, ts(DAY, "15:43")) is None  # leg 2 first record at 15:44
    assert api.leg_quote("XYZ", 2, ts(DAY, "15:43")).reason == "NO_RECORD"


def test_inadmissible_last_record(lake):
    assert api.leg_quote("XYZ", 3, ts(DAY, "15:45")).reason == "INADMISSIBLE_RECORD"
    assert api.leg_quote("XYZ", 4, ts(DAY, "15:45")).reason == "ZERO_BID_LEG"


def test_q33_gap_blocks_carry(lake):
    gap = [(ts(DAY, "15:41"), ts(DAY, "15:42"))]
    assert api.leg_quote("XYZ", 1, ts(DAY, "15:45"), gaps=gap).reason == "CF_GAP"
    assert api.leg_quote("XYZ", 2, ts(DAY, "15:45"), gaps=gap).ok  # record after the gap


def test_q33_no_carry_across_sessions_or_definitions(lake):
    # instrument 9 only defined on the previous day: no carry into DAY (definition interval + session)
    assert api.leg_quote("XYZ", 9, ts(DAY, "10:00")).reason == "NO_DEFINITION"
    # record at the 09:30 boundary belongs to the pre-open minute
    assert api.leg_quote("XYZ", 5, ts(DAY, "09:31")).reason == "CF_CROSS_SESSION"
    # boundary outside the session
    assert api.leg_quote("XYZ", 1, ts(DAY, "16:01")).reason == "OUTSIDE_SESSION"


def test_strict_degraded(lake, monkeypatch):
    monkeypatch.setattr(api, "DEGRADED_DAYS", {date(2026, 3, 10)})
    assert api.leg_quote("XYZ", 1, ts(DAY, "15:45")).ok
    assert api.leg_quote("XYZ", 1, ts(DAY, "15:45"), strict_degraded=True).reason == "CF_GAP"
    assert api.leg_quote("XYZ", 1, ts(DAY, "15:40"), strict_degraded=True).ok  # fresh record, no carry


def test_chain_at_filters(lake):
    ch = api.chain_at("XYZ", ts(DAY, "15:45"))
    assert sorted(ch["instrument_id"]) == [1, 2]


def test_naive_timestamp_rejected(lake):
    with pytest.raises(ValueError):
        api.leg_quote("XYZ", 1, pd.Timestamp("2026-03-10 19:45"))


def test_q34_zero_bid_leg_label(lake):
    assert api.package_quote("XYZ", 1, 4, ts(DAY, "15:45")) is None
    q, flag = api.package_quote_reason_exit("XYZ", 1, 4, ts(DAY, "15:45"))
    assert flag == "LABEL_ZERO_LEG" and q.bid == Decimal("2.40") and q.bid_size == 0
    q, flag = api.package_quote_reason_exit("XYZ", 1, 3, ts(DAY, "15:45"))
    assert q is None and flag == "P:INADMISSIBLE_RECORD"
