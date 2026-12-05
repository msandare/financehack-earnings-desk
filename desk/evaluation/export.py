"""Public export (sections 6.6, 12.4): derived aggregates and per-event decision rows only.

No raw quote series (no journal, fills, nav grid or leg quotes), a rights_class column on every row, and a final
scan that refuses to publish if any secret environment value appears in the output.
"""
from __future__ import annotations

import json
import os
from pathlib import Path

from desk.contracts.env import RUN_FILES, SECRET_VARS
from desk.evaluation.rundir import read_csv, read_run, write_csv

PUBLIC_DECISION_COLUMNS = [
    "run_id", "account_id", "arm", "policy", "event_id", "issuer", "partition", "action", "primary_reason", "flags",
    "v", "limit", "authorized_quantity", "realized_pnl_cents", "research_cost_usd", "nav_complete", "rights_class",
]
AGGREGATE_KEYS = ("run_id", "mode", "config_hash", "seal", "evidence_level", "funnel", "comparisons", "hypotheses",
                  "conclusion", "reliability", "labels", "stress")
ACCOUNT_KEYS = ("account_id", "policy", "arm", "rows", "buys", "passes", "closed", "open", "nav_complete",
                "trading_roi_pct", "economic_roi_pct", "per_package", "reasons", "pnl_by_issuer_cents", "risk")
FORECAST_KEYS = ("counts", "scored_events", "HIST_BASELINE", "AGENT_deployable", "AGENT_when_answered",
                 "paired_deployable", "paired_when_answered", "h4_verdict")


def rights_class(mode: str) -> str:
    return "SYNTHETIC_FIXTURE" if mode == "FIXTURE" else "DERIVED_FROM_LICENSED_OPRA_NO_RAW_QUOTES"


def _secrets() -> list[str]:
    return [v for k in SECRET_VARS if (v := os.environ.get(k)) and len(v) >= 6]


def export_public(run_dir: str | Path, out_dir: str | Path) -> Path:
    """Write out_dir/{public_decisions.csv, public_summary.json}; returns out_dir."""
    rd = read_run(run_dir)
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    rc = rights_class(rd.mode)
    rows = [{**r, "rights_class": rc} for r in rd.decisions]
    write_csv(out / "public_decisions.csv", PUBLIC_DECISION_COLUMNS, rows)
    card_p = Path(run_dir) / RUN_FILES["scorecard_json"]
    card = json.loads(card_p.read_text(encoding="utf-8")) if card_p.exists() else {}
    summary = {k: card[k] for k in AGGREGATE_KEYS if k in card}
    summary["accounts"] = {a: {k: v[k] for k in ACCOUNT_KEYS if k in v} for a, v in card.get("accounts", {}).items()}
    if "forecast" in card:
        summary["forecast"] = {k: card["forecast"][k] for k in FORECAST_KEYS if k in card["forecast"]}
    summary["rights_class"] = rc
    summary["rows"] = len(rows)
    summary["note"] = ("Derived aggregates and per-event decision rows only; raw OPRA quotes, journals, fills and "
                       "valuation grids are not exported (6.6).")
    if not card:
        summary["note"] += " scorecard.json absent: run `desk evaluate` first for aggregates."
    (out / "public_summary.json").write_text(json.dumps(summary, indent=1, sort_keys=True) + "\n", encoding="utf-8")
    missing = Path(run_dir) / RUN_FILES["missingness"]
    if missing.exists():
        mrows = [{**r, "rights_class": rc} for r in read_csv(missing)]
        write_csv(out / "public_missingness.csv", ["scope", "partition", "policy", "reason", "count", "rights_class"],
                  mrows)
    secrets = _secrets()
    written = [out / n for n in ("public_decisions.csv", "public_summary.json", "public_missingness.csv")]
    written = [f for f in written if f.exists()]
    if secrets and any(s in f.read_text(encoding="utf-8", errors="ignore") for f in written for s in secrets):
        for f in written:   # remove only what this export wrote
            f.unlink()
        raise RuntimeError("public export aborted: a secret value appeared in the output")
    return out
