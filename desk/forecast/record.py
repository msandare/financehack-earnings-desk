"""MoveForecast records (section 8.3): validation, canonical serialization, parquet rows.

The record IS ``desk.contracts.types.MoveForecast`` (A0). A6 needs one thing the v1 contract lacks: a
``flags`` tuple of reason codes (BASELINE_SUBSTITUTED, NO_HISTORY_SUPPORT, IM_F_MISSING, CROSSING_QUANTILES,
...). v1 contracts are additive-only and owned by B, so flags live in a side table: :class:`IssuedForecast`
pairs the contract record with its flags (attribute access is delegated to the record), the parquet output
carries a ``flags`` column next to the ``contract_json`` column, and sealed files add a top-level ``flags``
key that ``desk.contracts.codec.from_dict`` ignores. Requested as an additive field in CONTRACT_REQUESTS.md.

Quantile keys are the contract strings ``QUANTILE_KEYS`` ("0.10" ... "0.90"); values are Decimal.
"""
from __future__ import annotations

import json
import math
from dataclasses import dataclass, field, replace
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from typing import Any, Mapping

from desk.contracts.canonical import canonical_json as _canon_json
from desk.contracts.canonical import sha256_hex, to_jsonable
from desk.contracts.codec import from_dict
from desk.contracts.enums import Contamination, ForecastSource, ForecastStatus
from desk.contracts.types import QUANTILE_KEYS, MoveForecast

from .config import DECIMAL_PLACES, QUANTILE_LEVELS

__all__ = ["MoveForecast", "IssuedForecast", "QUANTILE_KEYS", "to_dec", "qkey", "validate_quantiles",
           "normalize_quantiles", "canonical_dict", "canonical_json", "sha256_hex", "with_id", "make_forecast",
           "deployable", "to_row", "from_canonical", "decode_record", "record_of", "flags_of"]

_Q = Decimal(1).scaleb(-DECIMAL_PLACES)


def to_dec(x) -> Decimal:
    """Deterministic Decimal with DECIMAL_PLACES decimals (via repr of float, never binary noise)."""
    if isinstance(x, Decimal):
        d = x
    else:
        d = Decimal(repr(float(x))) if not isinstance(x, str) else Decimal(x)
    return d.quantize(_Q)


def qkey(level) -> str:
    """Contract quantile key for a level given as float 0.1 / str "0.1" / str "0.10"."""
    return f"{float(level):.2f}"


@dataclass(frozen=True)
class IssuedForecast:
    """A contract MoveForecast plus A6's side-table flags. Attribute access falls through to the record."""
    record: MoveForecast
    flags: tuple[str, ...] = field(default=())

    def __getattr__(self, name: str) -> Any:
        if name in ("record", "flags") or name.startswith("__"):
            raise AttributeError(name)
        return getattr(self.record, name)


def record_of(f: IssuedForecast | MoveForecast) -> MoveForecast:
    return f.record if isinstance(f, IssuedForecast) else f


def flags_of(f: IssuedForecast | MoveForecast) -> tuple[str, ...]:
    return f.flags if isinstance(f, IssuedForecast) else ()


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
    """Contract form: {"0.10": Decimal, ...} with DECIMAL_PLACES decimals."""
    out = {}
    for lvl in QUANTILE_LEVELS:
        v = next(val for k, val in q.items() if abs(float(k) - lvl) < 1e-12)
        out[qkey(lvl)] = to_dec(v)
    return out


def canonical_dict(f: IssuedForecast | MoveForecast, include_id: bool = True) -> dict:
    """Canonical JSON body: the contract record (desk.contracts.canonical rules) + side-table ``flags``."""
    d = to_jsonable(record_of(f))
    d["flags"] = list(flags_of(f))
    if not include_id:
        d.pop("forecast_id", None)
    return d


def canonical_json(f: IssuedForecast | MoveForecast) -> str:
    return _canon_json(canonical_dict(f))


def decode_record(d: dict) -> MoveForecast:
    """Contract codec + Decimal quantile values (the v1 codec leaves untyped ``dict`` values as str)."""
    rec = from_dict(MoveForecast, d)
    return replace(rec, quantiles={qkey(k): Decimal(str(v)) for k, v in (rec.quantiles or {}).items()})


def from_canonical(body: str | dict) -> IssuedForecast:
    """Inverse of canonical_json (unknown keys are ignored by the contract codec)."""
    d = json.loads(body) if isinstance(body, str) else dict(body)
    return IssuedForecast(decode_record(d), tuple(d.get("flags") or ()))


def with_id(f: IssuedForecast) -> IssuedForecast:
    """forecast_id = sha256 of the canonical body without the id (content-addressed)."""
    body = _canon_json(canonical_dict(f, include_id=False))
    return replace(f, record=replace(f.record, forecast_id="mf-" + sha256_hex(body)[:24]))


def make_forecast(*, event_id: str, source, issued_at: datetime, quantiles: Mapping | None,
                  im_f, model_id: str, prompt_hash: str, contamination,
                  cost_usd=0, status="OK", p_exceed=None,
                  evidence_ids: tuple[str, ...] = (), flags: tuple[str, ...] = ()) -> IssuedForecast:
    """Build a validated record. Bad quantiles -> status INVALID with the reason in flags."""
    if issued_at.tzinfo is None:
        raise ValueError("issued_at must be timezone-aware")
    flags = tuple(flags)
    status = ForecastStatus(status)
    qd: dict = {}
    if status == ForecastStatus.OK:
        ok, reason = validate_quantiles(quantiles)
        if ok:
            qd = normalize_quantiles(quantiles)
        else:
            status = ForecastStatus.INVALID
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
    rec = MoveForecast(
        forecast_id="", event_id=event_id, source=ForecastSource(source),
        issued_at=issued_at.astimezone(timezone.utc), quantiles=qd, p_exceed=pe,
        im_f=None if im_f is None else to_dec(im_f), evidence_ids=tuple(evidence_ids), model_id=model_id,
        prompt_hash=prompt_hash, contamination=Contamination(contamination),
        cost_usd=Decimal(str(cost_usd)).quantize(Decimal("0.000001")), status=status)
    return with_id(IssuedForecast(rec, flags))


def deployable(agent, baseline):
    """Deployable score (section 8.3): the baseline stands in for ABSTAIN / INVALID / missing.

    Returns (forecast used, substituted?)."""
    if agent is not None and agent.status == ForecastStatus.OK:
        return agent, False
    return baseline, True


def to_row(f: IssuedForecast | MoveForecast) -> dict:
    """move_forecasts.parquet row: contract fields (+ float q10..q90 for analysis) + side-table flags."""
    r = record_of(f)
    row = {
        "forecast_id": r.forecast_id, "event_id": r.event_id, "source": str(r.source),
        "issued_at": r.issued_at.astimezone(timezone.utc), "status": str(r.status),
        "im_f": None if r.im_f is None else float(r.im_f),
        "p_exceed": None if r.p_exceed is None else float(r.p_exceed),
        "evidence_ids": json.dumps(list(r.evidence_ids)), "model_id": r.model_id,
        "prompt_hash": r.prompt_hash, "contamination": str(r.contamination),
        "cost_usd": float(r.cost_usd), "flags": json.dumps(list(flags_of(f))),
        "contract_json": _canon_json(r),          # exact contract record (desk.contracts.canonical)
        "canonical_json": canonical_json(f),      # contract record + flags (what sealing hashes)
    }
    for k in QUANTILE_KEYS:
        v = r.quantiles.get(k)
        row[f"q{int(round(float(k) * 100)):02d}"] = None if v is None else float(v)
    return row
