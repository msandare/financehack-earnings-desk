"""AGENT move forecaster, Gemini provider (Interactions API). NOT FOR DEPLOYMENT: local hackathon CLI that
reads GEMINI_API_KEY from the environment (never logged, never written to outputs).

* Endpoint: POST https://generativelanguage.googleapis.com/v1beta/interactions (Api-Revision 2026-05-20),
  stdlib urllib only. Retries on 429/5xx ("high demand") with exponential backoff, at most 4 retries.
* No tool loop: the cutoff-enforcing Toolbox is called deterministically to pre-assemble the evidence bundle
  (HIST_BASELINE inputs, IM_f, past moves, recent prices, pre-cutoff news, the latest filed earnings release
  and, for prospective forecasts only, You.com web results). Every evidence id put into the bundle is recorded;
  cited ids not in the bundle are dropped (flag UNVERIFIED_CITATIONS_DROPPED).
* model_id frozen = gemini-3.8-flash; the model string the API returns is recorded (flag MODEL_RETURNED=...).
* contamination = POSSIBLE when the cutoff (t_f) is before 2026-10-01 (model knowledge cutoff September 2026).
* Spend: list prices $0.75/M input, $3.75/M output (thought tokens billed as output); hard cap USD 15.
* Outputs cached by (event, prompt_hash, model_id, evidence hash) under ``$LAKE_ROOT/forecast/cache``.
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
from pathlib import Path

from .agent import OUTPUT_SCHEMA, AgentResult, SpendTracker, _to_forecast
from .config import ForecastConfig
from .tools import Toolbox

GEMINI_URL = "https://generativelanguage.googleapis.com/v1beta/interactions"
API_REVISION = "2026-05-20"
GEMINI_MODEL_ID = "gemini-3.8-flash"
GEMINI_KNOWLEDGE_CUTOFF_END = date(2026, 10, 1)     # cutoff September 2026: t_f before Oct 1 -> POSSIBLE
PRICE_IN_PER_MTOK = 0.75
PRICE_OUT_PER_MTOK = 3.75
GEMINI_CAP_USD = 15.0
MAX_RETRIES = 4
MAX_CONCURRENCY = 3
TIMEOUT_S = 240

PROMPT_PATH = Path(__file__).parent / "prompts" / "move_forecaster_gemini_v1.txt"
SYSTEM_PROMPT = PROMPT_PATH.read_text()
EVIDENCE_SPEC = ("v1: baseline_quantiles; implied_move; past_releases(ticker,16); get_prices(ticker,30); "
                 "get_prices(SPY,10); search_news('',20); latest item-2.02 8-K document page 0 (<=12000 chars); "
                 "prospective only: You.com search_web x<=2")


def _h(obj) -> str:
    return hashlib.sha256(json.dumps(obj, sort_keys=True, separators=(",", ":"), default=str).encode()).hexdigest()


PROMPT_HASH = "sha256:" + _h({"system": SYSTEM_PROMPT, "output": OUTPUT_SCHEMA, "evidence": EVIDENCE_SPEC,
                              "provider": "gemini-interactions", "v": 1})


def load_key_files() -> None:
    """NOT FOR DEPLOYMENT: copy ~/.gemini_key / ~/.youcom_key into the process env if unset (values never printed)."""
    for var, fname in (("GEMINI_API_KEY", ".gemini_key"), ("YDC_API_KEY", ".youcom_key"),
                       ("ANTHROPIC_API_KEY", ".anthropic_key")):
        if os.environ.get(var):
            continue
        p = Path.home() / fname
        try:
            v = p.read_text().strip()
        except OSError:
            continue
        if v:
            os.environ[var] = v


def gemini_available() -> bool:
    return bool(os.environ.get("GEMINI_API_KEY"))


def contamination_for_cutoff(cutoff: datetime) -> str:
    return "POSSIBLE" if cutoff.astimezone(timezone.utc).date() < GEMINI_KNOWLEDGE_CUTOFF_END else "NONE"


def usage_cost(u: dict) -> float:
    g = lambda k: float((u or {}).get(k) or 0)  # noqa: E731
    return (g("total_input_tokens") * PRICE_IN_PER_MTOK
            + (g("total_output_tokens") + g("total_thought_tokens")) * PRICE_OUT_PER_MTOK) / 1e6


# ------------------------------------------------------------------------------------------- evidence
def _latest_release_doc(tb: Toolbox) -> dict | None:
    docs = tb.list_documents(limit=12).get("documents", [])
    for d in docs:
        items = str(d.get("items") or "")
        if "2.02" in items and "ex99" in d["doc_id"].lower().split(":")[-1]:
            return tb.get_document(d["doc_id"], 0)
    for d in docs:
        if "2.02" in str(d.get("items") or ""):
            return tb.get_document(d["doc_id"], 0)
    return None


def assemble_evidence(tb: Toolbox, prospective_queries: tuple[str, ...] = ()) -> dict:
    """Deterministic, cutoff-filtered evidence bundle (Toolbox enforces available_at <= cutoff)."""
    tb.seen_ids.clear()
    ev = {"hist_baseline": tb.baseline_quantiles(), "implied_move_benchmark": tb.implied_move(),
          "past_releases": tb.past_releases(tb.ticker, 16), "prices": tb.get_prices(tb.ticker, 30),
          "market_prices": tb.get_prices("SPY", 10), "news": tb.search_news("", 20)}
    doc = _latest_release_doc(tb)
    if doc is not None:
        ev["latest_earnings_release"] = doc
    if prospective_queries and "search_web" in tb.extra_tools:
        web, seen_urls = [], set()
        for q in prospective_queries:
            res = tb.extra_tools["search_web"][1](q)
            for r in res.get("results", []):
                if r.get("url") in seen_urls:
                    continue          # dedupe across the (at most 2) calls
                seen_urls.add(r.get("url"))
                web.append(r)
            if res.get("error"):
                web.append({"query": q, "error": res["error"]})
        ev["web_search_prospective"] = web
    return ev


def build_input(ev: dict, bundle: dict) -> str:
    event = {k: ev[k] for k in ("event_id", "ticker", "release_date", "planned_class", "S", "N")}
    msg = {"event": event, "cutoff_utc": ev["cutoff"],
           "horizon_note": ev.get("horizon_note", "Forecast issued at 15:30 ET on S, before close(S)."),
           "evidence_ids_supplied": sorted(bundle.get("_ids", [])),
           "task": "Forecast the 0.10/0.25/0.50/0.75/0.90 quantiles of m for this event. Answer with JSON only."}
    body = {k: v for k, v in bundle.items() if k != "_ids"}
    return (SYSTEM_PROMPT + "\n\n<event>\n" + json.dumps(msg, indent=1, default=str) + "\n</event>\n<evidence>\n"
            + json.dumps(body, default=str) + "\n</evidence>\n")


# ------------------------------------------------------------------------------------------- transport
class GeminiError(RuntimeError):
    pass


_QUOTA = {"exhausted": False}   # process-wide circuit breaker for a daily-quota 429


def call_interactions(text: str, schema: dict = OUTPUT_SCHEMA, model: str = GEMINI_MODEL_ID,
                      opener=urllib.request.urlopen, sleep=time.sleep) -> dict:
    body = json.dumps({"model": model, "input": text,
                       "response_format": {"type": "text", "mime_type": "application/json", "schema": schema}}).encode()
    if _QUOTA["exhausted"]:
        raise GeminiError("QUOTA_EXHAUSTED")
    last = None
    for attempt in range(MAX_RETRIES + 1):
        req = urllib.request.Request(GEMINI_URL, data=body, method="POST", headers={
            "x-goog-api-key": os.environ["GEMINI_API_KEY"], "Content-Type": "application/json",
            "Api-Revision": API_REVISION})
        try:
            with opener(req, timeout=TIMEOUT_S) as r:  # noqa: S310 - fixed https endpoint
                return json.loads(r.read())
        except urllib.error.HTTPError as exc:
            detail = exc.read()[:300].decode(errors="replace") if hasattr(exc, "read") else ""
            last = f"HTTP_{exc.code}:{detail}"
            if exc.code == 429 and "per day" in detail:
                _QUOTA["exhausted"] = True     # daily quota: retrying cannot help; stop all further calls
                raise GeminiError("QUOTA_EXHAUSTED:" + detail[:120]) from None
            if exc.code not in (429, 500, 502, 503, 504):
                raise GeminiError(last) from None
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            last = f"NETWORK:{type(exc).__name__}"
        if attempt < MAX_RETRIES:
            sleep(min(60.0, 5.0 * 2 ** attempt) + random.uniform(0, 2))
    raise GeminiError(f"RETRIES_EXHAUSTED:{last}")


def first_text(resp: dict) -> str | None:
    for step in resp.get("steps") or []:
        if step.get("type") == "model_output":
            for c in step.get("content") or []:
                if c.get("type") == "text" and c.get("text"):
                    return c["text"]
    return None


# ------------------------------------------------------------------------------------------- agent
def run_gemini_agent(cfg: ForecastConfig, ev: dict, toolbox: Toolbox, im_f, spend: SpendTracker,
                     prospective_queries: tuple[str, ...] = (), extra_input_hash: str = "",
                     call=call_interactions, extra_flags: tuple[str, ...] = ()) -> AgentResult:
    """One Gemini forecast (or a cache replay). ``ev`` as in agent.run_agent (cutoff iso, issued_at datetime)."""
    if _QUOTA["exhausted"]:       # do not spend You.com calls / build bundles for a call that cannot happen
        return AgentResult(None, "PROVIDER_ERROR:QUOTA_EXHAUSTED", False, 0.0, None)
    bundle = assemble_evidence(toolbox, prospective_queries)
    bundle["_ids"] = sorted(toolbox.seen_ids)
    text = build_input(ev, bundle)
    key = _h({"event": ev["event_id"], "prompt_hash": PROMPT_HASH, "model_id": GEMINI_MODEL_ID,
              "input": hashlib.sha256(text.encode()).hexdigest(), "extra": extra_input_hash})
    cfg.cache_dir.mkdir(parents=True, exist_ok=True)
    cpath = cfg.cache_dir / f"{ev['event_id']}__gemini__{key[:16]}.json"
    cutoff = datetime.fromisoformat(ev["cutoff"])
    contamination = contamination_for_cutoff(cutoff)
    gcfg = _GeminiCfg(cfg)
    seen = set(bundle["_ids"])
    web_flags = tuple(f"YOUCOM_RESPONSE_SHA256={x['response_sha256']}@{x['retrieved_at']}"
                      for x in toolbox.log if x.get("tool") == "search_web" and "response_sha256" in x)
    if cpath.exists():
        saved = json.loads(cpath.read_text())
        f = _to_forecast(gcfg, ev, saved["output"], False, im_f, contamination, saved["cost_usd"], seen,
                         extra_flags=("CACHE_HIT", f"MODEL_RETURNED={saved.get('model_returned')}") + web_flags
                         + tuple(extra_flags),
                         prompt_hash=PROMPT_HASH)
        return AgentResult(f, None, True, 0.0, str(cpath), (saved["output"] or {}).get("rationale", ""))
    if not spend.allow(reserve=0.10):
        return AgentResult(None, "SPEND_CAP_REACHED", False, 0.0, None)
    t0 = time.time()
    try:
        resp = call(text)
    except GeminiError as exc:
        return AgentResult(None, f"PROVIDER_ERROR:{str(exc)[:200]}", False, 0.0, None)
    cost = usage_cost(resp.get("usage") or {})
    spend.add(cost)
    out_text = first_text(resp)
    if out_text is None:
        return AgentResult(None, f"NO_TEXT:{resp.get('status')}", False, cost, None)
    try:
        output = json.loads(out_text)
    except ValueError:
        return AgentResult(None, "BAD_JSON", False, cost, None)
    model_returned = resp.get("model")
    saved = {"event_id": ev["event_id"], "prompt_hash": PROMPT_HASH, "model_id": GEMINI_MODEL_ID,
             "model_returned": model_returned, "input_sha256": hashlib.sha256(text.encode()).hexdigest(),
             "evidence_ids_supplied": bundle["_ids"], "output": output, "cost_usd": cost,
             "usage": resp.get("usage"), "status": resp.get("status"), "latency_s": round(time.time() - t0, 1),
             "tool_log": toolbox.log, "created_at": datetime.now(timezone.utc).isoformat()}
    cpath.write_text(json.dumps(saved, indent=1, default=str))
    flags = (f"MODEL_RETURNED={model_returned}",) + web_flags + tuple(extra_flags)
    if model_returned and model_returned != GEMINI_MODEL_ID:
        flags += ("MODEL_MISMATCH",)
    f = _to_forecast(gcfg, ev, output, False, im_f, contamination, cost, seen, extra_flags=flags,
                     prompt_hash=PROMPT_HASH)
    return AgentResult(f, None, False, cost, str(cpath), output.get("rationale", ""))


class _GeminiCfg:
    """cfg view for agent._to_forecast: model_id = the frozen Gemini id."""

    def __init__(self, cfg: ForecastConfig):
        self._cfg = cfg
        self.model_id = GEMINI_MODEL_ID

    def __getattr__(self, n):
        return getattr(self._cfg, n)
