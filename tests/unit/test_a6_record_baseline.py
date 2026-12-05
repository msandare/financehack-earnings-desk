from dataclasses import FrozenInstanceError, replace
from datetime import datetime, timedelta, timezone
from decimal import Decimal

import numpy as np
import pandas as pd
import pytest

from desk.forecast.baseline import HistBaseline
from desk.forecast.data import MoveStore, session_s_n, t_f_for
from desk.forecast.record import canonical_json, deployable, make_forecast, sha256_hex, validate_quantiles

T = datetime(2026, 10, 21, 19, 30, tzinfo=timezone.utc)
GOOD = {0.10: 0.01, 0.25: 0.02, 0.50: 0.03, 0.75: 0.05, 0.90: 0.08}


def _mk(q, **kw):
    base = dict(event_id="E", source="AGENT", issued_at=T, quantiles=q, im_f=0.05, model_id="m",
                prompt_hash="p", contamination="NONE")
    base.update(kw)
    return make_forecast(**base)


def test_valid_record_frozen_and_ok():
    f = _mk(GOOD)
    assert f.status == "OK" and f.quantiles["0.50"] == Decimal("0.03000000")
    with pytest.raises(FrozenInstanceError):
        f.status = "INVALID"  # type: ignore[misc]


@pytest.mark.parametrize("q,reason", [
    ({**GOOD, 0.75: 0.02, 0.50: 0.04}, "CROSSING_QUANTILES"),
    ({**GOOD, 0.10: -0.01}, "NEGATIVE_QUANTILE"),
    ({**GOOD, 0.90: float("inf")}, "NON_FINITE_QUANTILE"),
    ({**GOOD, 0.50: float("nan")}, "NON_FINITE_QUANTILE"),
    ({0.1: 0.01, 0.5: 0.02, 0.9: 0.03}, "BAD_QUANTILE_KEYS"),
    (None, "MISSING_QUANTILES"),
])
def test_invalid_quantiles(q, reason):
    assert validate_quantiles(q) == (False, reason)
    f = _mk(q)
    assert f.status == "INVALID" and reason in f.flags and f.quantiles == {}


def test_q20_crossing_quantiles_substitute_baseline():
    bad = _mk({**GOOD, 0.25: 0.06})
    base = _mk(GOOD, source="HIST_BASELINE")
    used, substituted = deployable(bad, base)
    assert used is base and substituted
    used, substituted = deployable(_mk(GOOD), base)
    assert not substituted


def test_q26_seal_twice_identical_then_change():
    f1, f2 = _mk(GOOD), _mk(GOOD)
    assert sha256_hex(canonical_json(f1)) == sha256_hex(canonical_json(f2))
    f3 = _mk({**GOOD, 0.90: 0.081})
    assert sha256_hex(canonical_json(f3)) != sha256_hex(canonical_json(f1))
    assert f3.issued_at == f1.issued_at


def _store(rows):
    return MoveStore(pd.DataFrame(rows, columns=["ticker", "release_date", "move_abs", "available_at"]), "TEST")


def _synthetic():
    rng = np.random.default_rng(0)
    rows = []
    start = datetime(2021, 1, 15, 21, tzinfo=timezone.utc)
    for tk, scale in (("AAA", 0.03), ("BBB", 0.08), ("CCC", 0.05)):
        for j in range(20):
            d = start + timedelta(days=91 * j)
            rows.append((tk, d.date(), float(abs(rng.normal(0, scale))), d + timedelta(days=1)))
    return rows


def test_baseline_deterministic_and_formula():
    hb = HistBaseline(_store(_synthetic()))
    f1, i1 = hb.forecast("AAA-x", "AAA", T)
    f2, _ = HistBaseline(_store(list(reversed(_synthetic())))).forecast("AAA-x", "AAA", T)
    assert f1.status == "OK" and canonical_json(f1) == canonical_json(f2)
    assert i1.k_used == 12
    # Formula: issuer mean x pooled normalized quantile
    for lvl, pq in zip((0.10, 0.25, 0.50, 0.75, 0.90), i1.pool_quantiles):
        assert float(f1.quantiles[f"{lvl:.2f}"]) == pytest.approx(i1.hist_mean * pq, abs=1e-8)
    # issuer mean is the mean of the 12 most recent resolved moves
    rows = sorted([r for r in _synthetic() if r[0] == "AAA"], key=lambda r: r[1])[-12:]
    assert i1.hist_mean == pytest.approx(np.mean([r[2] for r in rows]))


