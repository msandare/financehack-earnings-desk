"""AGENT move forecaster, Claude provider over plain HTTPS (Messages API via urllib; the anthropic SDK cannot
connect on this machine). NOT FOR DEPLOYMENT: local hackathon CLI that reads ANTHROPIC_API_KEY from the
environment (never logged, never written to outputs).

Same frozen prompt, output schema and pre-assembled evidence bundle as the Gemini provider (identical
prompt_hash = gemini.PROMPT_HASH), so the model is the only difference between the two AGENT model rows.

* POST https://api.anthropic.com/v1/messages, anthropic-version 2023-06-01; structured output via
  ``output_config.format`` (json_schema) with ``output_config.effort = "medium"``; no temperature/top_p/
  thinking budget (thinking is always on for this model). If the API rejects ``format`` (400), one retry with a
  plain "JSON only" instruction; the record validators apply either way.
* stop_reason "refusal" -> ABSTAIN with flag REFUSAL.
* Retries on 429/5xx/529 with exponential backoff (max 4); concurrency 4; USD 20 cap at $4/M in, $20/M out.
* contamination = POSSIBLE when the cutoff is on or before the training cutoff (end of June 2026).
"""
from __future__ import annotations

import hashlib
import json
import os
import random
import time
import urllib.error
import urllib.request
from datetime import date, datetime, timezone

from .agent import OUTPUT_SCHEMA, AgentResult, SpendTracker, _to_forecast
from .config import ForecastConfig
from .gemini import PROMPT_HASH, assemble_evidence, build_input
from .tools import Toolbox

CLAUDE_URL = "https://api.anthropic.com/v1/messages"
ANTHROPIC_VERSION = "2023-06-01"
CLAUDE_MODEL_ID = "claude-opus-5-5"
CLAUDE_TRAINING_CUTOFF = date(2026, 6, 30)
PRICE_IN_PER_MTOK = 4.00
PRICE_OUT_PER_MTOK = 20.00
PRICE_CACHE_READ_PER_MTOK = 0.40
PRICE_CACHE_WRITE_PER_MTOK = 5.00
CLAUDE_CAP_USD = 20.0
MAX_RETRIES = 4
MAX_CONCURRENCY = 4
MAX_TOKENS = 16000
TIMEOUT_S = 600


class ClaudeError(RuntimeError):
    pass


def claude_available() -> bool:
    return bool(os.environ.get("ANTHROPIC_API_KEY"))


def contamination_for_cutoff(cutoff: datetime) -> str:
    return "POSSIBLE" if cutoff.astimezone(timezone.utc).date() <= CLAUDE_TRAINING_CUTOFF else "NONE"


def usage_cost(u: dict) -> float:
    g = lambda k: float((u or {}).get(k) or 0)  # noqa: E731
    return (g("input_tokens") * PRICE_IN_PER_MTOK + g("output_tokens") * PRICE_OUT_PER_MTOK
            + g("cache_read_input_tokens") * PRICE_CACHE_READ_PER_MTOK
            + g("cache_creation_input_tokens") * PRICE_CACHE_WRITE_PER_MTOK) / 1e6


def request_body(text: str, structured: bool = True, schema: dict = OUTPUT_SCHEMA, model: str = CLAUDE_MODEL_ID) -> dict:
    oc: dict = {"effort": "medium"}
    if structured:
        oc["format"] = {"type": "json_schema", "schema": schema}
    else:
        text = text + "\nRespond with a single JSON object matching the schema in the instructions, and nothing else."
    return {"model": model, "max_tokens": MAX_TOKENS, "messages": [{"role": "user", "content": text}],
            "output_config": oc}


def call_messages(text: str, opener=urllib.request.urlopen, sleep=time.sleep) -> dict:
    """POST /v1/messages with retries. Returns the response dict plus ``_structured`` (False after fallback)."""
    structured = True
    last = None
    attempt = 0
    while attempt <= MAX_RETRIES:
        body = json.dumps(request_body(text, structured)).encode()
        req = urllib.request.Request(CLAUDE_URL, data=body, method="POST", headers={
            "x-api-key": os.environ["ANTHROPIC_API_KEY"], "anthropic-version": ANTHROPIC_VERSION,
            "content-type": "application/json"})
        try:
            with opener(req, timeout=TIMEOUT_S) as r:  # noqa: S310 - fixed https endpoint
                resp = json.loads(r.read())
                resp["_structured"] = structured
                return resp
        except urllib.error.HTTPError as exc:
            detail = exc.read()[:300].decode(errors="replace") if hasattr(exc, "read") else ""
            last = f"HTTP_{exc.code}:{detail}"
            if exc.code == 400 and structured and ("format" in detail or "output_config" in detail):
                structured = False          # API rejected structured output: plain JSON instruction + validators
                continue
            if exc.code not in (429, 500, 502, 503, 504, 529):
                raise ClaudeError(last) from None
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            last = f"NETWORK:{type(exc).__name__}"
        if attempt < MAX_RETRIES:
            sleep(min(60.0, 5.0 * 2 ** attempt) + random.uniform(0, 2))
        attempt += 1
    raise ClaudeError(f"RETRIES_EXHAUSTED:{last}")


