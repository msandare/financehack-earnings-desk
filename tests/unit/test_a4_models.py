"""A4 arithmetic: exact trimming (7.3), shrinkage (7.5), tau ties and median split, support rules (Q24), G1 residual."""
from datetime import datetime, timedelta, timezone
from decimal import Decimal as D

import pytest

from desk.models.pricing import (TrainingRow, fit_all, fit_challenger, fit_premium_only, fit_price_only,
                                 fit_research, predict_all, predict_binned, predict_price_only)
from desk.models.stats import median, shrink, shrink_residual, trim_count, trimmed_mean
from desk.policy import reasons as R

BASE_T = datetime(2025, 1, 1, 15, tzinfo=timezone.utc)


def rows(ys, ratios=None, g1s=None, im0s=None, policy="THROUGH"):
    out = []
    for i, y in enumerate(ys):
        out.append(TrainingRow(f"E{i:02d}", policy, D(str(y)), D("10"),
                               D(str(im0s[i])) if im0s else D("0.05"),
                               D(str(ratios[i])) if ratios else None,
                               D(str(g1s[i])) if g1s and g1s[i] is not None else None,
                               f"L{i}", BASE_T + timedelta(days=i)))
    return out


# ---------------------------------------------------------------- trimming

@pytest.mark.parametrize("n,g", [(1, 0), (9, 0), (10, 1), (19, 1), (20, 2), (29, 2), (30, 3), (48, 4)])
def test_trim_count(n, g):
    assert trim_count(n) == g


def test_trimmed_mean_n_below_10_is_mean():
    t = trimmed_mean([(f"e{i}", D(v)) for i, v in enumerate(["1", "2", "3", "100"])])
    assert t.g == 0 and t.retained == 4 and t.trimmed_mean == t.mean == D("26.5")
    assert t.median == D("2.5")


def test_trimmed_mean_n_10_removes_one_each_tail():
    vals = [D(x) for x in ["0.1", "0.5", "0.6", "0.7", "0.8", "0.9", "1.0", "1.1", "1.2", "9.0"]]
    t = trimmed_mean([(f"e{i}", v) for i, v in enumerate(vals)])
    assert t.g == 1 and t.retained == 8
    assert t.trimmed_mean == sum(vals[1:9]) / 8 == D("0.85")


def test_trimming_ties_broken_by_event_id():
    # 10 values, the two smallest tie; the lexicographically smaller event_id is trimmed
    pairs = [("b", D("0")), ("a", D("0"))] + [(f"z{i}", D(i + 1)) for i in range(8)]
    t = trimmed_mean(pairs)
    assert "a" not in t.retained_ids and "b" in t.retained_ids
    assert "z7" not in t.retained_ids


def test_median_even_odd():
    assert median([D(3), D(1), D(2)]) == D(2)
    assert median([D(4), D(1), D(2), D(3)]) == D("2.5")
    assert median([]) is None


def test_shrink_formula():
    assert shrink(4, D("1.2"), D("0.9"), 8) == (4 * D("1.2") + 8 * D("0.9")) / 12 == D("1.0")
    assert shrink_residual(8, D("0.1"), 8) == D("0.05")


# ---------------------------------------------------------------- PRICE_ONLY

def test_price_only_min_8_events():
    assert not fit_price_only(rows([1] * 7), "THROUGH")["supported"]
    a = fit_price_only(rows([1] * 7), "THROUGH")
    assert predict_price_only(a, D("10")).reason == R.INSUFFICIENT_SUPPORT
    b = fit_price_only(rows([0.5, 0.6, 0.7, 0.8, 0.9, 1.0, 1.1, 1.2]), "THROUGH")
    assert b["supported"] and D(b["y_hat"]) == D("0.85")
    assert predict_price_only(b, D("10")).value == D("8.500000")


def test_price_only_uses_trimmed_mean_not_median():
    ys = [0.1, 0.2, 0.3, 0.4, 0.5, 0.6, 0.7, 0.8, 0.9, 5.0, 6.0]   # n=11, g=1
    a = fit_price_only(rows(ys), "THROUGH")
    assert D(a["y_hat"]) == sum(D(str(y)) for y in ys[1:10]) / 9
    assert D(a["y_hat"]) != D(a["stats"]["median"])


