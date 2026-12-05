"""MoveForecast record (section 8.3), validation and canonical serialization.

The record follows section 8.3 field-for-field. Two provisional deviations, requested in
CONTRACT_REQUESTS.md: ``im_f`` may be None (benchmark unavailable, e.g. AVGO has no OPRA data in
the lake; never fabricated) and an additive ``flags`` tuple carries reason codes such as
BASELINE_SUBSTITUTED, NO_HISTORY_SUPPORT or IM_F_MISSING.
"""
from __future__ import annotations

import hashlib
import json
import math
from dataclasses import dataclass, field, replace
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from typing import Literal, Mapping

from .config import DECIMAL_PLACES, QUANTILE_LEVELS

Source = Literal["AGENT", "HIST_BASELINE"]
Status = Literal["OK", "ABSTAIN", "INVALID"]
Contamination = Literal["NONE", "POSSIBLE"]

_Q = Decimal(1).scaleb(-DECIMAL_PLACES)


def to_dec(x) -> Decimal:
    """Deterministic Decimal with DECIMAL_PLACES decimals (via repr of float, never binary noise)."""
    if isinstance(x, Decimal):
        d = x
    else:
        d = Decimal(repr(float(x))) if not isinstance(x, str) else Decimal(x)
    return d.quantize(_Q)


@dataclass(frozen=True)
class MoveForecast:
    forecast_id: str
    event_id: str
    source: Source
    issued_at: datetime                 # t_f, or issuance time for prospective events (UTC)
    quantiles: dict                     # {0.10, 0.25, 0.50, 0.75, 0.90} -> Decimal; empty if ABSTAIN
    p_exceed: Decimal | None            # P(m > im_f), optional
    im_f: Decimal | None                # benchmark at issuance; None = unavailable (flagged)
    evidence_ids: tuple[str, ...]
    model_id: str
    prompt_hash: str
    contamination: Contamination
    cost_usd: Decimal
    status: Status
    flags: tuple[str, ...] = field(default=())


def validate_quantiles(q: Mapping | None) -> tuple[bool, str]:
    """Five finite, non-negative, non-decreasing quantiles at the five levels (section 8.3)."""
    if not q:
        return False, "MISSING_QUANTILES"
    try:
        keys = sorted(float(k) for k in q.keys())
    except (TypeError, ValueError):
        return False, "BAD_QUANTILE_KEYS"
    if len(keys) != 5 or any(abs(a - b) > 1e-12 for a, b in zip(keys, QUANTILE_LEVELS)):
        return False, "BAD_QUANTILE_KEYS"
    vals = []
    for lvl in QUANTILE_LEVELS:
        v = next(val for k, val in q.items() if abs(float(k) - lvl) < 1e-12)
        try:
            f = float(v)
        except (TypeError, ValueError, InvalidOperation):
            return False, "NON_NUMERIC_QUANTILE"
        if not math.isfinite(f):
            return False, "NON_FINITE_QUANTILE"
        if f < 0:
            return False, "NEGATIVE_QUANTILE"
        vals.append(f)
    if any(b < a for a, b in zip(vals, vals[1:])):
        return False, "CROSSING_QUANTILES"
    return True, "OK"


def normalize_quantiles(q: Mapping) -> dict:
    out = {}
    for lvl in QUANTILE_LEVELS:
        v = next(val for k, val in q.items() if abs(float(k) - lvl) < 1e-12)
        out[lvl] = to_dec(v)
    return out


def _iso(dt: datetime) -> str:
    if dt.tzinfo is None:
        raise ValueError("issued_at must be timezone-aware")
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def canonical_dict(f: MoveForecast, include_id: bool = True) -> dict:
    d = {
        "event_id": f.event_id,
        "source": f.source,
        "issued_at": _iso(f.issued_at),
        "quantiles": {f"{k:.2f}": str(v) for k, v in sorted(f.quantiles.items())},
        "p_exceed": None if f.p_exceed is None else str(f.p_exceed),
        "im_f": None if f.im_f is None else str(f.im_f),
        "evidence_ids": list(f.evidence_ids),
        "model_id": f.model_id,
        "prompt_hash": f.prompt_hash,
        "contamination": f.contamination,
        "cost_usd": str(f.cost_usd),
        "status": f.status,
        "flags": list(f.flags),
    }
    if include_id:
        d = {"forecast_id": f.forecast_id, **d}
    return d


