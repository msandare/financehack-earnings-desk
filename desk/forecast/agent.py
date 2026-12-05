"""AGENT move forecaster (section 8.3): a tool-using Claude agent over cutoff-enforcing AsOf tools.

* Prompt frozen in ``prompts/move_forecaster_v1.txt``; prompt_hash = sha256(prompt + tool schemas + output
  schema), so any change to what the model is told yields a new hash.
* Model ``claude-opus-5-5`` with adaptive thinking (the model default; thinking cannot be disabled on this
  model) and structured JSON output (``output_config.format``). No server-side model fallback, so every
  answer comes from the frozen model_id; a refusal is recorded as ABSTAIN with flag REFUSAL.
* Outputs cached by (event, prompt_hash, model_id, input hashes) under ``$LAKE_ROOT/forecast/cache``.
  A cache hit replays the saved output; a fresh provider call is a new run.
* Spend: estimated from token usage at list prices; no new call starts once the cap is reached.
* contamination = POSSIBLE when the release date is on or before the model's training cutoff (June 2026).
"""
from __future__ import annotations

import hashlib
import json
import os
import threading
import time
from dataclasses import dataclass, field
from datetime import date, datetime, timezone
from pathlib import Path

from .config import (MODEL_TRAINING_CUTOFF, PRICE_CACHE_READ_PER_MTOK, PRICE_CACHE_WRITE_PER_MTOK,
                     PRICE_IN_PER_MTOK, PRICE_OUT_PER_MTOK, QUANTILE_LEVELS, ForecastConfig)
from .record import IssuedForecast, make_forecast
from .tools import TOOL_SCHEMAS, Toolbox

PROMPT_PATH = Path(__file__).parent / "prompts" / "move_forecaster_v1.txt"
SYSTEM_PROMPT = PROMPT_PATH.read_text()

OUTPUT_SCHEMA = {
    "type": "object",
    "properties": {
        "status": {"type": "string", "enum": ["OK", "ABSTAIN"]},
        "q10": {"type": "number"}, "q25": {"type": "number"}, "q50": {"type": "number"},
        "q75": {"type": "number"}, "q90": {"type": "number"},
        "p_exceed": {"anyOf": [{"type": "number"}, {"type": "null"}]},
        "evidence_ids": {"type": "array", "items": {"type": "string"}},
        "rationale": {"type": "string"},
    },
    "required": ["status", "q10", "q25", "q50", "q75", "q90", "p_exceed", "evidence_ids", "rationale"],
    "additionalProperties": False,
}


def _h(obj) -> str:
    return hashlib.sha256(json.dumps(obj, sort_keys=True, separators=(",", ":"), default=str).encode()).hexdigest()


PROMPT_HASH = "sha256:" + _h({"system": SYSTEM_PROMPT, "tools": TOOL_SCHEMAS, "output": OUTPUT_SCHEMA, "v": 1})


def agent_available() -> bool:
    return bool(os.environ.get("ANTHROPIC_API_KEY"))


def choose_provider(provider: str = "auto") -> str | None:
    """'claude' (urllib, shared evidence bundle) | 'anthropic' (SDK tool loop) | 'gemini' | None (no key).
    auto prefers claude when ANTHROPIC_API_KEY is set (the SDK cannot connect on the demo machine)."""
    from .gemini import gemini_available
    if provider in ("anthropic", "claude"):
        return provider if agent_available() else None
    if provider == "gemini":
        return "gemini" if gemini_available() else None
    if agent_available():
        return "claude"
    return "gemini" if gemini_available() else None


def contamination_for(release: date) -> str:
    return "POSSIBLE" if release <= MODEL_TRAINING_CUTOFF else "NONE"


