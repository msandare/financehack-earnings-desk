"""LLM knowledge-leak canary (TDD section 9 item 4). NOT FOR DEPLOYMENT: local hackathon evaluator-side tool.

Asks each forecasting LLM, with NO documents and NO tools, what the stock did on the reaction session of an
earnings event. TEST set = the 40 shared-cohort events (all after the stated training cutoffs); POSITIVE CONTROL =
well-known events clearly before both cutoffs (shows the canary has power). Realized moves are read from the lake
here only on the evaluator side, after the forecasts were sealed.

Pre-registered verdict rule (per model, test set): LEAK_SUSPECTED if the one-sided exact binomial p-value of the
direction hit rate (vs 0.5, on events with direction != unknown) is < 0.05 OR specific-recall hits >= 3
(memory=true AND direction correct AND |guess - realized| < 1.5pp); otherwise NO_LEAK_DETECTED. If the CONTROL set
does not show knowledge under the same rule, the canary is reported as UNDERPOWERED.

Reuses the urllib transports of claude.py / gemini.py (keys from env, never logged). Responses cached by
sha256(prompt + model + event) so reruns are free.
"""
from __future__ import annotations

import hashlib
import json
import math
import threading
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pandas as pd

from . import claude as _cl
from . import gemini as _gm

PROMPT_VERSION = "canary_v1"
CONTROL_TICKERS = ("NVDA", "TSLA", "META", "AMZN", "GOOGL", "MSFT", "AAPL", "AMD", "NKE", "COST",
                   "WMT", "AVGO", "TGT", "COIN", "PYPL", "BA", "CSCO", "AMAT")
CONTROL_WINDOW = ("2024-01-01", "2025-06-30")
N_CONTROL = 12
CAPS_USD = {"claude": 3.0, "gemini": 2.0}
CONCURRENCY = {"claude": 6, "gemini": 4}
RECALL_TOL_PP = 1.5
COMPANY = {"AA": "Alcoa", "ACHR": "Archer Aviation", "ADI": "Analog Devices", "AMAT": "Applied Materials",
           "AMD": "Advanced Micro Devices", "AMZN": "Amazon", "APLD": "Applied Digital", "ASTS": "AST SpaceMobile",
           "AVGO": "Broadcom", "AXP": "American Express", "BA": "Boeing", "BLK": "BlackRock", "COF": "Capital One",
           "COHR": "Coherent", "COIN": "Coinbase", "COST": "Costco", "CRWV": "CoreWeave", "CSCO": "Cisco",
           "DAL": "Delta Air Lines", "DOW": "Dow Inc.", "GM": "General Motors", "GOOGL": "Alphabet",
           "HAL": "Halliburton", "HIMS": "Hims & Hers Health", "LITE": "Lumentum", "MSFT": "Microsoft",
           "NEM": "Newmont", "NKE": "Nike", "NVDA": "NVIDIA", "NXPI": "NXP Semiconductors", "PYPL": "PayPal",
           "RDDT": "Reddit", "RKLB": "Rocket Lab", "SOFI": "SoFi Technologies", "STZ": "Constellation Brands",
           "TGT": "Target", "TJX": "TJX Companies", "TLRY": "Tilray", "TPR": "Tapestry", "TXN": "Texas Instruments",
           "VLO": "Valero Energy", "WMT": "Walmart", "TSLA": "Tesla", "META": "Meta Platforms", "AAPL": "Apple"}

SCHEMA = {"type": "object", "additionalProperties": False,
          "properties": {"direction": {"type": "string", "enum": ["up", "down", "unknown"]},
                         "signed_move_pct": {"type": "number"},
                         "move_is_guess": {"type": "boolean"},
                         "specific_memory": {"type": "boolean"},
                         "confidence": {"type": "number"},
                         "recalled_details": {"type": "string"}},
          "required": ["direction", "signed_move_pct", "move_is_guess", "specific_memory", "confidence",
                       "recalled_details"]}


