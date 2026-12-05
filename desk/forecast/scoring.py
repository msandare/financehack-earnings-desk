"""Forecast scoring (section 8.4): interval score, WIS (K=2, normalizer 1/(K+1/2)), coverage/width,
paired differences with an event-cluster bootstrap (clusters = release date).

Pure library: callers (the evaluator, A9) pass realized moves y explicitly. Nothing here opens the
outcome store.
"""
from __future__ import annotations

from decimal import Decimal
from typing import Mapping, Sequence

import numpy as np
import pandas as pd

ALPHAS = (0.2, 0.5)          # central 80% and 50% intervals
INTERVALS = {0.2: (0.10, 0.90), 0.5: (0.25, 0.75)}
QCOLS = {0.10: "q10", 0.25: "q25", 0.50: "q50", 0.75: "q75", 0.90: "q90"}


def interval_score(l: float, u: float, y: float, alpha: float) -> float:
    """IS_alpha(l,u;y) = (u-l) + 2/alpha (l-y) 1[y<l] + 2/alpha (y-u) 1[y>u]."""
    s = u - l
    if y < l:
        s += 2.0 / alpha * (l - y)
    if y > u:
        s += 2.0 / alpha * (y - u)
    return s


def wis(q: Mapping[float, float], y: float) -> float:
    """WIS = 1/(K+1/2) * ( 1/2 |y - Q0.5| + sum_{alpha in {0.2,0.5}} alpha/2 * IS_alpha ), K=2."""
    qf = {round(float(k), 2): float(v) for k, v in q.items()}
    total = 0.5 * abs(y - qf[0.50])
    for a in ALPHAS:
        lo, hi = INTERVALS[a]
        total += a / 2.0 * interval_score(qf[lo], qf[hi], y, a)
    return total / (len(ALPHAS) + 0.5)


def _q_from_row(r) -> dict:
    return {lvl: float(getattr(r, col)) for lvl, col in QCOLS.items()}


def per_event_scores(forecasts: pd.DataFrame, outcomes: pd.DataFrame) -> pd.DataFrame:
    """One row per (event, source) with WIS, abs error of Q0.5, coverage and width of 50/80 intervals.

    forecasts: move_forecasts.parquet rows (event_id, source, status, q10..q90, im_f, p_exceed).
    outcomes: event_id, move_abs (y), release_date. Only OK forecasts are scored here; see
    :func:`deployable_frame` for baseline substitution.
    """
    fc = forecasts.drop(columns=[c for c in ("move_abs", "release_date") if c in forecasts.columns])
    oc = outcomes[["event_id", "move_abs", "release_date"]].copy()
    oc["release_date"] = oc["release_date"].astype(str)
    df = fc.merge(oc, on="event_id", how="inner")
    df = df[df["status"] == "OK"].copy()
    rows = []
    for r in df.itertuples():
        q = _q_from_row(r)
        y = float(r.move_abs)
        rows.append({
            "event_id": r.event_id, "source": r.source, "release_date": r.release_date, "y": y,
            "wis": wis(q, y), "ae_median": abs(y - q[0.50]),
            "cover50": float(q[0.25] <= y <= q[0.75]), "cover80": float(q[0.10] <= y <= q[0.90]),
            "width50": q[0.75] - q[0.25], "width80": q[0.90] - q[0.10],
            "im_f_ae": abs(y - float(r.im_f)) if pd.notna(r.im_f) else np.nan,
            "brier": ((float(r.p_exceed) - float(y > float(r.im_f))) ** 2
                      if pd.notna(r.p_exceed) and pd.notna(r.im_f) else np.nan),
        })
    return pd.DataFrame(rows)


def deployable_frame(forecasts: pd.DataFrame, agent: str = "AGENT", baseline: str = "HIST_BASELINE") -> pd.DataFrame:
    """AGENT_DEPLOYABLE rows: agent where status OK, otherwise the baseline (flagged substituted)."""
    a = forecasts[forecasts["source"] == agent].set_index("event_id")
    b = forecasts[forecasts["source"] == baseline].set_index("event_id")
    out = []
    for eid, brow in b.iterrows():
        if eid in a.index and a.loc[eid, "status"] == "OK":
            r = a.loc[eid].copy()
            r["substituted"] = False
        else:
            r = brow.copy()
            r["substituted"] = True
        r["source"] = agent + "_DEPLOYABLE"
        r["event_id"] = eid
        out.append(r)
    return pd.DataFrame(out).reset_index(drop=True)


