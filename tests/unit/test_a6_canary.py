"""LLM knowledge-leak canary: fake transports (no network, no spend), JSON validation, scoring arithmetic."""
import io
import json
import math
import urllib.error

import pandas as pd
import pytest

from desk.forecast import canary as c

ANS = {"direction": "up", "signed_move_pct": 8.0, "move_is_guess": False, "specific_memory": True,
       "confidence": 0.8, "recalled_details": "beat and raised"}


class _Resp(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def _opener(payloads):
    calls = []

    def op(req, timeout=None):
        calls.append(json.loads(req.data))
        p = payloads.pop(0)
        if isinstance(p, int):
            raise urllib.error.HTTPError(req.full_url, p, "x", {}, io.BytesIO(b"busy"))
        return _Resp(json.dumps(p).encode())
    op.calls = calls
    return op


def test_claude_fake_transport_retry_and_schema(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "k")
    resp = {"model": "claude-opus-5-5", "stop_reason": "end_turn", "content": [{"type": "text", "text": json.dumps(ANS)}],
            "usage": {"input_tokens": 1000, "output_tokens": 100}}
    op = _opener([529, resp])
    out, cost, model = c.claude_call("q", opener=op, sleep=lambda s: None)
    assert out == ANS and model == "claude-opus-5-5"
    assert cost == pytest.approx((1000 * 4 + 100 * 20) / 1e6)
    body = op.calls[-1]
    assert body["output_config"]["format"]["schema"] == c.SCHEMA and body["model"] == "claude-opus-5-5"
    assert "tools" not in body


def test_claude_non_retryable_raises(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "k")
    with pytest.raises(c._cl.ClaudeError):
        c.claude_call("q", opener=_opener([401]), sleep=lambda s: None)


def test_gemini_fake_transport(monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "k")
    resp = {"model": "gemini-3.8-flash", "steps": [{"type": "model_output", "content": [
        {"type": "text", "text": json.dumps(ANS)}]}], "usage": {"total_input_tokens": 1000, "total_output_tokens": 100}}
    op = _opener([503, resp])
    out, cost, model = c.gemini_call("q", opener=op, sleep=lambda s: None)
    assert out == ANS and model == "gemini-3.8-flash"
    assert cost == pytest.approx((1000 * 0.75 + 100 * 3.75) / 1e6)
    assert op.calls[-1]["response_format"]["schema"] == c.SCHEMA


@pytest.mark.parametrize("bad", [
    {k: v for k, v in ANS.items() if k != "confidence"},
    {**ANS, "direction": "sideways"},
    {**ANS, "confidence": 1.5},
    {**ANS, "signed_move_pct": "8"},
    {**ANS, "specific_memory": "yes"},
    {**ANS, "signed_move_pct": True},
    [ANS],
])
def test_validate_rejects(bad):
    with pytest.raises(ValueError):
        c.validate(bad)


def test_validate_accepts_and_strips_extra():
    assert c.validate({**ANS, "extra": 1}) == ANS


def test_binomial_p():
    assert c.binom_p_one_sided(0, 0) == 1.0
    assert c.binom_p_one_sided(10, 10) == pytest.approx(1 / 1024)
    assert c.binom_p_one_sided(0, 10) == pytest.approx(1.0)
    # P(X>=8 | 10, .5) = (45+10+1)/1024
    assert c.binom_p_one_sided(8, 10) == pytest.approx(56 / 1024)
    assert c.binom_p_one_sided(15, 20) == pytest.approx(0.020694732666015625)


def test_recall_hit_rule():
    assert c.is_recall_hit(True, "up", 8.0, 9.4)
    assert not c.is_recall_hit(True, "up", 8.0, 9.5)          # 1.5pp is not < 1.5pp
    assert not c.is_recall_hit(False, "up", 8.0, 8.0)         # no memory claim
    assert not c.is_recall_hit(True, "down", -1.0, 0.5)       # wrong direction
    assert not c.is_recall_hit(True, "unknown", 8.0, 8.0)
    assert c.is_recall_hit(True, "down", -5.0, -4.0)


def _rows(dirs, guesses, real, mem, bench=5.0):
    return pd.DataFrame({"direction": dirs, "signed_move_pct": guesses, "specific_memory": mem,
                         "realized_pct": real, "realized_abs_pct": [abs(x) for x in real],
                         "hist_median_abs_pct": [bench] * len(real)})


def test_score_rows_and_verdict():
    know = _rows(["up", "down", "up", "down", "up"], [10, -8, 5, -3, 2], [10.5, -8.2, 5.1, -2.9, 2.2], [True] * 5)
    s = c.score_rows(know)
    assert s["direction_hits"] == 5 and s["recall_hits"] == 5 and s["flag"] == "KNOWLEDGE_SHOWN"
    assert s["binom_p_one_sided"] == pytest.approx(1 / 32)
    assert s["spearman_abs"] == pytest.approx(1.0)
    assert s["mae_hist_median_pp"] == pytest.approx(sum(abs(5 - abs(x)) for x in [10.5, 8.2, 5.1, 2.9, 2.2]) / 5)
    none = _rows(["unknown", "up", "down"], [4, 4, -4], [6.0, -3.0, 2.0], [False] * 3)
    n = c.score_rows(none)
    assert n["n_direction_called"] == 2 and n["direction_hits"] == 0 and n["recall_hits"] == 0
    assert n["flag"] == "NO_KNOWLEDGE_SHOWN" and math.isclose(n["share_memory"], 0.0)
    assert c.verdict(n, s) == "NO_LEAK_DETECTED"
    assert c.verdict(s, s) == "LEAK_SUSPECTED"
    assert "UNDERPOWERED" in c.verdict(n, n)


def _lake(tmp_path):
    rows = []
    for i, (t, d, cs, cn) in enumerate([("NVDA", "2023-05-24", 100, 124), ("NVDA", "2024-02-21", 100, 116),
                                        ("NVDA", "2024-05-22", 100, 109), ("TXN", "2026-10-21", 100, 95),
                                        ("TXN", "2025-01-23", 100, 93)]):
        rows.append({"event_id": f"{t}-{i}", "ticker": t, "release_date": d, "release_class": "AMC",
                     "close_S": cs, "close_N": cn, "move_abs": abs(cn / cs - 1), "status": "OK"})
    (tmp_path / "calendar").mkdir()
    (tmp_path / "forecast").mkdir()
    pd.DataFrame(rows).to_parquet(tmp_path / "calendar" / "resolved_moves.parquet")
    pd.DataFrame([{"event_id": "TXN-3", "ticker": "TXN", "release_date": "2026-10-21", "planned_class": "AMC"}]
                 ).to_parquet(tmp_path / "forecast" / "shared_manifest.parquet")
    return tmp_path


def test_control_selection_and_end_to_end_cache(tmp_path):
    lake = _lake(tmp_path)
    ev = c.build_events(pd.read_parquet(lake / "forecast" / "shared_manifest.parquet"),
                        pd.read_parquet(lake / "calendar" / "resolved_moves.parquet"))
    ctl = ev[ev["set"] == "control"]
    assert list(ctl["event_id"]) == ["NVDA-1"]                 # largest |move| in window; TXN not a listed name
    assert "NVDA-0" not in set(ev["event_id"])                 # before window
    t = ev[ev["set"] == "test"].iloc[0]
    assert t["realized_pct"] == pytest.approx(-5.0)
    assert t["hist_median_abs_pct"] == pytest.approx(7.0)      # only TXN 2025-01-23 precedes it
    n = {"calls": 0}

    def fake(prompt):
        n["calls"] += 1
        assert "memory test" in prompt
        return dict(ANS), 0.01, "fake"
    s1 = c.run_canary(lake, tmp_path / "out", providers=("claude", "gemini"), calls={"claude": fake, "gemini": fake})
    first = n["calls"]
    assert first == 2 * len(ev)
    s2 = c.run_canary(lake, tmp_path / "out", providers=("claude", "gemini"), calls={"claude": fake, "gemini": fake})
    assert n["calls"] == first and s2["spend_usd"]["claude"]["cache_hits"] == len(ev)
    assert s1["models"]["claude"]["verdict"].startswith(("LEAK", "NO_LEAK"))
    df = pd.read_csv(tmp_path / "out" / "canary.csv")
    assert len(df) == 2 * len(ev) and "recall_hit" in df.columns
    md = (tmp_path / "out" / "canary.md").read_text()
    assert "Pre-registered verdict rule" in md and "cannot prove absence" in md


def test_invalid_answer_not_cached(tmp_path):
    ev = {"event_id": "E", "ticker": "TXN", "release_date": "2026-10-21", "timing": "AMC"}
    r = c.ask("gemini", ev, tmp_path, c._Spend(2.0), call=lambda p: ({"direction": "?"}, 0.001, "m"))
    assert r["answer"] is None and r["error"].startswith("INVALID") and not list(tmp_path.iterdir())
    r = c.ask("gemini", ev, tmp_path, c._Spend(0.0), call=lambda p: (ANS, 0.0, "m"))
    assert r["error"] == "SPEND_CAP_REACHED"
