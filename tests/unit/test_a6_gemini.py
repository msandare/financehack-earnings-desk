"""Gemini provider against a fake transport (no network, no key, no spend)."""
import io
import json
import urllib.error
from datetime import date, datetime, timezone

import pandas as pd
import pytest

from desk.forecast import gemini as G
from desk.forecast.agent import SpendTracker
from desk.forecast.config import ForecastConfig
from desk.forecast.data import MoveStore
from desk.forecast.tools import Toolbox

CUT = datetime(2026, 10, 21, 19, 30, tzinfo=timezone.utc)


def _store():
    rows = [("TXN", date(2024 + j // 4, 1 + 3 * (j % 4), 20), 0.03 + 0.01 * (j % 3),
             datetime(2024 + j // 4, 1 + 3 * (j % 4), 21, 21, tzinfo=timezone.utc)) for j in range(11)]
    return MoveStore(pd.DataFrame(rows, columns=["ticker", "release_date", "move_abs", "available_at"]), "TEST")


def _ev(cut=CUT):
    return {"event_id": "TXN-2026Q3", "ticker": "TXN", "release_date": "2026-10-21", "planned_class": "AMC",
            "S": "2026-10-21", "N": "2026-10-22", "cutoff": cut.isoformat(), "issued_at": cut}


def _resp(out: dict, model="gemini-3.8-flash"):
    return {"status": "completed", "model": model,
            "steps": [{"type": "thought"}, {"type": "model_output", "content": [{"type": "text", "text": json.dumps(out)}]}],
            "usage": {"total_input_tokens": 10000, "total_output_tokens": 500, "total_thought_tokens": 1500}}


def _tb(tmp_path):
    cfg = ForecastConfig(lake_root=tmp_path / "lake", data_root=tmp_path)
    return cfg, Toolbox(cfg, "TXN", "TXN-2026Q3", CUT, _store(), {"evidence_id": "baseline:x"}, {"evidence_id": "im_f:x"})


def test_gemini_ok_cost_cache_and_citations(tmp_path):
    cfg, tb = _tb(tmp_path)
    out = {"status": "OK", "q10": 0.01, "q25": 0.025, "q50": 0.05, "q75": 0.08, "q90": 0.12, "p_exceed": 0.4,
           "evidence_ids": ["moves:TXN:TEST", "baseline:x", "news:999"], "rationale": "r"}
    calls = []
    spend = SpendTracker(15.0)
    res = G.run_gemini_agent(cfg, _ev(), tb, 0.07, spend, call=lambda text: calls.append(text) or _resp(out))
    f = res.forecast
    assert f.status == "OK" and f.model_id == "gemini-3.8-flash" and f.prompt_hash == G.PROMPT_HASH
    assert f.evidence_ids == ("baseline:x", "moves:TXN:TEST")       # unsupplied id dropped
    assert "MODEL_RETURNED=gemini-3.8-flash" in f.flags and f.contamination == "NONE"
    assert res.cost_usd == pytest.approx((10000 * 0.75 + 2000 * 3.75) / 1e6)
    assert "moves:TXN:TEST" in calls[0] and "<evidence>" in calls[0]
    cfg2, tb2 = _tb(tmp_path)
    res2 = G.run_gemini_agent(cfg2, _ev(), tb2, 0.07, spend, call=lambda text: pytest.fail("cache miss"))
    assert res2.cache_hit and res2.forecast.quantiles == f.quantiles


def test_gemini_contamination_and_mismatch_and_cap(tmp_path):
    cfg, tb = _tb(tmp_path)
    out = {"status": "OK", "q10": 0.01, "q25": 0.02, "q50": 0.03, "q75": 0.05, "q90": 0.08, "p_exceed": None,
           "evidence_ids": [], "rationale": ""}
    early = datetime(2026, 9, 30, 19, 30, tzinfo=timezone.utc)
    tb.cutoff = early
    res = G.run_gemini_agent(cfg, _ev(early), tb, None, SpendTracker(15.0), call=lambda t: _resp(out, "gemini-x"))
    assert res.forecast.contamination == "POSSIBLE" and "MODEL_MISMATCH" in res.forecast.flags
    cfg, tb = _tb(tmp_path / "b")
    res = G.run_gemini_agent(cfg, _ev(), tb, None, SpendTracker(0.05), call=lambda t: pytest.fail("over cap"))
    assert res.forecast is None and res.error == "SPEND_CAP_REACHED"


def test_call_interactions_retries_503_then_succeeds(monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "test-not-a-key")
    n = {"i": 0}

    class _R(io.BytesIO):
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    def opener(req, timeout):
        assert req.get_header("Api-revision") == G.API_REVISION and req.full_url == G.GEMINI_URL
        n["i"] += 1
        if n["i"] < 3:
            raise urllib.error.HTTPError(req.full_url, 503, "high demand", {}, io.BytesIO(b"high demand"))
        return _R(json.dumps(_resp({"status": "ABSTAIN"})).encode())

    resp = G.call_interactions("x", opener=opener, sleep=lambda s: None)
    assert n["i"] == 3 and G.first_text(resp) == '{"status": "ABSTAIN"}'
    with pytest.raises(G.GeminiError):
        G.call_interactions("x", opener=lambda req, timeout: (_ for _ in ()).throw(
            urllib.error.HTTPError(req.full_url, 400, "bad", {}, io.BytesIO(b"bad"))), sleep=lambda s: None)


def test_daily_quota_429_stops_all_calls(monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "test-not-a-key")
    monkeypatch.setitem(G._QUOTA, "exhausted", False)
    n = {"i": 0}

    def opener(req, timeout):
        n["i"] += 1
        raise urllib.error.HTTPError(req.full_url, 429, "rl", {},
                                     io.BytesIO(b'{"error":{"message":"limit: 20 requests per day"}}'))

    with pytest.raises(G.GeminiError, match="QUOTA_EXHAUSTED"):
        G.call_interactions("x", opener=opener, sleep=lambda s: None)
    with pytest.raises(G.GeminiError, match="QUOTA_EXHAUSTED"):
        G.call_interactions("x", opener=opener, sleep=lambda s: None)
    assert n["i"] == 1
