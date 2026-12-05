"""A4 pricing models: PRICE_ONLY (7.3), PREMIUM_ONLY comparator and CHALLENGER (7.5), RESEARCH (7.6, 9.4).

Each `fit_*` takes TrainingRow objects for ONE policy and returns a plain-dict artifact (7.8). Each artifact's
`predict_*` returns PredictResult; `to_contract()` maps it to desk.contracts.Forecast / Unsupported.
Models never refit at predict time.
"""
from __future__ import annotations

import math
import subprocess
from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal
from functools import lru_cache
from pathlib import Path

from desk.contracts.types import Forecast, Unsupported
from desk.models.stats import median, shrink, shrink_residual, trimmed_mean
from desk.policy import reasons as R
from desk.policy.canonical import sha256_hex
from desk.policy.config import DeskConfig

V_QUANT = Decimal("0.000001")
MODEL_SCHEMA_VERSION = "a4-v1"


@dataclass(frozen=True)
class TrainingRow:
    event_id: str
    policy: str
    y: Decimal                      # B_exit / P0
    p0: Decimal
    im0: Decimal | None
    ratio: Decimal | None
    g1: Decimal | None
    label_id: str
    label_available_at: datetime


@dataclass(frozen=True)
class PredictResult:
    arm: str
    model_id: str
    value: Decimal | None           # V in USD/share, or None if unsupported
    reason: str | None = None       # INSUFFICIENT_SUPPORT etc. when value is None
    flags: tuple[str, ...] = ()     # NO_FEATURE_SUPPORT etc.
    detail: dict = field(default_factory=dict)

    def to_contract(self) -> Forecast | Unsupported:
        if self.value is None:
            return Unsupported(model_id=self.model_id, reason=R.to_primary(self.reason or R.INSUFFICIENT_SUPPORT))
        return Forecast(model_id=self.model_id, value=self.value)


@lru_cache(maxsize=1)
def code_version() -> str:
    try:
        here = Path(__file__).parent
        sha = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=here, stderr=subprocess.DEVNULL,
                                      text=True).strip()
        dirty = subprocess.check_output(["git", "status", "--porcelain", "--", "desk/models", "desk/policy"],
                                        cwd=here.parents[1], stderr=subprocess.DEVNULL, text=True).strip()
        return sha + ("-dirty" if dirty else "")
    except Exception:
        return "unknown"


def _s(x):
    return None if x is None else str(x)


def _D(x):
    return None if x is None else Decimal(x)


def _dedupe(rows: list[TrainingRow], policy: str) -> list[TrainingRow]:
    """One row per (event, policy); a duplicate event_id is an error, not silently averaged."""
    out, seen = [], set()
    for r in sorted(rows, key=lambda r: r.event_id):
        if r.policy != policy:
            continue
        if r.event_id in seen:
            raise ValueError(f"duplicate training row for {r.event_id}/{policy}")
        seen.add(r.event_id)
        out.append(r)
    return out


def training_row_hash(rows: list[TrainingRow], feature: str | None) -> str:
    payload = [[r.event_id, r.policy, _s(getattr(r, feature)) if feature else None, r.label_id]
               for r in sorted(rows, key=lambda r: r.event_id)]
    return sha256_hex(payload)


def _finish(art: dict) -> dict:
    body = {k: v for k, v in art.items() if k != "model_id"}
    art["model_id"] = f"{art['arm']}-{art['policy']}-{sha256_hex(body)[:16]}"
    return art


def _base_fields(arm, policy, rows, feature, cfg: DeskConfig, meta: dict | None = None) -> dict:
    cutoff = max((r.label_available_at for r in rows), default=None)
    return {**(meta or {}),
        "schema_version": MODEL_SCHEMA_VERSION,
        "arm": arm, "policy": policy,
        "training_row_hash": training_row_hash(rows, feature),
        "training_event_ids": [r.event_id for r in rows],
        "label_cutoff": cutoff.isoformat() if cutoff else None,
        "trim_fraction": str(cfg.trim_fraction), "k": cfg.shrink_k,
        "min_events": cfg.min_events, "min_per_bin": cfg.min_per_bin,
        "feature_schema": feature, "code_version": code_version(),
    }


