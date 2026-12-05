"""CLI: python -m desk.forecast {run,seal-prospective,score,manifest} (section 16.2).

    python -m desk.forecast run --cohort shared [--dry-run] [--agent auto|off] [--max-usd 30]
    python -m desk.forecast --cohort shared --dry-run            # acceptance form (A6, 14.4)
    python -m desk.forecast seal-prospective --events AVGO-2026Q4,COST-2027Q1
    python -m desk.forecast score --outcomes PATH                # evaluator-side only (A9)
"""
from __future__ import annotations

import argparse
import json
import sys
from dataclasses import replace

from .config import ForecastConfig


def _cfg(a) -> ForecastConfig:
    cfg = ForecastConfig()
    if getattr(a, "max_usd", None) is not None:
        cfg = replace(cfg, max_spend_usd=a.max_usd)
    if getattr(a, "concurrency", None):
        cfg = replace(cfg, max_concurrency=min(4, a.concurrency))
    return cfg


def main(argv=None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    if not argv or argv[0].startswith("-"):
        argv = ["run"] + argv
    p = argparse.ArgumentParser(prog="desk.forecast")
    sub = p.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("run", help="shared-cohort move forecasts (baseline + agent)")
    r.add_argument("--cohort", default="shared", choices=["shared"])
    r.add_argument("--dry-run", action="store_true", help="no writes, no LLM calls; print plan and baseline")
    r.add_argument("--agent", default="auto", choices=["auto", "off"])
    r.add_argument("--provider", default="auto", choices=["auto", "claude", "anthropic", "gemini"])
    r.add_argument("--moves-source", default="auto", choices=["auto", "lake", "earningswatcher"])
    r.add_argument("--max-usd", type=float, default=None)
    r.add_argument("--concurrency", type=int, default=None)
    r.add_argument("--limit", type=int, default=None, help="first N manifest events only (debug)")
    r.add_argument("--config", default=None, help="accepted for CLI compatibility (16.2); defaults are built in")
    s = sub.add_parser("seal-prospective", help="seal AVGO / COST prospective forecasts")
    s.add_argument("--events", default="AVGO-2026Q4,COST-2027Q1")
    s.add_argument("--agent", default="auto", choices=["auto", "off"])
    s.add_argument("--provider", default="auto", choices=["auto", "claude", "anthropic", "gemini"])
    s.add_argument("--dry-run", action="store_true")
    s.add_argument("--force", action="store_true", help="re-issue (keeps the superseded file)")
    s.add_argument("--max-usd", type=float, default=None)
    sc = sub.add_parser("score", help="evaluator-side WIS report (reads outcomes you pass in)")
    sc.add_argument("--forecasts", default=None)
    sc.add_argument("--outcomes", default=None, help="parquet with event_id, move_abs, release_date")
    sub.add_parser("manifest", help="build and write the shared manifest only")
    ca = sub.add_parser("canary", help="evaluator-side LLM knowledge-leak canary (TDD 9 item 4)")
    ca.add_argument("--providers", default="claude,gemini")
    ca.add_argument("--out", default="results/forecast_cohort")
    a = p.parse_args(argv)
    cfg = _cfg(a)
    if a.cmd in ("run", "seal-prospective") and not getattr(a, "dry_run", False) and a.agent != "off":
        from .gemini import load_key_files   # NOT FOR DEPLOYMENT: local key files -> process env
        load_key_files()

    if a.cmd == "run":
        from .runner import run_shared
        res = run_shared(cfg, dry_run=a.dry_run, agent=a.agent, moves_source=a.moves_source, limit=a.limit,
                         provider=a.provider)
        card = res["card"]
        print(json.dumps({"agent": card["agent"]["status"], "counts": card["counts"],
                          "denominators": {k: card["manifest"][k] for k in ("n_events", "n_execution", "n_cohort")},
                          "im_f_available": card["im_f_available"], "tau": card["tau"],
                          "shadow": card["shadow_counts"],
                          "wrote": None if a.dry_run else str(cfg.out_dir / "move_forecasts.parquet")}, indent=1))
        return 0
    if a.cmd == "seal-prospective":
        from .prospective import seal_prospective
        from .config import PROSPECTIVE_ALIASES as alias  # legacy / 16.2 ids -> current event ids
        seal_prospective(cfg, [alias.get(e.strip(), e.strip()) for e in a.events.split(",") if e.strip()], agent=a.agent,
                         dry_run=a.dry_run, force=a.force, provider=a.provider)
        return 0
    if a.cmd == "canary":
        from pathlib import Path

        from .canary import run_canary
        from .gemini import load_key_files   # NOT FOR DEPLOYMENT: local key files -> process env
        load_key_files()
        summ = run_canary(cfg.lake_root, Path(a.out), tuple(x.strip() for x in a.providers.split(",") if x.strip()))
        print(json.dumps({k: v["verdict"] for k, v in summ["models"].items()} | {"spend": summ["spend_usd"]},
                         indent=1))
        return 0
    if a.cmd == "manifest":
        from .manifest import build_shared_manifest, write_shared_manifest
        print(json.dumps(write_shared_manifest(cfg, build_shared_manifest(cfg)), indent=1))
        return 0
    if a.cmd == "score":
        import pandas as pd

        from desk.contracts.config import load_config

        from .scoring import comparison_markdown, model_comparison, score_report
        fc = pd.read_parquet(a.forecasts or cfg.out_dir / "move_forecasts.parquet")
        if a.outcomes:
            oc = pd.read_parquet(a.outcomes)
        else:  # evaluator convenience: realized moves of manifest events from the A1/A2 lake
            oc = pd.read_parquet(cfg.lake_root / "calendar" / "resolved_moves.parquet")
            oc = oc[oc["status"] == "OK"] if "status" in oc.columns else oc
        oc = oc[oc["event_id"].isin(set(fc["event_id"]))][["event_id", "move_abs", "release_date"]]
        ev = load_config().evaluation
        boot = {"resamples": ev.resamples, "seed": ev.seed, "interval": float(ev.interval)}
        base = fc[fc["source"] == "HIST_BASELINE"]
        agents = fc[fc["source"] == "AGENT"]
        rep = {"n_outcomes": int(len(oc)), "bootstrap": boot, "by_model": {}}
        for mid, g in agents.groupby("model_id"):   # 8.4 report per AGENT model (when-answered + deployable)
            rep["by_model"][str(mid)] = score_report(pd.concat([base, g], ignore_index=True), oc, **boot)
        if not len(agents):
            rep["by_model"]["HIST_BASELINE"] = score_report(base, oc, **boot)
        (cfg.out_dir / "forecast_scores.json").write_text(json.dumps(rep, indent=1, default=str) + "\n")
        cmp_ = model_comparison(fc, oc, **boot)
        cmp_.update({"n_outcomes": int(len(oc)), "bootstrap": boot,
                     "forecasts_file": str(a.forecasts or cfg.out_dir / "move_forecasts.parquet")})
        (cfg.out_dir / "model_comparison.json").write_text(json.dumps(cmp_, indent=1, default=str) + "\n")
        md = comparison_markdown(cmp_)
        (cfg.out_dir / "model_comparison.md").write_text(md)
        print(md)
        return 0
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
