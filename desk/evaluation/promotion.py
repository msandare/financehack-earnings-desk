"""H5 promotion-criteria evaluator (section 8.5): criteria C1-C4 per agent model, computed from data.

C1 (8.5.1) paired WIS (agent - HIST_BASELINE) mean < 0 and 80% event-cluster bootstrap upper bound < 0
   (clusters = release dates; 2,000 resamples; seed 20261205) on >= 30 answered events.
C2 (8.5.2) held-out exit-bid MAE (USD/share): challenger + agent feature below challenger alone.
C3 (8.5.3) AGENT_GATED economic ROI (after agent inference cost) >= HIST_GATED economic ROI on the same rows.
C4 (8.5.4) C1 direction (agent mean WIS below baseline) on >= 10 prospective events. Truly prospective events
   (sealed forecasts) count only once their realized moves exist; a caller-chosen cutoff enables a clearly
   labelled PSEUDO-PROSPECTIVE mode on historical events released on or after the cutoff.

Overall: PROMOTED only when all four are MET; else NOT PROMOTED with the failing and missing criteria listed.
This module never changes the scorecard's H5 field (still NOT PROMOTED by construction, 18.8).
"""
from __future__ import annotations

import csv
import json
import os
import sys
from collections.abc import Iterable, Mapping
from datetime import date, datetime, time, timezone
from decimal import Decimal
from pathlib import Path
from zoneinfo import ZoneInfo

from desk.contracts.enums import Verdict
from desk.evaluation.bootstrap import cluster_bootstrap_ci
from desk.evaluation.wis import validate_quantiles, wis

MET, NOT_MET, NOT_EVALUABLE = "MET", "NOT_MET", "NOT_EVALUABLE"
PROMOTED = "PROMOTED"
NOT_PROMOTED = Verdict.NOT_PROMOTED.value
BASELINE = "HIST_BASELINE"
PSEUDO_MODE = "pseudo-prospective (historical, post-model-cutoff)"
PROSPECTIVE_MODE = "prospective (sealed before release)"
C1_MIN_EVENTS, C4_MIN_EVENTS = 30, 10
RESAMPLES, SEED, INTERVAL = 2000, 20261205, Decimal("0.80")
QCOLS = (("0.10", "q10"), ("0.25", "q25"), ("0.50", "q50"), ("0.75", "q75"), ("0.90", "q90"))
ET = ZoneInfo("America/New_York")
CRITERIA = ("C1", "C2", "C3", "C4")
C2_MISSING = "needs A4 variant forecasts on held-out execution rows"
C3_MISSING = "needs shadow selection accounts replayed with quotes"


# ---------------------------------------------------------------- helpers

def _s(v) -> str | None:
    return None if v is None else str(v)


def _crit(status: str, n: int, values: dict, reason: str) -> dict:
    return {"status": status, "n": n, "values": values, "reason": reason}


def _mean(xs: list[Decimal]) -> Decimal | None:
    return sum(xs, Decimal(0)) / len(xs) if xs else None


def _d(v) -> Decimal:
    return v if isinstance(v, Decimal) else Decimal(str(v))


def _parse_ts(v) -> datetime | None:
    if v in (None, ""):
        return None
    if isinstance(v, datetime):
        dt = v
    else:
        dt = datetime.fromisoformat(str(v).replace("Z", "+00:00"))
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def _parse_date(v) -> date:
    return v if isinstance(v, date) and not isinstance(v, datetime) else date.fromisoformat(str(v)[:10])


def release_instant(release_date, release_class: str | None) -> datetime:
    """Earliest instant the release can be public: AMC -> 16:00 ET on the release date; BMO or unknown ->
    00:00 ET on the release date (conservative: a same-day issuance is never treated as pre-release)."""
    d = _parse_date(release_date)
    t = time(16, 0) if str(release_class or "").upper() == "AMC" else time(0, 0)
    return datetime.combine(d, t, tzinfo=ET)


def _model_of(row: Mapping) -> str:
    return BASELINE if str(row.get("source", "")).upper() == BASELINE else str(row.get("model_id") or row["source"])


def _quantiles(row: Mapping) -> dict | None:
    if "quantiles" in row and row["quantiles"] is not None:
        return dict(row["quantiles"])
    try:
        return {k: row[c] for k, c in QCOLS if row.get(c) not in (None, "")} or None
    except KeyError:
        return None


def _answered(row: Mapping) -> bool:
    q = _quantiles(row)
    return str(row.get("status", "OK")).upper() == "OK" and q is not None and validate_quantiles(q)


def load_csv(path: str | Path) -> list[dict]:
    with open(path, newline="", encoding="utf-8") as f:
        return list(csv.DictReader(f))