def test_baseline_ignores_moves_not_yet_available():
    rows = _synthetic()
    cutoff = datetime(2023, 6, 1, 19, 30, tzinfo=timezone.utc)
    hb = HistBaseline(_store(rows))
    f_a, _ = hb.forecast("AAA-y", "AAA", cutoff)
    # Change every move that becomes available after the cutoff: forecast must not change
    rows2 = [(t, d, m * 7 if a > cutoff else m, a) for t, d, m, a in rows]
    f_b, _ = HistBaseline(_store(rows2)).forecast("AAA-y", "AAA", cutoff)
    assert canonical_json(f_a) == canonical_json(f_b)


def test_baseline_abstains_with_fewer_than_four():
    rows = [r for r in _synthetic() if r[0] != "AAA"] + [("AAA", datetime(2021, 1, 1).date(), 0.02,
                                                          datetime(2021, 1, 2, tzinfo=timezone.utc))] * 1
    f, inp = HistBaseline(_store(rows)).forecast("AAA-z", "AAA", T)
    assert f.status == "ABSTAIN" and "NO_HISTORY_SUPPORT" in f.flags


def test_session_and_tf():
    from datetime import date
    assert session_s_n(date(2026, 10, 21), "AMC") == (date(2026, 10, 21), date(2026, 10, 22))
    assert session_s_n(date(2026, 11, 2), "BMO") == (date(2026, 10, 30), date(2026, 11, 2))
    # DST ended Nov 1, 2026: 15:30 ET = 20:30 UTC after, 19:30 UTC before
    assert t_f_for(date(2026, 11, 3)).hour == 20 and t_f_for(date(2026, 10, 30)).hour == 19


def test_q25_shadow_skips_abstentions_and_reconciles():
    from desk.forecast.shadow import selection_counts, selection_inputs
    rows = pd.DataFrame([
        {"event_id": "A", "im_f": 0.05, "hist_median": 0.06, "agent_q50": 0.07, "agent_status": "OK"},
        {"event_id": "B", "im_f": 0.05, "hist_median": 0.03, "agent_q50": np.nan, "agent_status": "ABSTAIN"},
        {"event_id": "C", "im_f": 0.05, "hist_median": 0.05, "agent_q50": np.nan, "agent_status": "ABSTAIN"},
        {"event_id": "D", "im_f": np.nan, "hist_median": 0.05, "agent_q50": 0.09, "agent_status": "OK"},
    ])
    s = selection_inputs(rows, tau=1.0)
    c = selection_counts(s)
    assert c == {"n_events": 4, "always_buy_shared": 3, "hist_gated": 2, "agent_gated": 1, "agent_skipped_not_ok": 2}
    assert list(s["select_agent_gated"]) == [True, False, False, False]


def test_news_tool_excludes_post_cutoff_and_shifts_benzinga(tmp_path):
    import json
    from desk.forecast.config import ForecastConfig
    from desk.forecast.tools import Toolbox
    news = tmp_path / "finnhub" / "news"
    news.mkdir(parents=True)
    cut = datetime(2026, 10, 21, 19, 30, tzinfo=timezone.utc)
    arts = [
        {"id": 1, "datetime": int(cut.timestamp()) - 3600, "source": "Yahoo", "headline": "pre", "summary": ""},
        {"id": 2, "datetime": int(cut.timestamp()) + 1, "source": "Yahoo", "headline": "post", "summary": ""},
        # Benzinga stamps ET wall clock as UTC: 16:02 'UTC' is really 20:02 UTC -> after the cutoff
        {"id": 3, "datetime": int(datetime(2026, 10, 21, 16, 2, tzinfo=timezone.utc).timestamp()),
         "source": "Benzinga", "headline": "TXN Q3 EPS Beats", "summary": ""},
        {"id": 4, "datetime": int(cut.timestamp()) - 7200, "source": "Yahoo", "headline": "pre", "summary": "dup"},
    ]
    (news / "TXN_2026-10-21.json").write_text(json.dumps(arts))
    cfg = ForecastConfig(data_root=tmp_path, lake_root=tmp_path / "lake")
    tb = Toolbox(cfg, "TXN", "TXN-2026-10-21", cut, _store(_synthetic()), {}, {})
    got = tb.search_news("", 10)
    assert [a["news_id"] for a in got["articles"]] == ["news:1"]


def test_past_releases_tool_hides_unresolved():
    from desk.forecast.config import ForecastConfig
    from desk.forecast.tools import Toolbox
    rows = _synthetic()
    cut = datetime(2023, 6, 1, 19, 30, tzinfo=timezone.utc)
    tb = Toolbox(ForecastConfig(), "AAA", "AAA-1", cut, _store(rows), {}, {})
    got = tb.past_releases("AAA", 50)["releases"]
    assert got and all(datetime.fromisoformat(r["release_date"]) < datetime(2023, 6, 1) for r in got)
