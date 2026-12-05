"""Orchestration: shared-cohort forecasts (baseline + agent), IM_f benchmarks, shadow inputs, run card."""
from __future__ import annotations

import json
import subprocess
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import datetime, timezone

import numpy as np
import pandas as pd

from . import agent as agent_mod
from . import claude as claude_mod
from . import gemini as gemini_mod
from .baseline import BASELINE_MODEL_ID, BASELINE_PROMPT_HASH, BaselineInputs, HistBaseline
from .config import UNIVERSE, ForecastConfig
from .data import MoveStore, load_events, t_f_for
from .implied import ImpliedMove, implied_move_at
from .manifest import build_shared_manifest, write_shared_manifest
from .record import IssuedForecast, to_row
from .shadow import selection_counts, selection_inputs, tau_from_train
from .tools import Toolbox


def git_sha() -> str:
    try:
        return subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=str(__import__("pathlib").Path(__file__).parent),
                                       text=True).strip()
    except Exception:  # noqa: BLE001
        return "unknown"


def provider_cap(cfg: ForecastConfig, prov: str | None) -> float:
    caps = {"gemini": gemini_mod.GEMINI_CAP_USD, "claude": claude_mod.CLAUDE_CAP_USD}
    return min(cfg.max_spend_usd, caps[prov]) if prov in caps else cfg.max_spend_usd


def merge_forecast_rows(path, new: pd.DataFrame) -> tuple[pd.DataFrame, int]:
    """Merge, never replace: rows are keyed by (event_id, source, model_id). New rows win; existing rows with a
    key not in ``new`` are kept (e.g. the other AGENT model's rows, or an agent row this run could not
    re-forecast) as long as the event is in the current manifest (``new``'s events)."""
    from pathlib import Path
    p = Path(path)
    if not p.exists():
        return new, 0
    old = pd.read_parquet(p)
    key = ["event_id", "source", "model_id"]
    if not set(key) <= set(old.columns):
        return new, 0
    have = set(map(tuple, new[key].astype(str).to_numpy()))
    mask = np.array([tuple(k) not in have for k in old[key].astype(str).to_numpy()], dtype=bool)
    keep = old[mask & old["event_id"].isin(set(new["event_id"])).to_numpy()]
    keep = keep[keep["source"] != "HIST_BASELINE"]          # baseline is recomputed for every manifest event
    if not len(keep):
        return new, 0
    merged = pd.concat([new, keep], ignore_index=True)
    return merged.sort_values(["t_f_utc", "event_id", "source", "model_id"], kind="stable").reset_index(drop=True), int(len(keep))


def baseline_payload(f: IssuedForecast, inp: BaselineInputs) -> dict:
    return {"evidence_id": f"baseline:{f.forecast_id}", "status": f.status,
            "quantiles": {k: float(v) for k, v in sorted(f.quantiles.items())},
            "issuer_mean_prior_moves": inp.hist_mean, "issuer_median_prior_moves": inp.hist_median,
            "k_prior_moves": inp.k_used, "pool_n": inp.pool_n, "reason": inp.reason,
            "method": "issuer mean of prior moves (K<=12, min 4) x pooled quantiles of normalized moves"}


def im_payload(im: ImpliedMove) -> dict:
    d = {"evidence_id": f"im_f:{im.event_id}", "im_f": im.im_f, "status": im.reason}
    if im.im_f is not None:
        d.update({"spot_mid": im.spot_mid, "spot_basis": im.spot_basis, "strike": im.strike,
                  "expiration": im.expiration, "package_mid": im.package_mid,
                  "package_bid": im.package_bid, "package_ask": im.package_ask})
    return d


def _ev_dict(r, cutoff: datetime, issued_at: datetime, horizon_note: str | None = None) -> dict:
    d = {"event_id": r.event_id, "ticker": r.ticker, "release_date": pd.Timestamp(r.release_date).date().isoformat(),
         "planned_class": r.planned_class, "S": pd.Timestamp(r.S).date().isoformat(),
         "N": pd.Timestamp(r.N).date().isoformat(), "cutoff": cutoff.isoformat(), "issued_at": issued_at}
    if horizon_note:
        d["horizon_note"] = horizon_note
    return d


def compute_benchmarks(cfg: ForecastConfig, rows: pd.DataFrame) -> dict[str, ImpliedMove]:
    out = {}
    for r in rows.itertuples():
        tf = pd.Timestamp(r.t_f_utc).to_pydatetime()
        out[r.event_id] = implied_move_at(cfg, r.event_id, r.ticker, pd.Timestamp(r.S).date(),
                                          pd.Timestamp(r.N).date(), tf)
    return out