def usage_cost(u) -> float:
    g = lambda k: float(getattr(u, k, 0) or 0)  # noqa: E731
    return (g("input_tokens") * PRICE_IN_PER_MTOK + g("output_tokens") * PRICE_OUT_PER_MTOK
            + g("cache_read_input_tokens") * PRICE_CACHE_READ_PER_MTOK
            + g("cache_creation_input_tokens") * PRICE_CACHE_WRITE_PER_MTOK) / 1e6


@dataclass
class SpendTracker:
    cap_usd: float
    spent_usd: float = 0.0
    calls: int = 0
    stopped: bool = False
    lock: threading.Lock = field(default_factory=threading.Lock)

    def allow(self, reserve: float = 0.25) -> bool:
        with self.lock:
            if self.spent_usd + reserve > self.cap_usd:
                self.stopped = True
                return False
            return True

    def add(self, usd: float) -> None:
        with self.lock:
            self.spent_usd += usd
            self.calls += 1


@dataclass
class AgentResult:
    forecast: IssuedForecast | None
    error: str | None
    cache_hit: bool
    cost_usd: float
    transcript_path: str | None
    rationale: str = ""


def event_message(ev: dict, baseline_payload: dict, im_payload: dict) -> str:
    return json.dumps({
        "event": {k: ev[k] for k in ("event_id", "ticker", "release_date", "planned_class", "S", "N")},
        "cutoff_utc": ev["cutoff"],
        "horizon_note": ev.get("horizon_note", "Forecast issued at 15:30 ET on S, before close(S)."),
        "hist_baseline": baseline_payload,
        "implied_move_benchmark": im_payload,
        "task": "Forecast the 0.10/0.25/0.50/0.75/0.90 quantiles of m for this event.",
    }, indent=1, default=str)


