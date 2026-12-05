"""Forecast scorecard (sections 8.3, 8.4, 18.7) on identical events per source (AGENT vs HIST_BASELINE).

Deployable: the baseline stands in for agent abstentions and invalid forecasts (flagged).
When-answered: only events where the agent issued a valid OK forecast.
Rows with contamination POSSIBLE are reported but excluded from the H4 comparison (4.4).
No accuracy is ever claimed from zero predictions (Q17).
"""
from __future__ import annotations

from collections.abc import Iterable
from decimal import Decimal
from statistics import median

from desk.contracts.enums import Contamination, ForecastSource, ForecastStatus
from desk.contracts.types import Label, MoveForecast, PlannedEvent
from desk.evaluation import wis as W
from desk.evaluation.bootstrap import cluster_bootstrap_ci
from desk.evaluation.verdict import forecast_verdict


def _mean(xs: list[Decimal]) -> Decimal | None:
    return sum(xs, Decimal(0)) / len(xs) if xs else None


def _median(xs: list[Decimal]) -> Decimal | None:
    return median(sorted(xs)) if xs else None


def _pick(forecasts: Iterable[MoveForecast]) -> dict[tuple[str, str], MoveForecast]:
    out: dict[tuple[str, str], MoveForecast] = {}
    for f in sorted(forecasts, key=lambda f: (f.event_id, str(f.source), f.issued_at, f.forecast_id)):
        out.setdefault((f.event_id, ForecastSource(f.source).value), f)
    return out


def usable(f: MoveForecast | None) -> bool:
    return f is not None and ForecastStatus(f.status) == ForecastStatus.OK and W.validate_quantiles(f.quantiles)


def _source_metrics(rows: list[dict], key: str) -> dict:
    scored = [r for r in rows if r.get(key) is not None]
    n = len(scored)
    if n == 0:
        return {"n": 0, "mean_wis": None, "median_abs_error_q50": None, "coverage_50": None, "coverage_80": None,
                "mean_width_50": None, "mean_width_80": None, "note": "no scored predictions: no accuracy claimed"}
    q = [r[key] for r in scored]
    m = [r["m"] for r in scored]
    return {
        "n": n,
        "mean_wis": _mean([W.wis(qq, mm) for qq, mm in zip(q, m)]),
        "median_abs_error_q50": _median([W.abs_error_median(qq, mm) for qq, mm in zip(q, m)]),
        "coverage_50": Decimal(sum(W.covered(qq, mm, 50) for qq, mm in zip(q, m))) / n,
        "coverage_80": Decimal(sum(W.covered(qq, mm, 80) for qq, mm in zip(q, m))) / n,
        "mean_width_50": _mean([W.width(qq, 50) for qq in q]),
        "mean_width_80": _mean([W.width(qq, 80) for qq in q]),
    }


def _paired(rows: list[dict], key: str, cfg) -> dict:
    prs = [{"d": W.wis(r[key], r["m"]) - W.wis(r["hist"], r["m"]), "c": r["cluster"]}
           for r in rows if r.get(key) is not None and r.get("hist") is not None]
    e = cfg.evaluation
    point, lo, hi = cluster_bootstrap_ci(prs, "d", "c", e.resamples, e.seed, e.interval)
    return {"n": len(prs), "mean_diff": point, "lo": lo, "hi": hi, "interval": e.interval,
            "clusters": len({p["c"] for p in prs}),
            "verdict": forecast_verdict(lo, hi).value if prs else "INCONCLUSIVE",
            "note": None if prs else "no paired events: no accuracy claimed"}


