"""Agent loop against a fake Anthropic client (no network, no spend)."""
import json
from dataclasses import replace
from datetime import date, datetime, timezone
from types import SimpleNamespace as NS

import pandas as pd

from desk.forecast import agent as A
from desk.forecast.config import ForecastConfig
from desk.forecast.data import MoveStore
from desk.forecast.tools import Toolbox

CUT = datetime(2026, 10, 21, 19, 30, tzinfo=timezone.utc)


def _store():
    rows = [("TXN", date(2024 + j // 4, 1 + 3 * (j % 4), 20), 0.03 + 0.01 * (j % 3),
             datetime(2024 + j // 4, 1 + 3 * (j % 4), 21, 21, tzinfo=timezone.utc)) for j in range(11)]
    return MoveStore(pd.DataFrame(rows, columns=["ticker", "release_date", "move_abs", "available_at"]), "TEST")


class FakeMessages:
    def __init__(self, script):
        self.script = list(script)
        self.calls = []

    def create(self, **kw):
        self.calls.append(kw)
        return self.script.pop(0)


def _usage():
    return NS(input_tokens=1000, output_tokens=200, cache_read_input_tokens=0, cache_creation_input_tokens=0)


def _ev():
    return {"event_id": "TXN-2026-10-21", "ticker": "TXN", "release_date": "2026-10-21", "planned_class": "AMC",
            "S": "2026-10-21", "N": "2026-10-22", "cutoff": CUT.isoformat(), "issued_at": CUT}


def _run(tmp_path, final, im_f=0.07):
    cfg = ForecastConfig(lake_root=tmp_path)
    tb = Toolbox(cfg, "TXN", "TXN-2026-10-21", CUT, _store(), {"evidence_id": "baseline:x"}, {"evidence_id": "im_f:x"})
    script = [
        NS(stop_reason="tool_use", usage=_usage(), model=cfg.model_id,
           content=[NS(type="tool_use", id="t1", name="past_releases", input={"ticker": "TXN", "limit": 8})]),
        NS(stop_reason="end_turn", usage=_usage(), model=cfg.model_id, content=[NS(type="text", text=json.dumps(final))]),
    ]
    client = NS(messages=FakeMessages(script))
    spend = A.SpendTracker(30.0)
    res = A.run_agent(cfg, _ev(), tb, {"evidence_id": "baseline:x"}, {"evidence_id": "im_f:x"}, im_f, spend, client=client)
    return res, client, spend, cfg, tb


def test_agent_loop_ok_and_cache(tmp_path):
    final = {"status": "OK", "q10": 0.01, "q25": 0.025, "q50": 0.05, "q75": 0.08, "q90": 0.12, "p_exceed": 0.4,
             "evidence_ids": ["moves:TXN:TEST", "news:999"], "rationale": "r"}
    res, client, spend, cfg, tb = _run(tmp_path, final)
    f = res.forecast
    assert f.status == "OK" and f.source == "AGENT" and f.contamination == "NONE"
    assert f.evidence_ids == ("moves:TXN:TEST",)               # uncited/unseen id dropped
    assert any(x.startswith("UNVERIFIED_CITATIONS_DROPPED") for x in f.flags)
    assert f.prompt_hash == A.PROMPT_HASH and f.model_id == "claude-opus-5-5"
    assert spend.calls == 2 and abs(float(f.cost_usd) - 2 * (1000 * 4 + 200 * 20) / 1e6) < 1e-9
    kw = client.messages.calls[0]
    assert kw["output_config"]["format"]["type"] == "json_schema" and "thinking" not in kw
    # second run hits the cache: no provider call
    client2 = NS(messages=FakeMessages([]))
    res2 = A.run_agent(cfg, _ev(), tb, {"evidence_id": "baseline:x"}, {"evidence_id": "im_f:x"}, 0.07, spend, client=client2)
    assert res2.cache_hit and client2.messages.calls == [] and res2.forecast.quantiles == f.quantiles


def test_agent_crossing_quantiles_invalid(tmp_path):
    final = {"status": "OK", "q10": 0.05, "q25": 0.02, "q50": 0.05, "q75": 0.08, "q90": 0.12, "p_exceed": None,
             "evidence_ids": [], "rationale": ""}
    res, *_ = _run(tmp_path, final)
    assert res.forecast.status == "INVALID" and "CROSSING_QUANTILES" in res.forecast.flags


def test_spend_cap_blocks_calls(tmp_path):
    cfg = ForecastConfig(lake_root=tmp_path)
    tb = Toolbox(cfg, "TXN", "TXN-2026-10-21", CUT, _store(), {}, {})
    client = NS(messages=FakeMessages([]))
    res = A.run_agent(cfg, _ev(), tb, {}, {}, None, A.SpendTracker(0.1), client=client)
    assert res.forecast is None and res.error == "SPEND_CAP_REACHED" and client.messages.calls == []


def test_contamination_rule():
    assert A.contamination_for(date(2026, 6, 30)) == "POSSIBLE"
    assert A.contamination_for(date(2026, 7, 1)) == "NONE"