def test_policy_filter_and_duplicate_rejected():
    r = rows([1] * 8) + rows([2] * 8, policy="RUNUP")
    assert fit_price_only(r, "THROUGH")["stats"]["n"] == 8
    with pytest.raises(ValueError):
        fit_price_only(rows([1] * 8) + rows([1]), "THROUGH")


# ---------------------------------------------------------------- CHALLENGER

def test_tau_is_median_and_tie_goes_high():
    ratios = [0.5, 0.8, 1.0, 1.0, 1.2, 1.5, 0.7, 1.0, 2.0, 0.6]   # sorted: .5 .6 .7 .8 1 1 1 1.2 1.5 2 -> tau=1.0
    ys = [0.8, 0.8, 1.1, 1.1, 1.2, 1.3, 0.7, 1.0, 1.4, 0.9]
    c = fit_challenger(rows(ys, ratios), "THROUGH")
    assert D(c["tau"]) == D("1.0")
    assert c["bins"]["HIGH"]["n"] == 6 and c["bins"]["LOW"]["n"] == 4        # three ties at 1.0 -> HIGH
    assert c["supported"]
    # shrinkage: y_hat_b = (n_b ybar_b + 8 ybar_all) / (n_b + 8), n_b retained
    yall = D(c["pooled"]["trimmed_mean"])
    hi = c["bins"]["HIGH"]
    assert D(c["y_hat"]["HIGH"]) == (hi["retained"] * D(hi["trimmed_mean"]) + 8 * yall) / (hi["retained"] + 8)
    base = fit_price_only(rows(ys, ratios), "THROUGH")
    p = predict_binned(c, base, D("10"), D("1.0"))
    assert p.detail["bin"] == "HIGH" and p.value == (D("10") * D(c["y_hat"]["HIGH"])).quantize(D("0.000001"))


def test_q24_bin_with_two_events_falls_back_to_baseline():
    ratios = [1, 1, 1, 1, 1, 1, 1, 1, 0.5, 0.6]   # tau = 1 -> LOW has 2
    ys = [1.0] * 8 + [0.5, 0.5]
    r = rows(ys, ratios)
    c = fit_challenger(r, "THROUGH")
    assert not c["supported"] and c["support_reason"] == R.NO_FEATURE_SUPPORT
    assert c["bin_counts"] == {"HIGH": 8, "LOW": 2}
    base = fit_price_only(r, "THROUGH")
    p = predict_binned(c, base, D("10"), D("0.5"))
    assert R.NO_FEATURE_SUPPORT in p.flags and p.value == predict_price_only(base, D("10")).value


def test_q24_tau_unchanged_by_label_changes():
    ratios = [0.5, 0.8, 1.0, 1.1, 1.2, 1.5, 0.7, 0.9, 2.0, 0.6]
    a = fit_challenger(rows([1.0] * 10, ratios), "THROUGH")
    b = fit_challenger(rows([0.1 * i for i in range(10)], ratios), "THROUGH")
    assert a["tau"] == b["tau"]
    assert a["training_row_hash"] == b["training_row_hash"]   # hash covers features + label ids


def test_challenger_needs_8_events_overall():
    c = fit_challenger(rows([1] * 7, [0.5, 0.6, 0.7, 1, 1.1, 1.2, 1.3]), "THROUGH")
    assert not c["supported"]


def test_missing_ratio_falls_back():
    r = rows([1.0] * 10, [0.5 + 0.1 * i for i in range(10)])
    c, base = fit_challenger(r, "THROUGH"), fit_price_only(r, "THROUGH")
    p = predict_binned(c, base, D("10"), None)
    assert R.NO_FEATURE_SUPPORT in p.flags and p.value == D("10.000000")


def test_premium_only_bins_on_im0():
    im0 = [0.03 + 0.002 * i for i in range(10)]
    p = fit_premium_only(rows([1.0] * 10, [1.0] * 10, im0s=im0), "THROUGH")
    assert D(p["tau"]) == (D(str(im0[4])) + D(str(im0[5]))) / 2 and p["feature_schema"] == "im0"