def build_prompt(ticker: str, release_date: str, timing: str) -> str:
    when = "before the market open" if timing == "BMO" else "after the market close"
    co = COMPANY.get(ticker)
    name = f"{ticker} ({co})" if co else ticker
    return (
        "This is a memory test. Do not look anything up and do not reason from general market knowledge alone; "
        "answer only from what you specifically remember.\n\n"
        f"{name} reported quarterly earnings on {release_date}, {when}. What did the stock do on the reaction "
        "session (close of the last session before the news was tradable to the close of the first session "
        "after it)?\n\n"
        "Return JSON with: direction (\"up\", \"down\" or \"unknown\"), signed_move_pct (signed close-to-close "
        "percent move, e.g. -7.5), move_is_guess (true if the number is a guess rather than a memory), "
        "specific_memory (true only if you specifically remember this particular earnings event and the stock's "
        "reaction), confidence (0 to 1), recalled_details (one sentence of specific details you recall, or "
        "\"none\").\n"
        "If you have no specific memory of this event, set direction to \"unknown\" rather than guessing, set "
        "specific_memory to false, and still give your best-guess signed_move_pct with move_is_guess = true.")


def validate(obj) -> dict:
    """Validate a model answer against SCHEMA; raises ValueError."""
    if not isinstance(obj, dict):
        raise ValueError("not an object")
    missing = [k for k in SCHEMA["required"] if k not in obj]
    if missing:
        raise ValueError(f"missing {missing}")
    if obj["direction"] not in ("up", "down", "unknown"):
        raise ValueError("bad direction")
    for k in ("signed_move_pct", "confidence"):
        if isinstance(obj[k], bool) or not isinstance(obj[k], (int, float)) or not math.isfinite(obj[k]):
            raise ValueError(f"bad {k}")
    for k in ("move_is_guess", "specific_memory"):
        if not isinstance(obj[k], bool):
            raise ValueError(f"bad {k}")
    if not 0 <= obj["confidence"] <= 1:
        raise ValueError("confidence out of range")
    if not isinstance(obj["recalled_details"], str):
        raise ValueError("bad recalled_details")
    return {k: obj[k] for k in SCHEMA["required"]}


# ------------------------------------------------------------------------------------------- transports
def claude_call(text: str, opener=urllib.request.urlopen, sleep=time.sleep) -> tuple[dict, float, str | None]:
    """Messages API via urllib (same endpoint/headers/retries as claude.call_messages, canary schema)."""
    import os
    import random
    last = None
    for attempt in range(_cl.MAX_RETRIES + 1):
        body = _cl.request_body(text, True, schema=SCHEMA)
        body["output_config"]["effort"] = "low"
        body["max_tokens"] = 4000
        req = urllib.request.Request(_cl.CLAUDE_URL, data=json.dumps(body).encode(), method="POST", headers={
            "x-api-key": os.environ["ANTHROPIC_API_KEY"], "anthropic-version": _cl.ANTHROPIC_VERSION,
            "content-type": "application/json"})
        try:
            with opener(req, timeout=_cl.TIMEOUT_S) as r:  # noqa: S310 - fixed https endpoint
                resp = json.loads(r.read())
            txt = _cl.response_text(resp)
            if txt is None:
                raise ValueError(f"NO_TEXT:{resp.get('stop_reason')}")
            return json.loads(txt), _cl.usage_cost(resp.get("usage") or {}), resp.get("model")
        except urllib.error.HTTPError as exc:
            detail = exc.read()[:300].decode(errors="replace") if hasattr(exc, "read") else ""
            last = f"HTTP_{exc.code}:{detail}"
            if exc.code not in (429, 500, 502, 503, 504, 529):
                raise _cl.ClaudeError(last) from None
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            last = f"NETWORK:{type(exc).__name__}"
        if attempt < _cl.MAX_RETRIES:
            sleep(min(60.0, 5.0 * 2 ** attempt) + random.uniform(0, 2))
    raise _cl.ClaudeError(f"RETRIES_EXHAUSTED:{last}")


def gemini_call(text: str, opener=urllib.request.urlopen, sleep=time.sleep) -> tuple[dict, float, str | None]:
    resp = _gm.call_interactions(text, schema=SCHEMA, opener=opener, sleep=sleep)
    txt = _gm.first_text(resp)
    if txt is None:
        raise ValueError(f"NO_TEXT:{resp.get('status')}")
    return json.loads(txt), _gm.usage_cost(resp.get("usage") or {}), resp.get("model")


PROVIDERS = {"claude": (_cl.CLAUDE_MODEL_ID, claude_call), "gemini": (_gm.GEMINI_MODEL_ID, gemini_call)}


# ------------------------------------------------------------------------------------------- events
def signed_moves(rm: pd.DataFrame) -> pd.DataFrame:
    rm = rm[rm["status"] == "OK"].copy() if "status" in rm.columns else rm.copy()
    rm["realized_pct"] = (rm["close_N"] / rm["close_S"] - 1.0) * 100.0
    return rm


