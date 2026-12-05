import math

import pandas as pd
import pytest

from desk.forecast.scoring import cluster_bootstrap_mean, interval_score, paired_difference, per_event_scores, wis

Q = {0.10: 0.01, 0.25: 0.02, 0.50: 0.03, 0.75: 0.05, 0.90: 0.08}


def test_interval_score_hand_cases():
    assert interval_score(0.02, 0.05, 0.03, 0.5) == pytest.approx(0.03)
    assert interval_score(0.02, 0.05, 0.10, 0.5) == pytest.approx(0.03 + 4 * 0.05)
    assert interval_score(0.01, 0.08, 0.0, 0.2) == pytest.approx(0.07 + 10 * 0.01)


@pytest.mark.parametrize("y,expected", [
    # y above all: (0.5*0.07 + 0.1*(0.07+10*0.02) + 0.25*(0.03+4*0.05)) / 2.5
    (0.10, (0.035 + 0.027 + 0.0575) / 2.5),
    # y at the median, inside both intervals: widths only
    (0.03, (0.0 + 0.1 * 0.07 + 0.25 * 0.03) / 2.5),
    # y = 0 below all
    (0.0, (0.015 + 0.1 * 0.17 + 0.25 * 0.11) / 2.5),
    # y between Q0.75 and Q0.90: only the 50% interval is missed
    (0.06, (0.5 * 0.03 + 0.1 * 0.07 + 0.25 * (0.03 + 4 * 0.01)) / 2.5),
])
def test_wis_hand_cases(y, expected):
    assert wis(Q, y) == pytest.approx(expected, abs=1e-12)


def test_wis_values():
    assert wis(Q, 0.10) == pytest.approx(0.0478)
    assert wis(Q, 0.03) == pytest.approx(0.0058)
    assert wis(Q, 0.0) == pytest.approx(0.0238)


def test_point_mass_wis_is_half_abs_error_over_norm():
    q = {k: 0.04 for k in Q}
    assert wis(q, 0.10) == pytest.approx((0.5 * 0.06 + 0.1 * 10 * 0.06 + 0.25 * 4 * 0.06) / 2.5)


def test_cluster_bootstrap_deterministic_and_clustered():
    v = [1.0, 1.0, -1.0, 3.0]
    c = ["d1", "d1", "d2", "d3"]
    r1 = cluster_bootstrap_mean(v, c, resamples=500)
    r2 = cluster_bootstrap_mean(v, c, resamples=500)
    assert r1 == r2
    assert r1["n_clusters"] == 3 and r1["mean"] == pytest.approx(1.0)
    assert r1["lo"] <= r1["mean"] <= r1["hi"]


def test_paired_difference_and_coverage():
    fc = pd.DataFrame([
        {"event_id": "A", "source": "AGENT", "status": "OK", "q10": .01, "q25": .02, "q50": .03, "q75": .05, "q90": .08, "im_f": .04, "p_exceed": .5},
        {"event_id": "A", "source": "HIST_BASELINE", "status": "OK", "q10": .0, "q25": .01, "q50": .02, "q75": .03, "q90": .04, "im_f": .04, "p_exceed": None},
        {"event_id": "B", "source": "AGENT", "status": "ABSTAIN", "q10": None, "q25": None, "q50": None, "q75": None, "q90": None, "im_f": None, "p_exceed": None},
        {"event_id": "B", "source": "HIST_BASELINE", "status": "OK", "q10": .01, "q25": .02, "q50": .03, "q75": .05, "q90": .08, "im_f": None, "p_exceed": None},
    ])
    oc = pd.DataFrame([{"event_id": "A", "move_abs": 0.03, "release_date": "2026-10-21"},
                       {"event_id": "B", "move_abs": 0.10, "release_date": "2026-10-22"}])
    sc = per_event_scores(fc, oc)
    assert set(sc["source"]) == {"AGENT", "HIST_BASELINE"}
    a = sc[(sc.source == "AGENT")].iloc[0]
    assert a.cover50 == 1.0 and a.cover80 == 1.0 and a.brier == pytest.approx(0.25)
    pdiff = paired_difference(sc, resamples=200)
    assert pdiff["n"] == 1
    assert pdiff["mean"] == pytest.approx(wis(Q, 0.03) - wis({0.1: 0, 0.25: .01, 0.5: .02, 0.75: .03, 0.9: .04}, 0.03))
