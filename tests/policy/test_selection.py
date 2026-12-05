"""7.1 contract selection: expiry rule, strike tie -> lower, fallbacks with skip reasons, spread filter, spot."""
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal as D

import pandas as pd

from desk.contracts.types import SpotQuote
from desk.policy import reasons as R
from desk.policy.selection import select_contracts
from desk.policy.timing import et_instant
from tests.policy.fakes import FakeLake, leg_row

T0 = et_instant(date(2025, 10, 27), "15:45")
N = date(2025, 10, 28)
EXP = date(2025, 10, 31)


def pair(iid, K, exp=EXP, cb=5.0, ca=5.2, pb=4.9, pa=5.1, **kw):
    return [leg_row(iid, "C", K, exp, cb, ca, **kw), leg_row(iid + 1, "P", K, exp, pb, pa, **kw)]


def lake(rows, spot="225.00"):
    return FakeLake({"X": pd.DataFrame(rows)}, {"X": spot})


def test_strike_tie_goes_to_lower():
    lk = lake(pair(1, 220) + pair(3, 230), spot="225.00")
    s = select_contracts(lk, "X", T0, N)
    assert s.reason is None and s.legs[0].strike == D("220.0")


def test_nearest_strike():
    s = select_contracts(lake(pair(1, 220) + pair(3, 225) + pair(5, 230), "226.40"), "X", T0, N)
    assert s.legs[0].strike == D("225.0") and s.legs[1].right == "P"


def test_fallback_next_two_with_skip_reasons_then_none():
    rows = (pair(1, 225, cb=0.0) + pair(3, 230, pa=4.0) + pair(5, 220, bsz=0) + pair(7, 235))
    s = select_contracts(lake(rows, "225.00"), "X", T0, N)
    # order by distance (tie lower): 225, 220, 230 -> all fail; 235 is the 4th and is NOT tried
    assert s.reason == R.NO_MATCHED_FRAME
    assert [(k.strike, k.reason) for k in s.skipped] == [
        (D("225.0"), R.SKIP_BID_NOT_POSITIVE), (D("220.0"), R.SKIP_SIZE_ZERO), (D("230.0"), R.SKIP_ASK_BELOW_BID)]


def test_fallback_succeeds_on_second():
    rows = pair(1, 225, cb=0.0) + pair(3, 230)
    s = select_contracts(lake(rows, "226.00"), "X", T0, N)
    assert s.reason is None and s.legs[0].strike == D("230.0")
    assert s.skipped[0].strike == D("225.0") and s.skipped[0].reason == R.SKIP_BID_NOT_POSITIVE


def test_missing_leg_is_skipped():
    rows = [leg_row(1, "C", 225, EXP, 5, 5.2)] + pair(3, 230)
    s = select_contracts(lake(rows, "225.00"), "X", T0, N)
    assert s.skipped[0].reason == R.SKIP_MISSING_LEG and s.legs[0].strike == D("230.0")


def test_expiry_strictly_after_N_and_within_21_days():
    rows = pair(1, 225, exp=N) + pair(3, 225, exp=date(2025, 11, 7)) + pair(5, 225, exp=date(2025, 10, 31))
    s = select_contracts(lake(rows), "X", T0, N)
    assert s.expiry == date(2025, 10, 31)
    s2 = select_contracts(lake(pair(1, 225, exp=N)), "X", T0, N)
    assert s2.reason == R.NO_EXPIRY
    s3 = select_contracts(lake(pair(1, 225, exp=date(2025, 11, 18))), "X", T0, N)   # 22 days after t0
    assert s3.reason == R.NO_EXPIRY
    s4 = select_contracts(lake(pair(1, 225, exp=date(2025, 11, 17))), "X", T0, N)   # 21 days: allowed
    assert s4.reason is None


def test_nonstandard_deliverable_ignored():
    rows = pair(1, 225, exp=date(2025, 10, 29), mult=106) + pair(3, 225)
    s = select_contracts(lake(rows), "X", T0, N)
    assert s.expiry == EXP
    assert select_contracts(lake(pair(1, 225, mult=106)), "X", T0, N).reason == R.NONSTANDARD_DELIVERABLE


def test_spread_filter_funded_and_label():
    # P0 = 10, s0 = 0.08 exactly -> funded
    ok = select_contracts(lake(pair(1, 225, cb=4.8, ca=5.2, pb=4.8, pa=5.2)), "X", T0, N)
    assert ok.s0 == D("0.08") and ok.funded_eligible and ok.reason is None
    # s0 = 0.10 -> EXCESS_SPREAD but label-eligible
    wide = select_contracts(lake(pair(1, 225, cb=4.75, ca=5.25, pb=4.75, pa=5.25)), "X", T0, N)
    assert wide.reason == R.EXCESS_SPREAD and wide.label_eligible and not wide.funded_eligible
    assert R.LABEL_SPREAD_ONLY in wide.flags
    # s0 = 0.30 -> neither
    vw = select_contracts(lake(pair(1, 225, cb=4.25, ca=5.75, pb=4.25, pa=5.75)), "X", T0, N)
    assert vw.reason == R.EXCESS_SPREAD and not vw.label_eligible


def test_no_spot_stale_or_future():
    rows = pair(1, 225)
    stale = SpotQuote("NXPI", T0 - timedelta(seconds=61), D("224.99"), D("225.01"), D("225"), "t")
    fut = SpotQuote("NXPI", T0 + timedelta(seconds=1), D("224.99"), D("225.01"), D("225"), "t")
    assert select_contracts(FakeLake({"X": pd.DataFrame(rows)}, {"X": stale}), "X", T0, N).reason == R.NO_SPOT
    assert select_contracts(FakeLake({"X": pd.DataFrame(rows)}, {"X": fut}), "X", T0, N).reason == R.NO_SPOT
    assert select_contracts(FakeLake({"X": pd.DataFrame(rows)}, {}), "X", T0, N).reason == R.NO_SPOT


def test_only_t0_frames_read():
    lk = lake(pair(1, 225))
    select_contracts(lk, "X", T0, N)
    assert all(ts == T0 for kind, _, ts in lk.calls if ts is not None)


def test_no_definition():
    assert select_contracts(FakeLake({}, {"X": "225"}), "X", T0, N).reason == R.NO_DEFINITION