def compute_tau(cfg: ForecastConfig, hb: HistBaseline) -> tuple[dict, pd.DataFrame]:
    """tau_med over Train rows of the execution manifest (six issuers, partition 'train')."""
    ev = load_events(cfg)
    tr = ev[ev["partition"] == "train"]
    tr = (tr[tr["universe"] == "six"] if "universe" in tr.columns else tr[tr["ticker"].isin(UNIVERSE)]).copy()
    if "through_supported" in tr.columns:
        tr = tr[tr["through_supported"].astype(bool)]
    tr["S"] = pd.to_datetime(tr["S"]).dt.date
    tr["N"] = pd.to_datetime(tr["N"]).dt.date
    tr["t_f_utc"] = [pd.Timestamp(t_f_for(s)) for s in tr["S"]]
    bms = compute_benchmarks(cfg, tr)
    rows = []
    for r in tr.itertuples():
        inp = hb.inputs(r.ticker, pd.Timestamp(r.t_f_utc).to_pydatetime())
        im = bms[r.event_id]
        rho = (inp.hist_median / im.im_f) if (inp.hist_median is not None and im.im_f) else np.nan
        rows.append({"event_id": r.event_id, "ticker": r.ticker, "im_f": im.im_f, "im_reason": im.reason,
                     "hist_median": inp.hist_median, "k": inp.k_used, "rho_med": rho})
    df = pd.DataFrame(rows)
    return tau_from_train(df) if len(df) else {"tau_med": None, "n_train_rows": 0, "n_train_events": 0}, df