# ---------------------------------------------------------------- paired WIS

def paired_rows(forecasts: Iterable[Mapping], realized: Mapping[str, Mapping], model: str) -> list[dict]:
    """One row per event where the agent and HIST_BASELINE both answered and the realized move exists."""
    by_event: dict[str, dict[str, Mapping]] = {}
    for r in forecasts:
        by_event.setdefault(str(r["event_id"]), {})[_model_of(r)] = r
    out = []
    for ev in sorted(by_event):
        rows = by_event[ev]
        a, b, y = rows.get(model), rows.get(BASELINE), realized.get(ev)
        if a is None or b is None or y is None or y.get("move_abs") in (None, ""):
            continue
        if str(y.get("status", "OK")).upper() != "OK" or not (_answered(a) and _answered(b)):
            continue
        m = _d(y["move_abs"])
        wa, wb = wis(_quantiles(a), m), wis(_quantiles(b), m)
        out.append({"event_id": ev, "release_date": str(a.get("release_date") or y.get("release_date"))[:10],
                    "wis_agent": wa, "wis_baseline": wb, "diff": wa - wb})
    return out


def _pending(forecasts: Iterable[Mapping], realized: Mapping[str, Mapping]) -> list[str]:
    """Forecast events without a realized move (e.g. sealed AVGO/COST): prospective, not yet scorable."""
    return sorted({str(r["event_id"]) for r in forecasts
                   if (realized.get(str(r["event_id"])) or {}).get("move_abs") in (None, "")})


# ---------------------------------------------------------------- criteria

def criterion_1(pairs: list[dict]) -> dict:
    n = len(pairs)
    if n == 0:
        return _crit(NOT_EVALUABLE, 0, {}, "no paired answered events")
    point, lo, hi = cluster_bootstrap_ci(pairs, "diff", "release_date", RESAMPLES, SEED, INTERVAL)
    values = {"mean_wis_diff": _s(point), "ci80_lo": _s(lo), "ci80_hi": _s(hi),
              "clusters": len({p["release_date"] for p in pairs}), "resamples": RESAMPLES, "seed": SEED}
    fails = []
    if n < C1_MIN_EVENTS:
        fails.append(f"n = {n} < {C1_MIN_EVENTS} answered events")
    if not point < 0:
        fails.append(f"mean paired WIS difference {point} is not below 0")
    if not hi < 0:
        fails.append(f"80% bootstrap upper bound {hi} is not below 0")
    if fails:
        return _crit(NOT_MET, n, values, "; ".join(fails))
    return _crit(MET, n, values, f"mean {point} < 0 and upper bound {hi} < 0 on {n} >= {C1_MIN_EVENTS} events")


def criterion_2(rows: list[Mapping] | None) -> dict:
    rows = list(rows or [])
    if not rows:
        return _crit(NOT_EVALUABLE, 0, {}, C2_MISSING)
    b = [_d(r["b_exit"]) for r in rows]
    mae_c = _mean([abs(_d(r["v_challenger"]) - x) for r, x in zip(rows, b)])
    mae_a = _mean([abs(_d(r["v_challenger_agent"]) - x) for r, x in zip(rows, b)])
    values = {"mae_challenger_usd": _s(mae_c), "mae_challenger_agent_usd": _s(mae_a),
              "mae_diff_usd": _s(mae_a - mae_c)}
    if mae_a < mae_c:
        return _crit(MET, len(rows), values, f"challenger + agent MAE {mae_a} < challenger MAE {mae_c}")
    return _crit(NOT_MET, len(rows), values, f"challenger + agent MAE {mae_a} is not below challenger MAE {mae_c}")


