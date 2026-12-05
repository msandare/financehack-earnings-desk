from datetime import date

import pytest

from desk.providers.events.check import boundary_cases
from desk.providers.events.sessions import (classify_release, decision_session, et_instant, is_early_close,
                                            prev_session, reaction_session, window_for_planned)


@pytest.mark.parametrize("name,got,exp", boundary_cases(), ids=[c[0] for c in boundary_cases()])
def test_q09_and_3_6_boundary_cases(name, got, exp):
    assert got == exp


def test_early_closes_2026():
    assert is_early_close(date(2026, 11, 27))
    assert is_early_close(date(2026, 12, 24))
    assert not is_early_close(date(2026, 11, 25))


def test_s_minus_k_skips_holidays():
    # S = Tue 2026-01-20 (after MLK) -> S-1 = Fri 01-16
    assert prev_session(date(2026, 1, 20)) == date(2026, 1, 16)
    assert prev_session(date(2026, 1, 20), 3) == date(2026, 1, 14)


def test_naive_instant_rejected():
    from datetime import datetime
    with pytest.raises(ValueError):
        classify_release(datetime(2026, 1, 5, 16, 0))


def test_bmo_previous_session_and_n_same_day():
    w = window_for_planned(date(2025, 11, 20), "BMO")  # WMT Thu BMO
    assert (w.S, w.N) == (date(2025, 11, 19), date(2025, 11, 20))
    assert w.through_supported and w.runup_supported


def test_amc_s_n_utc_instants():
    t0 = et_instant(date(2025, 10, 27), __import__("datetime").time(15, 45))
    assert t0.isoformat() == "2025-10-27T19:45:00+00:00"