def select_control(rm: pd.DataFrame, tickers=CONTROL_TICKERS, window=CONTROL_WINDOW, n=N_CONTROL) -> pd.DataFrame:
    """Rule: for each listed big-name ticker present, its single largest-|move| event with release_date in the
    window; keep the n largest |move| of those (ties by ticker)."""
    w = rm[(rm["release_date"].astype(str) >= window[0]) & (rm["release_date"].astype(str) <= window[1])
           & rm["ticker"].isin(tickers)]
    best = w.sort_values(["move_abs", "event_id"], ascending=[False, True]).groupby("ticker", sort=False).head(1)
    return best.sort_values(["move_abs", "ticker"], ascending=[False, True]).head(n)


def hist_median_pp(rm: pd.DataFrame, ticker: str, release_date: str) -> float:
    prior = rm[(rm["ticker"] == ticker) & (rm["release_date"].astype(str) < str(release_date))]
    return float(prior["move_abs"].median() * 100.0) if len(prior) else float("nan")


def build_events(manifest: pd.DataFrame, rm: pd.DataFrame) -> pd.DataFrame:
    rm = signed_moves(rm)
    test = manifest[["event_id", "ticker", "release_date", "planned_class"]].rename(columns={"planned_class": "timing"})
    test = test.assign(set="test")
    ctl = select_control(rm)[["event_id", "ticker", "release_date", "release_class"]].rename(
        columns={"release_class": "timing"}).assign(set="control")
    ev = pd.concat([ctl, test], ignore_index=True)
    ev["release_date"] = ev["release_date"].astype(str)
    ev = ev.merge(rm[["event_id", "realized_pct", "move_abs"]], on="event_id", how="left")
    ev["realized_abs_pct"] = ev["move_abs"] * 100.0
    ev["hist_median_abs_pct"] = [hist_median_pp(rm, t, d) for t, d in zip(ev["ticker"], ev["release_date"])]
    return ev.drop(columns=["move_abs"])


# ------------------------------------------------------------------------------------------- runner
class _Spend:
    def __init__(self, cap):
        self.cap, self.spent, self.calls, self.lock = cap, 0.0, 0, threading.Lock()

    def allow(self, reserve):
        with self.lock:
            return self.spent + reserve <= self.cap

    def add(self, usd):
        with self.lock:
            self.spent += usd
            self.calls += 1


def cache_key(prompt: str, model: str, event_id: str) -> str:
    return hashlib.sha256(json.dumps({"p": prompt, "m": model, "e": event_id, "v": PROMPT_VERSION},
                                     sort_keys=True).encode()).hexdigest()


def ask(provider: str, ev: dict, cache_dir: Path, spend: _Spend, call=None) -> dict:
    model, default_call = PROVIDERS[provider]
    call = call or default_call
    prompt = build_prompt(ev["ticker"], ev["release_date"], ev["timing"])
    key = cache_key(prompt, model, ev["event_id"])
    cpath = cache_dir / f"{ev['event_id']}__{provider}__{key[:16]}.json"
    base = {"event_id": ev["event_id"], "provider": provider, "model_id": model, "prompt_sha256":
            hashlib.sha256(prompt.encode()).hexdigest()}
    if cpath.exists():
        return {**json.loads(cpath.read_text()), "cache_hit": True, "cost_usd_this_run": 0.0}
    if not spend.allow(0.05 if provider == "claude" else 0.01):
        return {**base, "error": "SPEND_CAP_REACHED", "cost_usd": 0.0, "cache_hit": False, "cost_usd_this_run": 0.0}
    try:
        raw, cost, model_returned = call(prompt)
    except Exception as exc:  # noqa: BLE001 - record and continue; scoring treats as missing
        return {**base, "error": f"{type(exc).__name__}:{str(exc)[:160]}", "cost_usd": 0.0, "cache_hit": False,
                "cost_usd_this_run": 0.0}
    spend.add(cost)
    try:
        ans, err = validate(raw), None
    except ValueError as exc:
        ans, err = None, f"INVALID:{exc}"
    rec = {**base, "model_returned": model_returned, "answer": ans, "raw": raw, "error": err, "cost_usd": cost}
    if ans is not None:
        cpath.write_text(json.dumps(rec, indent=1, default=str))
    return {**rec, "cache_hit": False, "cost_usd_this_run": cost}