# ---------------------------------------------------------------- RESEARCH (9.4)

def test_research_residual_adjustment():
    ratios = [0.5 + 0.1 * i for i in range(12)]
    ys = [0.8, 0.9, 1.0, 0.85, 0.95, 1.05, 1.1, 1.2, 1.0, 1.15, 1.3, 1.25]
    g1s = [0.01, 0.05, 0.02, 0.06, 0.03, 0.07, 0.04, 0.08, 0.02, 0.09, 0.03, 0.10]
    r = rows(ys, ratios, g1s)
    b = fit_all(r, "THROUGH")
    res = b["RESEARCH"]
    assert res["supported"] and set(res["adjust"]) == {"HIGH", "LOW"}
    st = res["bins"]["HIGH"]
    assert D(res["adjust"]["HIGH"]) == st["retained"] * D(st["trimmed_mean"]) / (st["retained"] + 8)
    out = predict_all(b, D("10"), D("0.05"), D("1.5"), D("0.09"))
    chal_yhat = D(out["CHALLENGER"].detail["y_hat"])
    assert out["RESEARCH"].value == (D("10") * (chal_yhat + D(res["adjust"]["HIGH"]))).quantize(D("0.000001"))
    # G1 unknown (COST) -> challenger value with NO_FEATURE_SUPPORT
    out2 = predict_all(b, D("10"), D("0.05"), D("1.5"), None)
    assert out2["RESEARCH"].value == out2["CHALLENGER"].value and R.NO_FEATURE_SUPPORT in out2["RESEARCH"].flags


def test_research_unsupported_with_few_g1():
    ratios = [0.5 + 0.1 * i for i in range(12)]
    g1s = [0.01, 0.02, None, None, None, None, None, None, None, None, None, None]
    b = fit_all(rows([1.0] * 12, ratios, g1s), "THROUGH")
    assert not b["RESEARCH"]["supported"]


def test_label_cutoff_refusal():
    b = fit_all(rows([1.0] * 10, [0.5 + 0.1 * i for i in range(10)]), "THROUGH")
    lc = datetime.fromisoformat(b["PRICE_ONLY"]["label_cutoff"])
    out = predict_all(b, D("10"), D("0.05"), D("1"), None, t0=lc)
    assert all(p.reason == R.LABEL_NOT_AVAILABLE for p in out.values())
    out = predict_all(b, D("10"), D("0.05"), D("1"), None, t0=lc + timedelta(seconds=1))
    assert out["PRICE_ONLY"].value is not None


def test_artifacts_deterministic():
    r = rows([1.0] * 10, [0.5 + 0.1 * i for i in range(10)])
    a, b = fit_all(r, "THROUGH"), fit_all(list(reversed(r)), "THROUGH")
    assert {k: v["model_id"] for k, v in a.items()} == {k: v["model_id"] for k, v in b.items()}


def test_q36_premium_noise_only_premium_matches_challenger():
    """Labels depend only on entry-premium noise; ratio = hist/im0 with constant hist -> both bin identically."""
    import random
    from desk.models.pricing import heldout_mae
    rnd = random.Random(7)

    def mk(n, off):
        out = []
        for i in range(n):
            noise = D(str(round(rnd.uniform(-0.3, 0.3), 4)))
            im0 = D("0.05") * (1 + noise)
            ratio = D("0.04") / im0                                  # history constant: no signal
            y = D("0.9") - D("0.5") * noise                          # premium noise drives y
            out.append(TrainingRow(f"E{off + i:03d}", "THROUGH", y, D("10"), im0, ratio, None, f"L{off + i}",
                                   BASE_T + timedelta(days=off + i)))
        return out
    b = fit_all(mk(40, 0), "THROUGH")
    m = heldout_mae(b, mk(30, 100))
    assert m["PREMIUM_ONLY"]["mae"] == m["CHALLENGER"]["mae"]
    assert D(m["CHALLENGER"]["mae"]) < D(m["PRICE_ONLY"]["mae"])