def run_agent(cfg: ForecastConfig, ev: dict, toolbox: Toolbox, baseline_payload: dict, im_payload: dict,
              im_f, spend: SpendTracker, client=None, extra_input_hash: str = "") -> AgentResult:
    """Run (or replay from cache) one agent forecast. ``ev`` has event_id, ticker, release_date (iso),
    planned_class, S, N, cutoff (iso UTC) and issued_at (datetime)."""
    user_msg = event_message(ev, baseline_payload, im_payload)
    input_hash = _h({"user": user_msg, "extra": extra_input_hash, "extra_tools": sorted(toolbox.extra_tools)})
    key = _h({"event": ev["event_id"], "prompt_hash": PROMPT_HASH, "model_id": cfg.model_id, "inputs": input_hash})
    cfg.cache_dir.mkdir(parents=True, exist_ok=True)
    cpath = cfg.cache_dir / f"{ev['event_id']}__{key[:16]}.json"
    contamination = contamination_for(date.fromisoformat(ev["release_date"]))
    if cpath.exists():
        saved = json.loads(cpath.read_text())
        f = _to_forecast(cfg, ev, saved["output"], saved.get("refusal", False), im_f, contamination,
                         saved["cost_usd"], set(saved.get("seen_ids", [])), extra_flags=("CACHE_HIT",))
        return AgentResult(f, None, True, 0.0, str(cpath), saved["output"].get("rationale", "") if saved["output"] else "")
    if client is None:
        import anthropic
        client = anthropic.Anthropic()
    tools = [dict(t) for t in TOOL_SCHEMAS] + [s for s, _ in toolbox.extra_tools.values()]
    messages = [{"role": "user", "content": user_msg}]
    cost, transcript, refusal, output = 0.0, [], False, None
    try:
        for rnd in range(cfg.max_tool_rounds + 1):
            if not spend.allow():
                return AgentResult(None, "SPEND_CAP_REACHED", False, cost, None)
            final_round = rnd == cfg.max_tool_rounds
            kwargs = dict(model=cfg.model_id, max_tokens=cfg.max_tokens,
                          system=[{"type": "text", "text": SYSTEM_PROMPT, "cache_control": {"type": "ephemeral"}}],
                          tools=tools, messages=messages,
                          output_config={"format": {"type": "json_schema", "schema": OUTPUT_SCHEMA}})
            if final_round:
                kwargs["tool_choice"] = {"type": "none"}
            t0 = time.time()
            resp = client.messages.create(**kwargs)
            c = usage_cost(resp.usage)
            cost += c
            spend.add(c)
            transcript.append({"round": rnd, "stop_reason": resp.stop_reason, "latency_s": round(time.time() - t0, 2),
                               "usage": resp.usage.model_dump() if hasattr(resp.usage, "model_dump") else str(resp.usage),
                               "model": getattr(resp, "model", cfg.model_id)})
            if resp.stop_reason == "refusal":
                refusal = True
                break
            messages.append({"role": "assistant", "content": resp.content})
            if resp.stop_reason == "tool_use":
                results = []
                for b in resp.content:
                    if b.type == "tool_use":
                        out = toolbox.dispatch(b.name, b.input if isinstance(b.input, dict) else {})
                        transcript.append({"tool": b.name, "input": b.input})
                        results.append({"type": "tool_result", "tool_use_id": b.id,
                                        "content": json.dumps(out, default=str)[:60000]})
                messages.append({"role": "user", "content": results})
                continue
            text = next((b.text for b in resp.content if b.type == "text"), None)
            if text is None:
                return AgentResult(None, f"NO_TEXT:{resp.stop_reason}", False, cost, None)
            output = json.loads(text)
            break
    except Exception as exc:  # noqa: BLE001 - provider/network failure: no forecast, reason kept
        return AgentResult(None, f"PROVIDER_ERROR:{type(exc).__name__}:{str(exc)[:200]}", False, cost, None)
    if output is None and not refusal:
        return AgentResult(None, "NO_FINAL_ANSWER", False, cost, None)
    saved = {"event_id": ev["event_id"], "prompt_hash": PROMPT_HASH, "model_id": cfg.model_id,
             "input_hash": input_hash, "user_message": user_msg, "output": output, "refusal": refusal,
             "cost_usd": cost, "seen_ids": sorted(toolbox.seen_ids), "transcript": transcript,
             "tool_log": toolbox.log, "created_at": datetime.now(timezone.utc).isoformat()}
    cpath.write_text(json.dumps(saved, indent=1, default=str))
    f = _to_forecast(cfg, ev, output, refusal, im_f, contamination, cost, set(toolbox.seen_ids))
    return AgentResult(f, None, False, cost, str(cpath), (output or {}).get("rationale", ""))


def _to_forecast(cfg, ev, output, refusal, im_f, contamination, cost, seen_ids, extra_flags=(),
                 prompt_hash: str | None = None) -> IssuedForecast:
    common = dict(event_id=ev["event_id"], source="AGENT", issued_at=ev["issued_at"], im_f=im_f,
                  model_id=cfg.model_id, prompt_hash=prompt_hash or PROMPT_HASH, contamination=contamination, cost_usd=round(cost, 6))
    flags = tuple(extra_flags)
    if im_f is None:
        flags += ("IM_F_MISSING",)
    if refusal or output is None:
        return make_forecast(quantiles=None, status="ABSTAIN", flags=flags + ("REFUSAL",), **common)
    cited = [e for e in output.get("evidence_ids", []) if isinstance(e, str)]
    valid = tuple(sorted(dict.fromkeys(e for e in cited if e in seen_ids)))
    if len(valid) < len(set(cited)):
        flags += (f"UNVERIFIED_CITATIONS_DROPPED={len(set(cited)) - len(valid)}",)
    if output.get("status") == "ABSTAIN":
        return make_forecast(quantiles=None, status="ABSTAIN", evidence_ids=valid, flags=flags, **common)
    q = {lvl: output.get(f"q{int(round(lvl * 100)):02d}") for lvl in QUANTILE_LEVELS}
    pe = output.get("p_exceed") if im_f is not None else None
    return make_forecast(quantiles=q, status="OK", p_exceed=pe, evidence_ids=valid, flags=flags, **common)