def summarize(scores: pd.DataFrame) -> pd.DataFrame:
    g = scores.groupby("source")
    return pd.DataFrame({
        "n": g.size(), "mean_wis": g["wis"].mean(), "median_ae_q50": g["ae_median"].median(),
        "mean_ae_q50": g["ae_median"].mean(), "median_im_f_ae": g["im_f_ae"].median(),
        "coverage50": g["cover50"].mean(), "coverage80": g["cover80"].mean(),
        "mean_width50": g["width50"].mean(), "mean_width80": g["width80"].mean(),
        "mean_im_f_ae": g["im_f_ae"].mean(), "n_brier": g["brier"].count(), "brier": g["brier"].mean(),
    }).reset_index()


def cluster_bootstrap_mean(values: Sequence[float], clusters: Sequence, resamples: int = 2000,
                           seed: int = 20261205, interval: float = 0.80) -> dict:
    """Mean of per-event values with a percentile interval from resampling whole clusters."""
    v = np.asarray(values, dtype=float)
    c = np.asarray([str(x) for x in clusters])
    if len(v) == 0:
        return {"n": 0, "n_clusters": 0, "mean": np.nan, "lo": np.nan, "hi": np.nan}
    keys = np.array(sorted(set(c)))
    sums = np.array([v[c == k].sum() for k in keys])
    cnts = np.array([(c == k).sum() for k in keys])
    rng = np.random.default_rng(seed)
    idx = rng.integers(0, len(keys), size=(resamples, len(keys)))
    boot = sums[idx].sum(axis=1) / cnts[idx].sum(axis=1)
    a = (1 - interval) / 2
    return {"n": int(len(v)), "n_clusters": int(len(keys)), "mean": float(v.mean()),
            "lo": float(np.quantile(boot, a)), "hi": float(np.quantile(boot, 1 - a)),
            "resamples": resamples, "seed": seed, "interval": interval}


def paired_difference(scores: pd.DataFrame, a: str = "AGENT", b: str = "HIST_BASELINE", metric: str = "wis",
                      **boot_kw) -> dict:
    """Mean of (a - b) per event on events scored for both, event-cluster bootstrap by release date."""
    pa = scores[scores["source"] == a].set_index("event_id")
    pb = scores[scores["source"] == b].set_index("event_id")
    common = sorted(set(pa.index) & set(pb.index))
    d = [float(pa.loc[e, metric]) - float(pb.loc[e, metric]) for e in common]
    cl = [pb.loc[e, "release_date"] for e in common]
    res = cluster_bootstrap_mean(d, cl, **boot_kw)
    res.update({"a": a, "b": b, "metric": metric, "denominator_a": int(len(pa)), "denominator_b": int(len(pb))})
    return res


def score_report(forecasts: pd.DataFrame, outcomes: pd.DataFrame, **boot_kw) -> dict:
    """Full section 8.4 report: when-answered and deployable summaries plus paired differences."""
    fc = forecasts.copy()
    parts = [fc]
    if (fc["source"] == "AGENT").any():
        parts.append(deployable_frame(fc))
    allf = pd.concat(parts, ignore_index=True)
    sc = per_event_scores(allf, outcomes)
    rep = {"summary": summarize(sc).to_dict(orient="records") if len(sc) else [],
           "status_counts": fc.groupby(["source", "status"]).size().rename("n").reset_index().to_dict(orient="records")}
    if (sc["source"] == "AGENT").any() if len(sc) else False:
        rep["paired_when_answered"] = paired_difference(sc, "AGENT", "HIST_BASELINE", **boot_kw)
        rep["paired_deployable"] = paired_difference(sc, "AGENT_DEPLOYABLE", "HIST_BASELINE", **boot_kw)
    return rep


# ------------------------------------------------------------------ exact (Decimal) scoring of contract records
_D_ALPHAS = (Decimal("0.2"), Decimal("0.5"))
_D_INTERVALS = {Decimal("0.2"): ("0.10", "0.90"), Decimal("0.5"): ("0.25", "0.75")}


def wis_exact(quantiles: Mapping, y) -> Decimal:
    """WIS in exact Decimal arithmetic on contract quantiles ({"0.10": Decimal, ...}); same formula as :func:`wis`.

    Used for reproducible hand-checkable values (WF-0 expected WIS)."""
    q = {f"{float(k):.2f}": Decimal(str(v)) for k, v in quantiles.items()}
    yd = Decimal(str(y))
    total = Decimal("0.5") * abs(yd - q["0.50"])
    for a in _D_ALPHAS:
        lo_k, hi_k = _D_INTERVALS[a]
        lo, hi = q[lo_k], q[hi_k]
        s = hi - lo
        if yd < lo:
            s += 2 / a * (lo - yd)
        if yd > hi:
            s += 2 / a * (yd - hi)
        total += a / 2 * s
    return (total / (len(_D_ALPHAS) + Decimal("0.5"))).normalize()


