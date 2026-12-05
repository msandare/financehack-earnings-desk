"""Forecast scoring (section 8.4): interval score, WIS with K = 2 intervals, validation and coverage.

All arithmetic is Decimal. Quantile dicts use the keys "0.10", "0.25", "0.50", "0.75", "0.90" (QUANTILE_KEYS);
Decimal-equal keys ("0.1") are accepted.
"""
from __future__ import annotations

from decimal import Decimal, InvalidOperation

from desk.contracts.types import QUANTILE_KEYS

ALPHAS = (Decimal("0.2"), Decimal("0.5"))
NORMALIZER = Decimal("2.5")          # K + 1/2 with K = 2
LEVEL_BOUNDS = {50: ("0.25", "0.75"), 80: ("0.10", "0.90")}


def _dec(v: object) -> Decimal:
    if isinstance(v, Decimal):
        return v
    if isinstance(v, bool):
        raise TypeError("bool")
    return Decimal(str(v))


def _norm(q: dict) -> dict[Decimal, Decimal]:
    return {_dec(k): _dec(v) for k, v in q.items()}


def quantile(q: dict, p: str) -> Decimal:
    return _norm(q)[Decimal(p)]


def interval_score(l: Decimal, u: Decimal, y: Decimal, alpha: Decimal) -> Decimal:
    """IS_alpha(l, u; y) = (u - l) + 2/alpha (l - y) 1[y < l] + 2/alpha (y - u) 1[y > u]."""
    l, u, y, alpha = _dec(l), _dec(u), _dec(y), _dec(alpha)
    s = u - l
    if y < l:
        s += 2 / alpha * (l - y)
    if y > u:
        s += 2 / alpha * (y - u)
    return s


def wis(quantiles: dict, y: Decimal) -> Decimal:
    """WIS = (1/2.5) (1/2 |y - Q0.5| + sum_{alpha in {0.2, 0.5}} alpha/2 IS_alpha)."""
    q = _norm(quantiles)
    y = _dec(y)
    total = abs(y - q[Decimal("0.50")]) / 2
    total += ALPHAS[0] / 2 * interval_score(q[Decimal("0.10")], q[Decimal("0.90")], y, ALPHAS[0])
    total += ALPHAS[1] / 2 * interval_score(q[Decimal("0.25")], q[Decimal("0.75")], y, ALPHAS[1])
    return total / NORMALIZER


def validate_quantiles(q: object) -> bool:
    """Five finite, non-negative, non-decreasing quantiles at exactly QUANTILE_KEYS (8.3); else INVALID."""
    if not isinstance(q, dict) or len(q) != len(QUANTILE_KEYS):
        return False
    try:
        nq = _norm(q)
    except (InvalidOperation, TypeError, ValueError):
        return False
    keys = [Decimal(k) for k in QUANTILE_KEYS]
    if set(nq) != set(keys):
        return False
    vals = [nq[k] for k in keys]
    if any(not v.is_finite() or v < 0 for v in vals):
        return False
    return all(a <= b for a, b in zip(vals, vals[1:]))


def bounds(q: dict, level: int) -> tuple[Decimal, Decimal]:
    lo, hi = LEVEL_BOUNDS[level]
    nq = _norm(q)
    return nq[Decimal(lo)], nq[Decimal(hi)]


def covered(q: dict, y: Decimal, level: int) -> bool:
    lo, hi = bounds(q, level)
    return lo <= _dec(y) <= hi


def width(q: dict, level: int) -> Decimal:
    lo, hi = bounds(q, level)
    return hi - lo


def abs_error_median(q: dict, y: Decimal) -> Decimal:
    return abs(_dec(y) - quantile(q, "0.50"))


def exceedance(m: Decimal, im_f: Decimal) -> bool:
    """Close-based exceedance m > IM_f (8.1, Q20): intraday peaks never enter m."""
    return _dec(m) > _dec(im_f)


def brier(p_exceed: Decimal, outcome: bool) -> Decimal:
    return (_dec(p_exceed) - (1 if outcome else 0)) ** 2