def forecast_scorecard(forecasts: Iterable[MoveForecast], labels: Iterable[Label], cfg, *,
                       events: Iterable[PlannedEvent] = ()) -> dict:
    fcs = list(forecasts)
    picked = _pick(fcs)
    moves: dict[str, Decimal] = {}
    for lab in labels:
        if lab.m is not None:
            moves.setdefault(lab.event_id, lab.m)
    rel = {e.event_id: e.release_date for e in events}
    counts = {}
    for src in ForecastSource:
        mine = [f for f in fcs if ForecastSource(f.source) == src]
        counts[src.value] = {
            "issued": len(mine),
            "ok": sum(1 for f in mine if usable(f)),
            "abstained": sum(1 for f in mine if ForecastStatus(f.status) == ForecastStatus.ABSTAIN),
            "invalid": sum(1 for f in mine if ForecastStatus(f.status) == ForecastStatus.INVALID
                           or (ForecastStatus(f.status) == ForecastStatus.OK and not W.validate_quantiles(f.quantiles))),
            "contamination_possible": sum(1 for f in mine
                                          if Contamination(f.contamination) == Contamination.POSSIBLE),
            "cost_usd": sum((f.cost_usd for f in mine), Decimal(0)),
        }
    rows: list[dict] = []
    excluded: list[dict] = []
    event_ids = sorted({eid for (eid, _src) in picked})
    for eid in event_ids:
        agent = picked.get((eid, ForecastSource.AGENT.value))
        hist = picked.get((eid, ForecastSource.HIST_BASELINE.value))
        if eid not in moves:
            excluded.append({"event_id": eid, "reason": "no realized move label"})
            continue
        if not usable(hist):
            excluded.append({"event_id": eid, "reason": "no valid HIST_BASELINE forecast"})
            continue
        if agent is not None and Contamination(agent.contamination) == Contamination.POSSIBLE:
            excluded.append({"event_id": eid, "reason": "agent contamination POSSIBLE (reported, not scored)"})
            continue
        answered = usable(agent)
        flags = []
        if agent is None:
            flags.append("AGENT_MISSING_BASELINE_SUBSTITUTED")
        elif not answered:
            st = ForecastStatus(agent.status)
            flags.append("AGENT_ABSTAIN_BASELINE_SUBSTITUTED" if st == ForecastStatus.ABSTAIN
                         else "AGENT_INVALID_BASELINE_SUBSTITUTED")
        im_f = (agent.im_f if agent is not None and agent.im_f is not None else hist.im_f)
        rows.append({
            "event_id": eid, "m": moves[eid], "cluster": str(rel.get(eid, eid)),
            "hist": dict(hist.quantiles),
            "agent_answered": dict(agent.quantiles) if answered else None,
            "agent_deployable": dict(agent.quantiles) if answered else dict(hist.quantiles),
            "im_f": im_f, "flags": flags,
            "p_exceed": agent.p_exceed if answered else None,
        })
    hist_m = _source_metrics(rows, "hist")
    agent_dep = _source_metrics(rows, "agent_deployable")
    agent_ans = _source_metrics(rows, "agent_answered")
    paired_dep = _paired(rows, "agent_deployable", cfg)
    paired_ans = _paired(rows, "agent_answered", cfg)
    im_err = [abs(r["im_f"] - r["m"]) for r in rows if r["im_f"] is not None]
    briers = [W.brier(r["p_exceed"], W.exceedance(r["m"], r["im_f"]))
              for r in rows if r["p_exceed"] is not None and r["im_f"] is not None]
    table = []
    for r in rows:
        ent = {"event_id": r["event_id"], "m": r["m"], "im_f": r["im_f"], "flags": r["flags"],
               "exceeds_im_f": W.exceedance(r["m"], r["im_f"]) if r["im_f"] is not None else None}
        for name, key in (("agent", "agent_answered"), ("hist", "hist")):
            q = r[key]
            if q is None:
                ent[name] = None
                continue
            ent[name] = {"q50": W.quantile(q, "0.50"), "i50": list(W.bounds(q, 50)), "i80": list(W.bounds(q, 80)),
                         "in50": W.covered(q, r["m"], 50), "in80": W.covered(q, r["m"], 80),
                         "wis": W.wis(q, r["m"])}
        table.append(ent)
    return {
        "counts": counts,
        "scored_events": len(rows),
        "excluded": excluded,
        "HIST_BASELINE": hist_m,
        "AGENT_deployable": agent_dep,
        "AGENT_when_answered": agent_ans,
        "paired_deployable": paired_dep,
        "paired_when_answered": paired_ans,
        "im_f_point_error_median": _median(im_err),
        "brier_p_exceed": {"n": len(briers), "mean": _mean(briers)},
        "h4_verdict": paired_dep["verdict"],
        "coverage_table": table,
    }