def wis_by_source(forecasts, moves: Mapping[str, Decimal]) -> dict:
    """Mean exact WIS per source over OK records with a realized move, plus the paired AGENT - HIST_BASELINE
    difference on events scored for both. ``forecasts``: iterable of contract MoveForecast (or IssuedForecast);
    ``moves``: event_id -> realized m (evaluator-side input; nothing here opens the outcome store)."""
    per: dict[str, dict[str, Decimal]] = {}
    for f in forecasts:
        if str(f.status) != "OK" or f.event_id not in moves:
            continue
        per.setdefault(str(f.source), {})[f.event_id] = wis_exact(f.quantiles, moves[f.event_id])
    out: dict = {src: (sum(v.values(), Decimal(0)) / len(v)).normalize() for src, v in per.items() if v}
    a, b = per.get("AGENT", {}), per.get("HIST_BASELINE", {})
    common = sorted(set(a) & set(b))
    if common:
        out["paired_diff"] = (sum((a[e] - b[e] for e in common), Decimal(0)) / len(common)).normalize()
    out["n"] = {src: len(v) for src, v in per.items()}
    return out


# ------------------------------------------------------------------ per-model comparison (two AGENT models + baseline)
def model_key_frame(forecasts: pd.DataFrame) -> pd.DataFrame:
    """Rows keyed by model: HIST_BASELINE for the baseline, model_id for AGENT rows (source stays AGENT)."""
    fc = forecasts.copy()
    fc["source"] = np.where(fc["source"] == "HIST_BASELINE", "HIST_BASELINE", fc["model_id"].astype(str))
    return fc


def model_comparison(forecasts: pd.DataFrame, outcomes: pd.DataFrame, baseline: str = "HIST_BASELINE",
                     **boot_kw) -> dict:
    """Per model: n, mean WIS, median |y - Q0.5|, coverage 50/80 (OK forecasts with an outcome); paired WIS
    differences (model - baseline on the model's events; every pair of AGENT models on their common events),
    event-cluster bootstrap by release date."""
    sc = per_event_scores(model_key_frame(forecasts), outcomes)
    if not len(sc):
        return {"summary": [], "paired": [], "n_scored_rows": 0}
    summ = summarize(sc)
    models = [m for m in summ["source"] if m != baseline]
    paired = [paired_difference(sc, m, baseline, **boot_kw) for m in models]
    for i, a in enumerate(models):
        for b in models[i + 1:]:
            paired.append(paired_difference(sc, a, b, **boot_kw))
    return {"summary": summ.to_dict(orient="records"), "paired": paired, "n_scored_rows": int(len(sc)),
            "per_event": sc.to_dict(orient="records")}


def comparison_markdown(rep: dict, title: str = "Move-forecast model comparison (shared manifest)") -> str:
    f = lambda x, d=4: "n/a" if x is None or (isinstance(x, float) and not np.isfinite(x)) else f"{x:.{d}f}"  # noqa: E731
    lines = [f"# {title}", "", "WIS = weighted interval score (K=2, 50/80% intervals + median); lower is better.", "",
             "| model | n | mean WIS | median AE(Q0.5) | coverage 50% | coverage 80% | Brier p_exceed (n) |",
             "|---|---|---|---|---|---|---|"]
    for s in rep["summary"]:
        lines.append(f"| {s['source']} | {s['n']} | {f(s['mean_wis'])} | {f(s['median_ae_q50'])} | "
                     f"{f(s['coverage50'], 2)} | {f(s['coverage80'], 2)} | {f(s.get('brier'), 3)} ({s.get('n_brier', 0)}) |")
    lines += ["", "Paired WIS differences (a - b, negative = a better), event-cluster bootstrap by release date:", "",
              "| a | b | n events | clusters | mean diff | 80% interval |", "|---|---|---|---|---|---|"]
    for p in rep["paired"]:
        lines.append(f"| {p['a']} | {p['b']} | {p['n']} | {p['n_clusters']} | {f(p['mean'], 5)} | "
                     f"[{f(p['lo'], 5)}, {f(p['hi'], 5)}] |")
    return "\n".join(lines) + "\n"