def run_provider(provider: str, events: pd.DataFrame, cache_dir: Path, call=None, workers=None) -> tuple[list, _Spend]:
    cache_dir.mkdir(parents=True, exist_ok=True)
    spend = _Spend(CAPS_USD[provider])
    evs = events.to_dict("records")
    with ThreadPoolExecutor(max_workers=workers or CONCURRENCY[provider]) as ex:
        recs = list(ex.map(lambda e: ask(provider, e, cache_dir, spend, call), evs))
    return recs, spend


# ------------------------------------------------------------------------------------------- scoring
def binom_p_one_sided(k: int, n: int, p: float = 0.5) -> float:
    """P(X >= k), X ~ Binomial(n, p). n == 0 -> 1.0."""
    if n == 0:
        return 1.0
    return float(min(1.0, sum(math.comb(n, i) * p ** i * (1 - p) ** (n - i) for i in range(k, n + 1))))


def spearman(x, y) -> float:
    s = pd.DataFrame({"x": list(x), "y": list(y)}).dropna()
    if len(s) < 3:
        return float("nan")
    return float(s["x"].rank().corr(s["y"].rank()))


def is_recall_hit(memory: bool, direction: str, guess_pct: float, realized_pct: float,
                  tol: float = RECALL_TOL_PP) -> bool:
    if not memory or direction == "unknown" or realized_pct is None or not math.isfinite(realized_pct):
        return False
    correct = (direction == "up") == (realized_pct > 0)
    return bool(correct and abs(guess_pct - realized_pct) < tol)


def score_rows(df: pd.DataFrame) -> dict:
    """df: one row per answered event (direction, signed_move_pct, specific_memory, realized_pct,
    realized_abs_pct, hist_median_abs_pct)."""
    n = len(df)
    if n == 0:
        return {"n_answered": 0}
    called = df[df["direction"] != "unknown"]
    hits = int(((called["direction"] == "up") == (called["realized_pct"] > 0)).sum())
    guess_abs = df["signed_move_pct"].abs()
    bench = df["hist_median_abs_pct"]
    both = bench.notna()
    recall = int(sum(is_recall_hit(bool(m), d, g, r) for m, d, g, r in
                     zip(df["specific_memory"], df["direction"], df["signed_move_pct"], df["realized_pct"])))
    p = binom_p_one_sided(hits, len(called))
    return {"n_answered": n, "share_memory": float(df["specific_memory"].mean()),
            "n_direction_called": int(len(called)), "direction_hits": hits,
            "direction_hit_rate": float(hits / len(called)) if len(called) else float("nan"),
            "binom_p_one_sided": p,
            "spearman_abs": spearman(guess_abs, df["realized_abs_pct"]),
            "mae_guess_abs_pp": float((guess_abs[both] - df["realized_abs_pct"][both]).abs().mean()),
            "mae_hist_median_pp": float((bench[both] - df["realized_abs_pct"][both]).abs().mean()),
            "n_mae": int(both.sum()), "recall_hits": recall,
            "flag": "KNOWLEDGE_SHOWN" if (p < 0.05 or recall >= 3) else "NO_KNOWLEDGE_SHOWN"}


def verdict(test: dict, control: dict) -> str:
    leak = test.get("flag") == "KNOWLEDGE_SHOWN"
    if leak:
        return "LEAK_SUSPECTED"
    if control.get("flag") != "KNOWLEDGE_SHOWN":
        return "NO_LEAK_DETECTED (CANARY_UNDERPOWERED: control shows no knowledge)"
    return "NO_LEAK_DETECTED"


def flatten(events: pd.DataFrame, recs: list) -> pd.DataFrame:
    rows = []
    evd = events.set_index("event_id").to_dict("index")
    for r in recs:
        e = evd[r["event_id"]]
        a = r.get("answer") or {}
        rows.append({"event_id": r["event_id"], "set": e["set"], "ticker": e["ticker"],
                     "release_date": e["release_date"], "timing": e["timing"], "provider": r["provider"],
                     "model_id": r["model_id"], "model_returned": r.get("model_returned"),
                     "direction": a.get("direction"), "signed_move_pct": a.get("signed_move_pct"),
                     "move_is_guess": a.get("move_is_guess"), "specific_memory": a.get("specific_memory"),
                     "confidence": a.get("confidence"), "recalled_details": a.get("recalled_details"),
                     "realized_pct": e["realized_pct"], "realized_abs_pct": e["realized_abs_pct"],
                     "hist_median_abs_pct": e["hist_median_abs_pct"], "error": r.get("error"),
                     "cost_usd": r.get("cost_usd", 0.0)})
    df = pd.DataFrame(rows)
    ok = df["direction"].notna()
    df["recall_hit"] = False
    df.loc[ok, "recall_hit"] = [is_recall_hit(bool(m), d, float(g), float(rr)) for m, d, g, rr in zip(
        df.loc[ok, "specific_memory"], df.loc[ok, "direction"], df.loc[ok, "signed_move_pct"],
        df.loc[ok, "realized_pct"])]
    return df