def _stats(pairs, cfg) -> dict:
    pairs = list(pairs)
    t = trimmed_mean(pairs, cfg.trim_fraction)
    # stress (7.3): the same trimmed mean with the single largest winner removed (reported, never priced)
    drop = sorted(pairs, key=lambda p: (p[1], p[0]))[:-1] if pairs else []
    ts = trimmed_mean(drop, cfg.trim_fraction) if drop else None
    return {"n": t.n, "g": t.g, "retained": t.retained, "trimmed_mean": _s(t.trimmed_mean),
            "mean": _s(t.mean), "median": _s(t.median),
            "stress_trimmed_mean_without_largest_winner": _s(ts.trimmed_mean) if ts else None}


# ---------------------------------------------------------------- PRICE_ONLY (7.3)

def fit_price_only(rows: list[TrainingRow], policy: str, cfg: DeskConfig = DeskConfig(), meta: dict | None = None) -> dict:
    rows = _dedupe(rows, policy)
    art = _base_fields("PRICE_ONLY", policy, rows, None, cfg, meta)
    st = _stats([(r.event_id, r.y) for r in rows], cfg)
    art["stats"] = st
    art["supported"] = st["n"] >= cfg.min_events
    art["support_reason"] = None if art["supported"] else R.INSUFFICIENT_SUPPORT
    art["y_hat"] = st["trimmed_mean"] if art["supported"] else None
    return _finish(art)


def _valid_v(v: Decimal | None) -> bool:
    return v is not None and v.is_finite() and v >= 0


def predict_price_only(art: dict, p0: Decimal) -> PredictResult:
    if not art["supported"]:
        return PredictResult("PRICE_ONLY", art["model_id"], None, art["support_reason"] or R.INSUFFICIENT_SUPPORT)
    v = (p0 * Decimal(art["y_hat"])).quantize(V_QUANT)
    if not _valid_v(v):
        return PredictResult("PRICE_ONLY", art["model_id"], None, R.INVALID_FORECAST)
    return PredictResult("PRICE_ONLY", art["model_id"], v, detail={"y_hat": art["y_hat"]})


# ---------------------------------------------------------------- binned models (7.5)

def fit_binned(rows: list[TrainingRow], policy: str, feature: str, arm: str, cfg: DeskConfig = DeskConfig(),
               meta: dict | None = None) -> dict:
    """Median split on `feature` (ratio for CHALLENGER, im0 for PREMIUM_ONLY). tau uses features only."""
    rows = [r for r in _dedupe(rows, policy) if getattr(r, feature) is not None]
    art = _base_fields(arm, policy, rows, feature, cfg, meta)
    tau = median([getattr(r, feature) for r in rows])
    art["tau"] = _s(tau)
    pooled = _stats([(r.event_id, r.y) for r in rows], cfg)
    art["pooled"] = pooled
    bins = {"HIGH": [], "LOW": []}
    if tau is not None:
        for r in rows:
            bins["HIGH" if getattr(r, feature) >= tau else "LOW"].append(r)   # rho == tau -> HIGH
    art["bins"] = {}
    for b, rs in bins.items():
        st = _stats([(r.event_id, r.y) for r in rs], cfg)
        art["bins"][b] = st
    art["bin_counts"] = {b: art["bins"][b]["retained"] for b in bins}
    ok = pooled["n"] >= cfg.min_events and all(art["bins"][b]["retained"] >= cfg.min_per_bin for b in bins)
    art["supported"] = bool(ok)
    art["support_reason"] = None if ok else R.NO_FEATURE_SUPPORT
    art["y_hat"] = {}
    if ok:
        yall = Decimal(pooled["trimmed_mean"])
        for b in bins:
            st = art["bins"][b]
            art["y_hat"][b] = str(shrink(st["retained"], Decimal(st["trimmed_mean"]), yall, cfg.shrink_k))
    return _finish(art)