def canonical_json(f: MoveForecast) -> str:
    return json.dumps(canonical_dict(f), sort_keys=True, separators=(",", ":"), ensure_ascii=True)


def sha256_hex(s: str | bytes) -> str:
    return hashlib.sha256(s.encode() if isinstance(s, str) else s).hexdigest()


def with_id(f: MoveForecast) -> MoveForecast:
    """forecast_id = sha256 of the canonical body without the id (content-addressed)."""
    body = json.dumps(canonical_dict(f, include_id=False), sort_keys=True, separators=(",", ":"))
    return replace(f, forecast_id="mf-" + sha256_hex(body)[:24])


def make_forecast(*, event_id: str, source: Source, issued_at: datetime, quantiles: Mapping | None,
                  im_f, model_id: str, prompt_hash: str, contamination: Contamination,
                  cost_usd=0, status: Status = "OK", p_exceed=None,
                  evidence_ids: tuple[str, ...] = (), flags: tuple[str, ...] = ()) -> MoveForecast:
    """Build a validated record. Bad quantiles -> status INVALID with the reason in flags."""
    flags = tuple(flags)
    qd: dict = {}
    if status == "OK":
        ok, reason = validate_quantiles(quantiles)
        if ok:
            qd = normalize_quantiles(quantiles)
        else:
            status = "INVALID"
            flags = flags + (reason,)
    pe = None
    if p_exceed is not None:
        try:
            pf = float(p_exceed)
            if math.isfinite(pf) and 0.0 <= pf <= 1.0:
                pe = to_dec(pf)
            else:
                flags = flags + ("P_EXCEED_OUT_OF_RANGE",)
        except (TypeError, ValueError):
            flags = flags + ("P_EXCEED_OUT_OF_RANGE",)
    f = MoveForecast(
        forecast_id="", event_id=event_id, source=source, issued_at=issued_at, quantiles=qd,
        p_exceed=pe, im_f=None if im_f is None else to_dec(im_f), evidence_ids=tuple(evidence_ids),
        model_id=model_id, prompt_hash=prompt_hash, contamination=contamination,
        cost_usd=Decimal(str(cost_usd)).quantize(Decimal("0.000001")), status=status, flags=flags)
    return with_id(f)


def deployable(agent: MoveForecast | None, baseline: MoveForecast) -> tuple[MoveForecast, bool]:
    """Deployable score (section 8.3): the baseline stands in for ABSTAIN / INVALID / missing.

    Returns (forecast used, substituted?)."""
    if agent is not None and agent.status == "OK":
        return agent, False
    return baseline, True


def to_row(f: MoveForecast) -> dict:
    row = {
        "forecast_id": f.forecast_id, "event_id": f.event_id, "source": f.source,
        "issued_at": f.issued_at.astimezone(timezone.utc), "status": f.status,
        "im_f": None if f.im_f is None else float(f.im_f),
        "p_exceed": None if f.p_exceed is None else float(f.p_exceed),
        "evidence_ids": json.dumps(list(f.evidence_ids)), "model_id": f.model_id,
        "prompt_hash": f.prompt_hash, "contamination": f.contamination,
        "cost_usd": float(f.cost_usd), "flags": json.dumps(list(f.flags)),
        "canonical_json": canonical_json(f),
    }
    for lvl in QUANTILE_LEVELS:
        v = f.quantiles.get(lvl)
        row[f"q{int(round(lvl * 100)):02d}"] = None if v is None else float(v)
    return row