def criterion_3(shadow: Mapping | None) -> dict:
    """shadow: {"capital_usd", "rows": [{event_id, agent_gated_pnl_usd, hist_gated_pnl_usd, agent_cost_usd}]}
    or account ROIs {"agent_gated_roi", "hist_gated_roi", "agent_cost_usd", "capital_usd"} (ROI as fractions,
    agent_gated_roi before inference cost)."""
    if not shadow:
        return _crit(NOT_EVALUABLE, 0, {}, C3_MISSING)
    c0 = _d(shadow["capital_usd"])
    if shadow.get("rows"):
        rows = list(shadow["rows"])
        n = len(rows)
        cost = sum((_d(r.get("agent_cost_usd", 0)) for r in rows), Decimal(0))
        agent_roi = sum((_d(r["agent_gated_pnl_usd"]) for r in rows), Decimal(0)) / c0
        hist_roi = sum((_d(r["hist_gated_pnl_usd"]) for r in rows), Decimal(0)) / c0
    elif "agent_gated_roi" in shadow and "hist_gated_roi" in shadow:
        n = int(shadow.get("n", 0))
        cost = _d(shadow.get("agent_cost_usd", 0))
        agent_roi, hist_roi = _d(shadow["agent_gated_roi"]), _d(shadow["hist_gated_roi"])
    else:
        return _crit(NOT_EVALUABLE, 0, {}, C3_MISSING)
    agent_econ = agent_roi - cost / c0
    values = {"agent_gated_roi": _s(agent_roi), "agent_cost_usd": _s(cost),
              "agent_gated_economic_roi": _s(agent_econ), "hist_gated_economic_roi": _s(hist_roi),
              "capital_usd": _s(c0)}
    if agent_econ >= hist_roi:
        return _crit(MET, n, values, f"AGENT_GATED economic ROI {agent_econ} >= HIST_GATED {hist_roi}")
    return _crit(NOT_MET, n, values, f"AGENT_GATED economic ROI {agent_econ} < HIST_GATED {hist_roi}")


def criterion_4(forecasts: list[Mapping], realized: Mapping[str, Mapping], model: str, pairs: list[dict],
                pending: list[str], pseudo_from=None, segment_used_for_selection: bool = False) -> dict:
    if pseudo_from is None:
        return _crit(NOT_EVALUABLE, 0, {"mode": PROSPECTIVE_MODE, "pending_prospective": pending},
                     f"0 truly prospective events with realized moves (< {C4_MIN_EVENTS}); "
                     f"pending until realized: {', '.join(pending) or 'none supplied'}")
    cutoff = _parse_date(pseudo_from)
    values: dict = {"mode": PSEUDO_MODE, "cutoff": cutoff.isoformat(), "pending_prospective": pending,
                    "truly_prospective": False}
    if segment_used_for_selection:
        return _crit(NOT_EVALUABLE, 0, values, "segment rejected: it was used to choose something")
    seg_ids = {p["event_id"] for p in pairs if _parse_date(p["release_date"]) >= cutoff}
    late = []
    for r in forecasts:
        ev = str(r["event_id"])
        if ev not in seg_ids:
            continue
        y = realized.get(ev) or {}
        rel = release_instant(r.get("release_date") or y.get("release_date"),
                              y.get("release_class") or r.get("release_class"))
        iss = _parse_ts(r.get("issued_at"))
        if iss is None or not iss < rel:
            late.append(f"{ev}/{_model_of(r)} issued {r.get('issued_at')} not before release {rel.isoformat()}")
    if late:
        values["violations"] = late
        return _crit(NOT_EVALUABLE, len(seg_ids), values,
                     f"segment rejected: {len(late)} forecast row(s) issued at or after release")
    seg = [p for p in pairs if p["event_id"] in seg_ids]
    n = len(seg)
    mean = _mean([p["diff"] for p in seg])
    values.update({"events": sorted(seg_ids), "mean_wis_diff": _s(mean),
                   "mean_wis_agent": _s(_mean([p["wis_agent"] for p in seg])),
                   "mean_wis_baseline": _s(_mean([p["wis_baseline"] for p in seg])),
                   "selection_attestation": "caller-asserted: segment not used to choose anything"})
    fails = []
    if n < C4_MIN_EVENTS:
        fails.append(f"n = {n} < {C4_MIN_EVENTS} events")
    if mean is None or not mean < 0:
        fails.append(f"mean paired WIS difference {mean} is not below 0")
    if fails:
        return _crit(NOT_MET, n, values, f"[{PSEUDO_MODE}] " + "; ".join(fails))
    return _crit(MET, n, values, f"[{PSEUDO_MODE}] mean {mean} < 0 on {n} >= {C4_MIN_EVENTS} events "
                                 "(not truly prospective)")


# ---------------------------------------------------------------- top level

def overall(criteria: Mapping[str, dict]) -> dict:
    failing = [c for c in CRITERIA if criteria[c]["status"] == NOT_MET]
    missing = [c for c in CRITERIA if criteria[c]["status"] == NOT_EVALUABLE]
    if not failing and not missing:
        return {"verdict": PROMOTED, "failing": [], "missing": []}
    return {"verdict": NOT_PROMOTED, "failing": failing, "missing": missing}