def fit_challenger(rows, policy, cfg: DeskConfig = DeskConfig(), meta: dict | None = None) -> dict:
    return fit_binned(rows, policy, "ratio", "CHALLENGER", cfg, meta)


def fit_premium_only(rows, policy, cfg: DeskConfig = DeskConfig(), meta: dict | None = None) -> dict:
    return fit_binned(rows, policy, "im0", "PREMIUM_ONLY", cfg, meta)


def bin_of(art: dict, x: Decimal) -> str:
    return "HIGH" if x >= Decimal(art["tau"]) else "LOW"


def binned_y_hat(art: dict, x: Decimal | None) -> tuple[Decimal | None, str | None]:
    if not art["supported"] or x is None:
        return None, None
    b = bin_of(art, x)
    return Decimal(art["y_hat"][b]), b


def predict_binned(art: dict, base_art: dict, p0: Decimal, x: Decimal | None) -> PredictResult:
    """Binned V; falls back to V_base with NO_FEATURE_SUPPORT when unsupported or the feature is missing."""
    yh, b = binned_y_hat(art, x)
    if yh is None:
        base = predict_price_only(base_art, p0)
        return PredictResult(art["arm"], art["model_id"], base.value, base.reason,
                             flags=(R.NO_FEATURE_SUPPORT,), detail={"fallback": base_art["model_id"]})
    v = (p0 * yh).quantize(V_QUANT)
    if not _valid_v(v):
        return PredictResult(art["arm"], art["model_id"], None, R.INVALID_FORECAST)
    return PredictResult(art["arm"], art["model_id"], v, detail={"bin": b, "y_hat": str(yh), "tau": art["tau"]})


# ---------------------------------------------------------------- RESEARCH (7.6, 9.4)

def fit_research(rows: list[TrainingRow], policy: str, chal_art: dict, cfg: DeskConfig = DeskConfig(),
                 meta: dict | None = None) -> dict:
    """G1 residual on top of the challenger. Residual e = y - y_hat_b(rho) on Train; G1 median split."""
    rows = [r for r in _dedupe(rows, policy) if r.g1 is not None and r.ratio is not None]
    art = _base_fields("RESEARCH", policy, rows, "g1", cfg, meta)
    art["challenger_model_id"] = chal_art["model_id"]
    art["bins"], art["bin_counts"], art["adjust"] = {}, {}, {}
    if not chal_art["supported"]:
        art.update(supported=False, support_reason=R.NO_FEATURE_SUPPORT, g1_median=None,
                   note="challenger unsupported; research prices with challenger fallback")
        return _finish(art)
    g_med = median([r.g1 for r in rows])
    art["g1_median"] = _s(g_med)
    bins = {"HIGH": [], "LOW": []}
    if g_med is not None:
        for r in rows:
            yh, _ = binned_y_hat(chal_art, r.ratio)
            bins["HIGH" if r.g1 >= g_med else "LOW"].append((r.event_id, r.y - yh))
    for b, pairs in bins.items():
        art["bins"][b] = _stats(pairs, cfg)
        art["bin_counts"][b] = art["bins"][b]["retained"]
    ok = len(rows) >= cfg.min_events and all(art["bin_counts"][b] >= cfg.min_per_bin for b in bins)
    art["supported"] = bool(ok)
    art["support_reason"] = None if ok else R.NO_FEATURE_SUPPORT
    if ok:
        for b in bins:
            st = art["bins"][b]
            art["adjust"][b] = str(shrink_residual(st["retained"], Decimal(st["trimmed_mean"]), cfg.shrink_k))
    return _finish(art)