def response_text(resp: dict) -> str | None:
    parts = [b.get("text", "") for b in resp.get("content") or [] if b.get("type") == "text"]
    txt = "".join(parts).strip()
    if not txt:
        return None
    if txt.startswith("```"):
        txt = txt.strip("`")
        txt = txt[txt.find("{"):]
    if not txt.startswith("{") and "{" in txt:
        txt = txt[txt.find("{"): txt.rfind("}") + 1]
    return txt


class _ClaudeCfg:
    def __init__(self, cfg: ForecastConfig):
        self._cfg = cfg
        self.model_id = CLAUDE_MODEL_ID

    def __getattr__(self, n):
        return getattr(self._cfg, n)


def run_claude_agent(cfg: ForecastConfig, ev: dict, toolbox: Toolbox, im_f, spend: SpendTracker,
                     prospective_queries: tuple[str, ...] = (), extra_input_hash: str = "",
                     call=call_messages) -> AgentResult:
    """One Claude forecast (or a cache replay) on the shared evidence bundle."""
    bundle = assemble_evidence(toolbox, prospective_queries)
    bundle["_ids"] = sorted(toolbox.seen_ids)
    text = build_input(ev, bundle)
    key = hashlib.sha256(json.dumps({"event": ev["event_id"], "prompt_hash": PROMPT_HASH, "model_id": CLAUDE_MODEL_ID,
                                     "input": hashlib.sha256(text.encode()).hexdigest(), "extra": extra_input_hash},
                                    sort_keys=True).encode()).hexdigest()
    cfg.cache_dir.mkdir(parents=True, exist_ok=True)
    cpath = cfg.cache_dir / f"{ev['event_id']}__claude__{key[:16]}.json"
    contamination = contamination_for_cutoff(datetime.fromisoformat(ev["cutoff"]))
    ccfg = _ClaudeCfg(cfg)
    seen = set(bundle["_ids"])
    web_flags = tuple(f"YOUCOM_RESPONSE_SHA256={x['response_sha256']}@{x['retrieved_at']}"
                      for x in toolbox.log if x.get("tool") == "search_web" and "response_sha256" in x)
    if cpath.exists():
        saved = json.loads(cpath.read_text())
        flags = ("CACHE_HIT", f"MODEL_RETURNED={saved.get('model_returned')}") + web_flags
        f = _to_forecast(ccfg, ev, saved["output"], saved.get("refusal", False), im_f, contamination,
                         saved["cost_usd"], seen, extra_flags=flags, prompt_hash=PROMPT_HASH)
        return AgentResult(f, None, True, 0.0, str(cpath), (saved["output"] or {}).get("rationale", ""))
    if not spend.allow(reserve=0.50):
        return AgentResult(None, "SPEND_CAP_REACHED", False, 0.0, None)
    t0 = time.time()
    try:
        resp = call(text)
    except ClaudeError as exc:
        return AgentResult(None, f"PROVIDER_ERROR:{str(exc)[:200]}", False, 0.0, None)
    cost = usage_cost(resp.get("usage") or {})
    spend.add(cost)
    refusal = resp.get("stop_reason") == "refusal"
    output = None
    if not refusal:
        out_text = response_text(resp)
        if out_text is None:
            return AgentResult(None, f"NO_TEXT:{resp.get('stop_reason')}", False, cost, None)
        try:
            output = json.loads(out_text)
        except ValueError:
            return AgentResult(None, f"BAD_JSON:{resp.get('stop_reason')}", False, cost, None)
    model_returned = resp.get("model")
    saved = {"event_id": ev["event_id"], "prompt_hash": PROMPT_HASH, "model_id": CLAUDE_MODEL_ID,
             "model_returned": model_returned, "input_sha256": hashlib.sha256(text.encode()).hexdigest(),
             "evidence_ids_supplied": bundle["_ids"], "output": output, "refusal": refusal, "cost_usd": cost,
             "usage": resp.get("usage"), "stop_reason": resp.get("stop_reason"),
             "structured_output": resp.get("_structured", True), "latency_s": round(time.time() - t0, 1),
             "tool_log": toolbox.log, "created_at": datetime.now(timezone.utc).isoformat()}
    cpath.write_text(json.dumps(saved, indent=1, default=str))
    flags = (f"MODEL_RETURNED={model_returned}",) + web_flags
    if not resp.get("_structured", True):
        flags += ("PLAIN_JSON_FALLBACK",)
    if model_returned and model_returned != CLAUDE_MODEL_ID:
        flags += ("MODEL_MISMATCH",)
    f = _to_forecast(ccfg, ev, output, refusal, im_f, contamination, cost, seen, extra_flags=flags,
                     prompt_hash=PROMPT_HASH)
    return AgentResult(f, None, False, cost, str(cpath), (output or {}).get("rationale", ""))