def promotion_check(forecasts: Iterable[Mapping], realized: Iterable[Mapping] | Mapping[str, Mapping], *,
                    pseudo_prospective_from=None, exit_bid_rows: Mapping[str, list] | None = None,
                    shadow: Mapping[str, Mapping] | None = None,
                    segment_used_for_selection: bool = False) -> dict:
    """Per agent model: {"criteria": {C1..C4: {status, n, values, reason}}, "verdict", "failing", "missing"}.

    forecasts: rows with event_id, release_date, source, model_id, issued_at, status, q10..q90 (or quantiles).
    realized: rows (or {event_id: row}) with move_abs, release_class, status.
    exit_bid_rows / shadow: optional inputs for C2 / C3 keyed by agent model_id.
    """
    forecasts = list(forecasts)
    real = dict(realized) if isinstance(realized, Mapping) else {str(r["event_id"]): r for r in realized}
    pending = _pending(forecasts, real)
    models = sorted({_model_of(r) for r in forecasts} - {BASELINE})
    out: dict = {"baseline": BASELINE, "pseudo_prospective_from": _s(pseudo_prospective_from),
                 "c4_mode": PSEUDO_MODE if pseudo_prospective_from else PROSPECTIVE_MODE, "models": {}}
    for m in models:
        pairs = paired_rows(forecasts, real, m)
        crit = {"C1": criterion_1(pairs),
                "C2": criterion_2((exit_bid_rows or {}).get(m)),
                "C3": criterion_3((shadow or {}).get(m)),
                "C4": criterion_4(forecasts, real, m, pairs, pending, pseudo_prospective_from,
                                  segment_used_for_selection)}
        out["models"][m] = {"criteria": crit, **overall(crit)}
    return out


# ---------------------------------------------------------------- report + CLI

def _cell(c: dict) -> str:
    v = c["values"]
    extra = ""
    if "mean_wis_diff" in v and v["mean_wis_diff"] is not None:
        extra = f" mean={Decimal(v['mean_wis_diff']):.5f}"
        if v.get("ci80_hi") is not None:
            extra += f" hi={Decimal(v['ci80_hi']):.5f}"
    return f"{c['status']} (n={c['n']}{extra})"


def table(result: Mapping) -> str:
    lines = ["| Model | C1 paired WIS | C2 exit-bid MAE | C3 gated ROI | C4 prospective | H5 |",
             "| --- | --- | --- | --- | --- | --- |"]
    for m, r in result["models"].items():
        cs = r["criteria"]
        h5 = r["verdict"]
        if r["verdict"] != PROMOTED:
            h5 += f" (failing: {', '.join(r['failing']) or '-'}; missing: {', '.join(r['missing']) or '-'})"
        lines.append(f"| {m} | " + " | ".join(_cell(cs[c]) for c in CRITERIA) + f" | {h5} |")
    return "\n".join(lines)


def markdown(result: Mapping) -> str:
    out = ["# H5 promotion criteria (TDD 8.5)", "",
           f"Baseline: {result['baseline']}. C4 mode: **{result['c4_mode']}**"
           + (f", cutoff {result['pseudo_prospective_from']}" if result["pseudo_prospective_from"] else "")
           + ". Pseudo-prospective results are historical and are never truly prospective.", "",
           table(result), "", "## Reasons", ""]
    for m, r in result["models"].items():
        for c in CRITERIA:
            out.append(f"- {m} {c}: {r['criteria'][c]['status']} — {r['criteria'][c]['reason']}")
    return "\n".join(out) + "\n"


def _out_dir(args) -> Path:
    if getattr(args, "out", None):
        p = Path(args.out)
    else:
        root = Path(getattr(args, "runs_dir", None) or os.environ.get("DESK_RUNS_DIR") or "runs")
        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        p, i = root / f"promotion-{stamp}", 1
        while p.exists():
            p, i = root / f"promotion-{stamp}-{i}", i + 1
    p.mkdir(parents=True, exist_ok=True)
    return p


def cli(args, cfg) -> int:
    """`python -m desk promotion check --forecasts F --realized R [--pseudo-prospective-from D] [--out DIR]`."""
    try:
        fc, rz = load_csv(args.forecasts), load_csv(args.realized)
        pp = getattr(args, "pseudo_prospective_from", None)
        if pp:
            _parse_date(pp)
    except (OSError, ValueError, KeyError) as e:
        print(f"error: {e}", file=sys.stderr)
        return 2
    result = promotion_check(fc, rz, pseudo_prospective_from=pp or None)
    out = _out_dir(args)
    (out / "promotion.json").write_text(json.dumps(result, indent=2, sort_keys=True, default=str) + "\n",
                                        encoding="utf-8")
    (out / "promotion.md").write_text(markdown(result), encoding="utf-8")
    print(f"C4 mode: {result['c4_mode']}" + (f" (cutoff {pp})" if pp else ""))
    print(table(result))
    print(f"wrote {out / 'promotion.json'} and {out / 'promotion.md'}")
    return 0