def run_shared(cfg: ForecastConfig, dry_run: bool = False, agent: str = "auto", moves_source: str = "auto",
               limit: int | None = None, log=print, provider: str = "auto") -> dict:
    started = datetime.now(timezone.utc)
    manifest = build_shared_manifest(cfg)
    den = write_shared_manifest(cfg, manifest, dry_run=dry_run)
    log(f"[manifest] {den['n_events']} events ({den['n_execution']} execution + {den['n_cohort']} cohort); "
        f"quotes {den['n_quotes_available']}; sha256 {den['manifest_sha256'][:12]}")
    store = MoveStore.load(cfg, moves_source)
    hb = HistBaseline(store)
    log(f"[moves] basis={store.basis} rows={len(store.df)} tickers={store.df['ticker'].nunique()}")
    rows = manifest if limit is None else manifest.head(limit)
    bms = compute_benchmarks(cfg, rows)
    n_im = sum(1 for b in bms.values() if b.im_f is not None)
    log(f"[im_f] benchmark available for {n_im}/{len(rows)} events")

    forecasts: list[IssuedForecast] = []
    binputs: dict[str, BaselineInputs] = {}
    for r in rows.itertuples():
        tf = pd.Timestamp(r.t_f_utc).to_pydatetime()
        im = bms[r.event_id]
        f, inp = hb.forecast(r.event_id, r.ticker, tf, im_f=im.im_f,
                             extra_flags=() if im.im_f is not None else (im.reason,))
        forecasts.append(f)
        binputs[r.event_id] = inp

    # ---------------------------------------------------------------- agent
    agent_status = "NOT_REQUESTED"
    prov = agent_mod.choose_provider(provider) if agent != "off" else None
    cap = provider_cap(cfg, prov)
    spend = agent_mod.SpendTracker(cap)
    agent_results = {}
    agent_model_id, agent_prompt_hash = cfg.model_id, agent_mod.PROMPT_HASH
    if prov == "gemini":
        agent_model_id, agent_prompt_hash = gemini_mod.GEMINI_MODEL_ID, gemini_mod.PROMPT_HASH
    elif prov == "claude":
        agent_model_id, agent_prompt_hash = claude_mod.CLAUDE_MODEL_ID, gemini_mod.PROMPT_HASH
    if agent != "off":
        if dry_run:
            agent_status = "NOT_RUN_DRY_RUN"
        elif prov is None:
            agent_status = "NOT_RUN_NO_API_KEY"
        else:
            agent_status = f"RUN:{prov}"
            base_by_event = {f.event_id: f for f in forecasts}

            def one(r):
                tf = pd.Timestamp(r.t_f_utc).to_pydatetime()
                im = bms[r.event_id]
                bp = baseline_payload(base_by_event[r.event_id], binputs[r.event_id])
                ip = im_payload(im)
                tb = Toolbox(cfg, r.ticker, r.event_id, tf, store, bp, ip)
                extra = json.dumps({"moves": store.content_hash()[:16], "manifest": den["manifest_sha256"][:16]})
                if prov == "claude":
                    return r.event_id, claude_mod.run_claude_agent(cfg, _ev_dict(r, tf, tf), tb, im.im_f, spend,
                                                                   extra_input_hash=extra)
                if prov == "gemini":
                    return r.event_id, gemini_mod.run_gemini_agent(cfg, _ev_dict(r, tf, tf), tb, im.im_f, spend,
                                                                   extra_input_hash=extra)
                return r.event_id, agent_mod.run_agent(cfg, _ev_dict(r, tf, tf), tb, bp, ip, im.im_f, spend,
                                                       extra_input_hash=extra)

            workers = {"gemini": gemini_mod.MAX_CONCURRENCY, "claude": claude_mod.MAX_CONCURRENCY}.get(prov, cfg.max_concurrency)
            workers = min(workers, 4)
            with ThreadPoolExecutor(max_workers=workers) as ex:
                for eid, res in ex.map(one, list(rows.itertuples())):
                    agent_results[eid] = res
                    if res.forecast is not None:
                        forecasts.append(res.forecast)
                    log(f"[agent] {eid}: {res.forecast.status if res.forecast else res.error} "
                        f"cost=${res.cost_usd:.3f}{' cache' if res.cache_hit else ''}")
    log(f"[agent] status={agent_status} spent=${spend.spent_usd:.2f} cap=${cfg.max_spend_usd:.2f}")

    # ---------------------------------------------------------------- outputs
    df = pd.DataFrame([to_row(f) for f in forecasts])
    meta = manifest.set_index("event_id")
    df["ticker"] = df["event_id"].map(meta["ticker"])
    df["release_date"] = df["event_id"].map(meta["release_date"]).astype(str)
    df["component"] = df["event_id"].map(meta["component"])
    df["t_f_utc"] = df["event_id"].map(meta["t_f_utc"])
    df["hist_k"] = df["event_id"].map(lambda e: binputs[e].k_used)
    df["hist_median"] = df["event_id"].map(lambda e: binputs[e].hist_median)
    df["rationale"] = [agent_results[e].rationale if (s == "AGENT" and e in agent_results) else ""
                       for e, s in zip(df["event_id"], df["source"])]
    bm = pd.DataFrame([{**b.to_dict()} for b in bms.values()])

    tau, train_df = compute_tau(cfg, hb)
    a = df[df["source"] == "AGENT"].set_index("event_id")
    sh_in = pd.DataFrame({"event_id": list(bms.keys())})
    sh_in["im_f"] = sh_in["event_id"].map(lambda e: bms[e].im_f).astype(float)
    sh_in["hist_median"] = sh_in["event_id"].map(lambda e: binputs[e].hist_median).astype(float)
    sh_in["agent_q50"] = sh_in["event_id"].map(a["q50"]) if len(a) else np.nan
    sh_in["agent_status"] = sh_in["event_id"].map(a["status"]).fillna("MISSING") if len(a) else "MISSING"
    shadow = selection_inputs(sh_in, tau["tau_med"])
    log(f"[shadow] tau_med={tau['tau_med']} from {tau['n_train_rows']}/{tau['n_train_events']} train rows; "
        f"counts={selection_counts(shadow)}")

    counts = df.groupby(["source", "status"]).size().rename("n").reset_index().to_dict(orient="records")
    card = {"command": "forecast run --cohort shared", "mode": "HISTORICAL", "dry_run": dry_run,
            "started_at": started.isoformat(), "finished_at": datetime.now(timezone.utc).isoformat(),
            "git_sha": git_sha(), "manifest": den, "moves_basis": store.basis, "moves_hash": store.content_hash(),
            "baseline": {"model_id": BASELINE_MODEL_ID, "prompt_hash": BASELINE_PROMPT_HASH},
            "agent": {"status": agent_status, "provider": prov, "model_id": agent_model_id, "prompt_hash": agent_prompt_hash,
                      "spent_usd": round(spend.spent_usd, 4), "cap_usd": cfg.max_spend_usd,
                      "spend_cap_hit": spend.stopped, "calls": spend.calls,
                      "errors": {e: r.error for e, r in agent_results.items() if r.error}},
            "im_f_available": n_im, "counts": counts, "tau": tau, "shadow_counts": selection_counts(shadow)}
    if not dry_run:
        cfg.out_dir.mkdir(parents=True, exist_ok=True)
        merged, n_kept = merge_forecast_rows(cfg.out_dir / "move_forecasts.parquet", df)
        card["merge"] = {"rows_written": int(len(merged)), "kept_other_rows": n_kept}
        log(f"[merge] kept {n_kept} existing rows of other AGENT models / events not re-forecast; wrote {len(merged)}")
        merged.to_parquet(cfg.out_dir / "move_forecasts.parquet", index=False)
        bm.to_parquet(cfg.out_dir / "benchmarks_im_f.parquet", index=False)
        shadow.to_parquet(cfg.out_dir / "shadow_inputs.parquet", index=False)
        train_df.to_parquet(cfg.out_dir / "shadow_tau_train_rows.parquet", index=False)
        (cfg.out_dir / "forecast_run.json").write_text(json.dumps(card, indent=2, default=str) + "\n")
    log(f"[counts] {counts}")
    return {"card": card, "forecasts": df, "benchmarks": bm, "shadow": shadow}
