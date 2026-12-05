"""Claude urllib provider (fake transport), merge-not-replace of AGENT model rows, per-model scoring."""
import io
import json
import urllib.error
from datetime import date, datetime, timezone

import numpy as np
import pandas as pd
import pytest

from desk.forecast import claude as C
from desk.forecast import gemini as G
from desk.forecast.agent import SpendTracker
from desk.forecast.config import ForecastConfig
from desk.forecast.data import MoveStore
from desk.forecast.record import make_forecast, to_row
from desk.forecast.runner import merge_forecast_rows
from desk.forecast.scoring import comparison_markdown, model_comparison
from desk.forecast.tools import Toolbox

CUT = datetime(2026, 10, 21, 19, 30, tzinfo=timezone.utc)
OUT = {"status": "OK", "q10": 0.01, "q25": 0.025, "q50": 0.05, "q75": 0.08, "q90": 0.12, "p_exceed": 0.4,
       "evidence_ids": ["moves:TXN:TEST", "news:999"], "rationale": "r"}


def _store():
    rows = [("TXN", date(2024 + j // 4, 1 + 3 * (j % 4), 20), 0.03 + 0.01 * (j % 3),
             datetime(2024 + j // 4, 1 + 3 * (j % 4), 21, 21, tzinfo=timezone.utc)) for j in range(11)]
    return MoveStore(pd.DataFrame(rows, columns=["ticker", "release_date", "move_abs", "available_at"]), "TEST")


def _ev(cut=CUT):
    return {"event_id": "TXN-2026Q3", "ticker": "TXN", "release_date": "2026-10-21", "planned_class": "AMC",
            "S": "2026-10-21", "N": "2026-10-22", "cutoff": cut.isoformat(), "issued_at": cut}


def _tb(tmp_path, cut=CUT):
    cfg = ForecastConfig(lake_root=tmp_path / "lake", data_root=tmp_path)
    return cfg, Toolbox(cfg, "TXN", "TXN-2026Q3", cut, _store(), {"evidence_id": "baseline:x"}, {"evidence_id": "im_f:x"})


def _resp(out=OUT, stop="end_turn", model="claude-opus-5-5"):
    return {"model": model, "stop_reason": stop, "_structured": True,
            "content": [{"type": "thinking", "thinking": ""}, {"type": "text", "text": json.dumps(out) if out else ""}],
            "usage": {"input_tokens": 10000, "output_tokens": 1000}}


class _R(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def test_claude_ok_same_prompt_hash_as_gemini_cost_and_cache(tmp_path):
    cfg, tb = _tb(tmp_path)
    texts = []
    res = C.run_claude_agent(cfg, _ev(), tb, 0.07, SpendTracker(20.0), call=lambda t: texts.append(t) or _resp())
    f = res.forecast
    assert f.status == "OK" and f.model_id == "claude-opus-5-5" and f.source == "AGENT"
    assert f.prompt_hash == G.PROMPT_HASH and f.contamination == "NONE"
    assert f.evidence_ids == ("moves:TXN:TEST",) and "MODEL_RETURNED=claude-opus-5-5" in f.flags
    assert res.cost_usd == pytest.approx((10000 * 4 + 1000 * 20) / 1e6)
    # identical evidence/input as the Gemini provider would send
    _, tb2 = _tb(tmp_path)
    b = G.assemble_evidence(tb2)
    b["_ids"] = sorted(tb2.seen_ids)
    assert texts[0] == G.build_input(_ev(), b)
    _, tb3 = _tb(tmp_path)
    res2 = C.run_claude_agent(cfg, _ev(), tb3, 0.07, SpendTracker(20.0), call=lambda t: pytest.fail("cache miss"))
    assert res2.cache_hit and res2.forecast.quantiles == f.quantiles


def test_claude_refusal_is_abstain_and_contamination(tmp_path):
    early = datetime(2026, 6, 30, 19, 30, tzinfo=timezone.utc)
    cfg, tb = _tb(tmp_path, early)
    res = C.run_claude_agent(cfg, _ev(early), tb, None, SpendTracker(20.0), call=lambda t: _resp(None, "refusal"))
    assert res.forecast.status == "ABSTAIN" and "REFUSAL" in res.forecast.flags
    assert res.forecast.contamination == "POSSIBLE"
    cfg, tb = _tb(tmp_path / "b")
    res = C.run_claude_agent(cfg, _ev(), tb, None, SpendTracker(0.2), call=lambda t: pytest.fail("over cap"))
    assert res.error == "SPEND_CAP_REACHED"


def test_call_messages_body_headers_retry_and_format_fallback(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-not-a-key")
    seen = []

    def opener(req, timeout):
        body = json.loads(req.data)
        seen.append(body)
        assert req.full_url == C.CLAUDE_URL and req.get_header("Anthropic-version") == "2023-06-01"
        assert not {"temperature", "top_p", "thinking"} & set(body)
        assert body["output_config"]["effort"] == "medium" and body["model"] == "claude-opus-5-5"
        if len(seen) == 1:
            raise urllib.error.HTTPError(req.full_url, 529, "overloaded", {}, io.BytesIO(b"overloaded"))
        if len(seen) == 2:
            raise urllib.error.HTTPError(req.full_url, 400, "bad", {}, io.BytesIO(b"output_config.format unsupported"))
        return _R(json.dumps(_resp()).encode())

    resp = C.call_messages("x", opener=opener, sleep=lambda s: None)
    assert "format" in seen[0]["output_config"] and "format" not in seen[2]["output_config"]
    assert resp["_structured"] is False and json.loads(C.response_text(resp))["q50"] == 0.05


def _rows(model, source="AGENT", events=("A", "B")):
    t = datetime(2026, 10, 21, 19, 30, tzinfo=timezone.utc)
    out = []
    for e in events:
        f = make_forecast(event_id=e, source=source, issued_at=t, im_f=0.05, model_id=model, prompt_hash="p",
                          contamination="NONE", quantiles={0.1: 0.01, 0.25: 0.02, 0.5: 0.03, 0.75: 0.05, 0.9: 0.08})
        out.append({**to_row(f), "t_f_utc": pd.Timestamp(t)})
    return out


def test_merge_keeps_other_model_rows(tmp_path):
    p = tmp_path / "move_forecasts.parquet"
    pd.DataFrame(_rows("HIST_BASELINE-v1", "HIST_BASELINE") + _rows("gemini-3.8-flash", events=("A",))).to_parquet(p)
    new = pd.DataFrame(_rows("HIST_BASELINE-v1", "HIST_BASELINE") + _rows("claude-opus-5-5"))
    merged, kept = merge_forecast_rows(p, new)
    assert kept == 1 and len(merged) == 5
    assert sorted(merged[merged.source == "AGENT"]["model_id"]) == ["claude-opus-5-5"] * 2 + ["gemini-3.8-flash"]
    # re-running the same model replaces its own rows, never duplicates them
    merged.to_parquet(p)
    again, _ = merge_forecast_rows(p, new)
    assert len(again) == 5


def test_model_comparison_per_model_and_pairs():
    fc = pd.DataFrame(_rows("HIST_BASELINE-v1", "HIST_BASELINE", ("A", "B", "C"))
                      + _rows("gemini-3.8-flash", events=("A",)) + _rows("claude-opus-5-5", events=("A", "B", "C")))
    oc = pd.DataFrame({"event_id": ["A", "B", "C"], "move_abs": [0.03, 0.10, 0.01],
                       "release_date": ["2026-10-01", "2026-10-02", "2026-10-02"]})
    rep = model_comparison(fc, oc, resamples=200, seed=1)
    n = {s["source"]: s["n"] for s in rep["summary"]}
    assert n == {"HIST_BASELINE": 3, "gemini-3.8-flash": 1, "claude-opus-5-5": 3}
    pairs = {(p["a"], p["b"]): p for p in rep["paired"]}
    assert pairs[("gemini-3.8-flash", "HIST_BASELINE")]["n"] == 1
    assert pairs[("claude-opus-5-5", "HIST_BASELINE")]["n"] == 3
    cg = [p for k, p in pairs.items() if set(k) == {"claude-opus-5-5", "gemini-3.8-flash"}]
    assert cg and cg[0]["n"] == 1 and np.isclose(cg[0]["mean"], 0.0)
    assert "| claude-opus-5-5 | 3 |" in comparison_markdown(rep)


def test_seal_names_per_model():
    from desk.forecast.prospective import seal_name
    assert seal_name("AVGO-2026Q4", "HIST_BASELINE") == "AVGO-2026Q4__HIST_BASELINE.json"
    assert seal_name("AVGO-2026Q4", "AGENT", "claude-opus-5-5") == "AVGO-2026Q4__AGENT_claude-opus-5-5.json"