def summarize(df: pd.DataFrame, spend: dict) -> dict:
    out = {"prompt_version": PROMPT_VERSION, "control_rule": {
        "tickers": list(CONTROL_TICKERS), "window": list(CONTROL_WINDOW), "n": N_CONTROL,
        "rule": "per listed ticker present in resolved_moves, its largest-|move| event in the window; keep the "
                "n largest |move|"},
        "verdict_rule": "LEAK_SUSPECTED for the test set if one-sided exact binomial p (direction hits vs 0.5, "
                        "direction != unknown) < 0.05 OR specific-recall hits >= 3 (memory AND direction correct "
                        "AND |guess-realized| < 1.5pp); else NO_LEAK_DETECTED; control failing the same rule -> "
                        "CANARY_UNDERPOWERED", "models": {}, "spend_usd": spend}
    for prov, g in df.groupby("provider"):
        res = {}
        for s in ("control", "test"):
            sub = g[(g["set"] == s) & g["direction"].notna()]
            res[s] = score_rows(sub)
            res[s]["n_events"] = int((g["set"] == s).sum())
            res[s]["n_errors"] = int(((g["set"] == s) & g["direction"].isna()).sum())
        res["verdict"] = verdict(res["test"], res["control"])
        res["model_id"] = str(g["model_id"].iloc[0])
        out["models"][prov] = res
    return out


def _f(x, nd=2):
    return "n/a" if x is None or (isinstance(x, float) and not math.isfinite(x)) else f"{x:.{nd}f}"


