"""Exact trimming, median and shrinkage arithmetic (sections 7.3, 7.5, 9.4). All Decimal."""
from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal, ROUND_FLOOR
from typing import Iterable, Sequence


@dataclass(frozen=True)
class TrimResult:
    n: int                 # distinct values supplied
    g: int                 # removed from EACH tail
    retained: int          # n - 2g (the count used by shrinkage)
    trimmed_mean: Decimal | None
    mean: Decimal | None
    median: Decimal | None
    retained_ids: tuple[str, ...]


def trim_count(n: int, trim_fraction: Decimal = Decimal("0.10")) -> int:
    """g = floor(0.10 * n); for n < 10 this is 0 (7.3)."""
    return int((Decimal(n) * trim_fraction).to_integral_value(rounding=ROUND_FLOOR))


def median(values: Sequence[Decimal]) -> Decimal | None:
    v = sorted(values)
    n = len(v)
    if n == 0:
        return None
    if n % 2 == 1:
        return v[n // 2]
    return (v[n // 2 - 1] + v[n // 2]) / 2


def trimmed_mean(pairs: Iterable[tuple[str, Decimal]], trim_fraction: Decimal = Decimal("0.10")) -> TrimResult:
    """Sort ascending by value, ties broken by event_id; drop g = floor(f*n) from each tail; mean the rest."""
    rows = sorted(((Decimal(v), str(eid)) for eid, v in pairs), key=lambda t: (t[0], t[1]))
    n = len(rows)
    if n == 0:
        return TrimResult(0, 0, 0, None, None, None, ())
    g = trim_count(n, trim_fraction)
    kept = rows[g: n - g]
    tm = sum((v for v, _ in kept), Decimal(0)) / len(kept)
    mean = sum((v for v, _ in rows), Decimal(0)) / n
    med = median([v for v, _ in rows])
    return TrimResult(n, g, len(kept), tm, mean, med, tuple(e for _, e in kept))


def shrink(n_b: int, ybar_b: Decimal, ybar_all: Decimal, k: int) -> Decimal:
    """y_hat_b = (n_b * ybar_b + k * ybar_all) / (n_b + k), n_b = retained count (7.5)."""
    return (Decimal(n_b) * ybar_b + Decimal(k) * ybar_all) / Decimal(n_b + k)


def shrink_residual(n_g: int, ebar_g: Decimal, k: int) -> Decimal:
    """n_g * ebar_g / (n_g + k) (9.4): residual shrunk toward zero."""
    return Decimal(n_g) * ebar_g / Decimal(n_g + k)