def predict_research(art: dict, chal_art: dict, base_art: dict, p0: Decimal, ratio: Decimal | None,
                     g1: Decimal | None) -> PredictResult:
    chal = predict_binned(chal_art, base_art, p0, ratio)
    if not art["supported"] or g1 is None or R.NO_FEATURE_SUPPORT in chal.flags:
        return PredictResult("RESEARCH", art["model_id"], chal.value, chal.reason,
                             flags=tuple(sorted(set(chal.flags) | {R.NO_FEATURE_SUPPORT})),
                             detail={"challenger": chal.detail, "g1": _s(g1)})
    gb = "HIGH" if g1 >= Decimal(art["g1_median"]) else "LOW"
    yh = Decimal(chal.detail["y_hat"]) + Decimal(art["adjust"][gb])
    v = (p0 * yh).quantize(V_QUANT)
    if not _valid_v(v):
        return PredictResult("RESEARCH", art["model_id"], None, R.INVALID_FORECAST)
    return PredictResult("RESEARCH", art["model_id"], v,
                         detail={"g1_bin": gb, "y_hat": str(yh), "challenger": chal.detail})


# ---------------------------------------------------------------- bundle per policy

def fit_all(rows: list[TrainingRow], policy: str, cfg: DeskConfig = DeskConfig(), meta: dict | None = None) -> dict[str, dict]:
    base = fit_price_only(rows, policy, cfg, meta)
    chal = fit_challenger(rows, policy, cfg, meta)
    prem = fit_premium_only(rows, policy, cfg, meta)
    res = fit_research(rows, policy, chal, cfg, meta)
    return {"PRICE_ONLY": base, "CHALLENGER": chal, "PREMIUM_ONLY": prem, "RESEARCH": res}


def predict_all(bundle: dict[str, dict], p0: Decimal, im0: Decimal | None, ratio: Decimal | None,
                g1: Decimal | None, t0: datetime | None = None) -> dict[str, PredictResult]:
    """Forecasts for PRICE_ONLY, CHALLENGER, RESEARCH and the PREMIUM_ONLY comparator.

    If t0 is given, an artifact whose label_cutoff is not strictly before t0 is refused (LABEL_NOT_AVAILABLE).
    """
    if t0 is not None:
        for a in bundle.values():
            lc = a.get("label_cutoff")
            if lc and datetime.fromisoformat(lc) >= t0:
                return {k: PredictResult(k, a2["model_id"], None, R.LABEL_NOT_AVAILABLE)
                        for k, a2 in bundle.items()}
    base, chal, prem, res = (bundle[k] for k in ("PRICE_ONLY", "CHALLENGER", "PREMIUM_ONLY", "RESEARCH"))
    return {
        "PRICE_ONLY": predict_price_only(base, p0),
        "CHALLENGER": predict_binned(chal, base, p0, ratio),
        "PREMIUM_ONLY": predict_binned(prem, base, p0, im0),
        "RESEARCH": predict_research(res, chal, base, p0, ratio, g1),
    }


# ---------------------------------------------------------------- shared-denominator check (7.5, Q36)

def heldout_mae(bundle: dict[str, dict], rows: list[TrainingRow]) -> dict:
    """Mean absolute error of V - B_exit (USD/share) on held-out rows for PRICE_ONLY, PREMIUM_ONLY, CHALLENGER.

    B_exit = y * P0. Rows where an arm is unsupported are counted separately. For A9's model comparison; if
    PREMIUM_ONLY matches CHALLENGER the history signal is not credited.
    """
    out = {}
    for arm in ("PRICE_ONLY", "PREMIUM_ONLY", "CHALLENGER"):
        errs, unsupported = [], 0
        for r in rows:
            preds = predict_all(bundle, r.p0, r.im0, r.ratio, r.g1)
            v = preds[arm].value
            if v is None:
                unsupported += 1
                continue
            errs.append(abs(v - r.y * r.p0))
        out[arm] = {"n": len(errs), "unsupported": unsupported,
                    "mae": str(sum(errs, Decimal(0)) / len(errs)) if errs else None}
    return out