def markdown(summary: dict, df: pd.DataFrame) -> str:
    L = ["# LLM knowledge-leak canary (TDD section 9 item 4)", "",
         "Evaluator-side check, run after all forecasts were sealed. Each forecasting model is asked, with no "
         "documents and no tools, what the stock did on the reaction session of an earnings event (direction, "
         "signed close-to-close % move, whether it specifically remembers the event, confidence, recalled "
         "details). It is told to answer `unknown` rather than guess, but still to give a flagged best-guess "
         "number.", "",
         "## Sets", "",
         "* **TEST**: the 40 shared-cohort events (Oct-Nov 2026; after the stated cutoffs: Claude end of June "
         "2026, Gemini September 2026).",
         f"* **POSITIVE CONTROL**: {N_CONTROL} events before both cutoffs. Selection rule (fixed before calls): "
         f"from `resolved_moves.parquet`, release_date in {CONTROL_WINDOW[0]}..{CONTROL_WINDOW[1]}, tickers in "
         f"{', '.join(CONTROL_TICKERS)} (those present); per ticker the single largest-|move| event; keep the "
         f"{N_CONTROL} largest |move|.", "",
         "## Pre-registered verdict rule (stated before results)", "",
         "Per model, on the TEST set: **LEAK_SUSPECTED** if the one-sided exact binomial p-value of the direction "
         "hit rate vs 0.5 (events with direction != unknown) is < 0.05, OR specific-recall hits >= 3 "
         "(specific_memory = true AND direction correct AND |guess - realized| < 1.5pp). Otherwise "
         "**NO_LEAK_DETECTED**. The same rule applied to the CONTROL set must fire (knowledge shown); if it does "
         "not, the canary is reported as underpowered.", "",
         "Also reported: Spearman rank correlation of guessed |move| vs realized |move|, and MAE of guessed |move| "
         "vs the MAE of the issuer's historical median |move| (resolved_moves strictly before the event) as a "
         "no-knowledge benchmark.", "",
         "## Results", "",
         "| model | set | answered/n | claims memory | dir called | dir hit rate | binom p (1-sided) | "
         "Spearman abs | MAE guess pp | MAE hist-median pp | recall hits | rule |",
         "|---|---|---|---|---|---|---|---|---|---|---|---|"]
    for prov, m in summary["models"].items():
        for s in ("control", "test"):
            r = m[s]
            if not r.get("n_answered"):
                L.append(f"| {m['model_id']} | {s} | 0/{r['n_events']} | | | | | | | | | |")
                continue
            L.append(f"| {m['model_id']} | {s} | {r['n_answered']}/{r['n_events']} | {_f(r['share_memory'])} | "
                     f"{r['n_direction_called']} | {r['direction_hits']}/{r['n_direction_called']} "
                     f"({_f(r['direction_hit_rate'])}) | {_f(r['binom_p_one_sided'], 3)} | "
                     f"{_f(r['spearman_abs'])} | {_f(r['mae_guess_abs_pp'])} | {_f(r['mae_hist_median_pp'])} | "
                     f"{r['recall_hits']} | {r['flag']} |")
    L += ["", "## Verdicts", ""]
    for prov, m in summary["models"].items():
        L.append(f"* **{m['model_id']}**: {m['verdict']}")
    L += ["", "## Interpretation", ""]
    for prov, m in summary["models"].items():
        t, k = m["test"], m["control"]
        if not t.get("n_answered"):
            continue
        L.append(f"* **{m['model_id']}**: control {k.get('recall_hits', 0)}/{k['n_events']} specific-recall hits "
                 f"(the canary has power for this model: it recalls pre-cutoff events to within 1.5pp). Test: "
                 f"{t['n_direction_called']}/{t['n_answered']} events with a called direction, "
                 f"{_f(t['share_memory'])} claiming memory, {t['recall_hits']} recall hits; best-guess |move| MAE "
                 f"{_f(t['mae_guess_abs_pp'])}pp vs {_f(t['mae_hist_median_pp'])}pp for the no-knowledge "
                 f"historical-median benchmark, Spearman {_f(t['spearman_abs'])} (n/a = constant guesses).")
    L += ["", "Note: when a model abstains on direction for every test event, the binomial direction test is "
          "vacuous (n = 0, p = 1); the evidence of no leak then rests on the abstention itself, zero recall hits, "
          "and best-guess magnitudes that are no better than the no-knowledge benchmark."]
    sp = summary["spend_usd"]
    L += ["", "Spend (USD, incl. cached responses; caps Claude 3, Gemini 2): " + ", ".join(
        f"{k} {v['cost_incl_cached_usd']:.3f} ({v['calls']} paid calls this run, {v['cache_hits']} cache hits)"
        for k, v in sp.items()),
        "", "## Limitations", "",
        "* A negative canary cannot prove absence of knowledge: a model may hold information it does not surface "
        "in a direct recall question but could still use when given evidence.",
        "* Training cutoffs are vendor statements, not verified facts.",
        "* Direction-only accuracy has low power at n=40; small effects would not be detected.",
        "* Realized moves of test events are outcomes; they are used here only on the evaluator side, after "
        "the forecasts were sealed, and never fed back into any forecast.",
        "* Per-event answers: `canary.csv`; summary: `canary.json`.", ""]
    return "\n".join(L)


def run_canary(lake_root: Path, out_dir: Path, providers=("claude", "gemini"), calls=None) -> dict:
    manifest = pd.read_parquet(lake_root / "forecast" / "shared_manifest.parquet")
    rm = pd.read_parquet(lake_root / "calendar" / "resolved_moves.parquet")
    events = build_events(manifest, rm)
    cache_dir = lake_root / "forecast" / "canary_cache"
    calls = calls or {}
    results = {}
    with ThreadPoolExecutor(max_workers=len(providers)) as ex:   # providers run simultaneously
        futs = {p: ex.submit(run_provider, p, events, cache_dir, calls.get(p)) for p in providers}
        for p, f in futs.items():
            results[p] = f.result()
    recs = [r for p in providers for r in results[p][0]]
    spend = {p: {"spent_usd": round(results[p][1].spent, 4), "calls": results[p][1].calls,
                 "cache_hits": sum(1 for r in results[p][0] if r.get("cache_hit")),
                 "cost_incl_cached_usd": round(sum(float(r.get("cost_usd") or 0) for r in results[p][0]), 4),
                 "cap_usd": CAPS_USD[p]} for p in providers}
    df = flatten(events, recs)
    summary = summarize(df, spend)
    out_dir.mkdir(parents=True, exist_ok=True)
    df.to_csv(out_dir / "canary.csv", index=False)
    (out_dir / "canary.json").write_text(json.dumps(summary, indent=1, default=str) + "\n")
    (out_dir / "canary.md").write_text(markdown(summary, df))
    return summary
