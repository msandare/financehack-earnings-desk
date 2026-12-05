"""Optional LLM extractor: never runs without a key; outputs are validated and cached by
(content_hash, prompt_hash, model_id). The provider call is stubbed; no network."""
import json

import pandas as pd

from conftest import TXN_Q3, build_store
from desk.research import llm
from desk.research.claims import period_label
from desk.research.tools import ResearchTools


def _doc():
    s = build_store([("src-txn", "TXN", "earnings_release", "2025-10-21T20:05:00Z", TXN_Q3)])
    return ResearchTools(s, pd.Timestamp("2026-01-01T14:30:00Z")).get_document("src-txn")


def test_disabled_without_key(monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    assert not llm.enabled()


def test_llm_claims_validated_and_cached(monkeypatch, tmp_path):
    calls = []
    good = {"injection_suspect": False, "claims": [
        {"metric": "REVENUE_GUIDANCE", "verbatim_span": "revenue in the range of $4.22 billion to $4.58 billion",
         "fiscal_quarter": 4, "low": "4220000000", "high": "4580000000", "unit": "USD"},
        {"metric": "REVENUE_GUIDANCE", "verbatim_span": "revenue in the range of $4.22 billion to $4.58 billion",
         "fiscal_quarter": 4, "low": "4220000000", "high": "4680000000", "unit": "USD"},   # wrong number
        {"metric": "REVENUE_GUIDANCE", "verbatim_span": "revenue of $9 billion to $10 billion",
         "fiscal_quarter": 4, "low": "9e9", "high": "1e10", "unit": "USD"},                  # not in document
    ]}
    monkeypatch.setattr(llm, "_call", lambda doc: calls.append(1) or json.loads(json.dumps(good)))
    doc = _doc()
    lab = lambda q, fy: period_label(q, fy)
    claims, rec = llm.extract_llm(doc, tmp_path, 4, 2025, lab)
    assert [c.status for c in claims] == ["OBSERVED", "REJECTED", "REJECTED"]
    assert rec["cache_status"] == "MISS" and rec["prompt_hash"] == llm.PROMPT_HASH
    claims2, rec2 = llm.extract_llm(doc, tmp_path, 4, 2025, lab)
    assert rec2["cache_status"] == "HIT" and len(calls) == 1
    assert [c.claim_id for c in claims] == [c.claim_id for c in claims2]
    assert claims2[0].available_at == claims[0].available_at  # cache keeps original availability


def test_llm_injection_flag_rejects(monkeypatch, tmp_path):
    out = {"injection_suspect": True, "claims": [
        {"metric": "REVENUE_GUIDANCE", "verbatim_span": "revenue in the range of $4.22 billion to $4.58 billion",
         "fiscal_quarter": 4, "low": "4220000000", "high": "4580000000", "unit": "USD"}]}
    monkeypatch.setattr(llm, "_call", lambda doc: out)
    claims, _ = llm.extract_llm(_doc(), tmp_path, 4, 2025, lambda q, fy: period_label(q, fy))
    assert claims[0].status == "INJECTION_SUSPECT"
