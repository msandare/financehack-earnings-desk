"""Event-cluster bootstrap (sections 8.4, 18.8): clusters = release dates; deterministic for a seed.

numpy floats are used only inside the resampling loop; results are converted back to Decimal (10 dp).
The point estimate is computed exactly in Decimal.
"""
from __future__ import annotations

from collections.abc import Iterable, Mapping
from decimal import ROUND_HALF_EVEN, Decimal

import numpy as np

Q10 = Decimal("1E-10")


def _to_dec(x: float) -> Decimal:
    return Decimal(repr(float(x))).quantize(Q10, rounding=ROUND_HALF_EVEN)


def _get(row, key):
    return row[key] if isinstance(row, Mapping) else getattr(row, key)


def cluster_bootstrap_ci(rows: Iterable, value_key: str, cluster_key: str, resamples: int, seed: int,
                         interval: Decimal | float | str, *, statistic: str = "mean"
                         ) -> tuple[Decimal | None, Decimal | None, Decimal | None]:
    """(point, lo, hi) of `statistic` ("mean" or "sum") over rows, resampling whole clusters with replacement.

    Rows whose value is None are dropped. Empty input -> (None, None, None). Percentile interval with the
    central `interval` mass (0.80 -> 10th and 90th percentiles of the resampled statistic).
    """
    if statistic not in ("mean", "sum"):
        raise ValueError(statistic)
    vals: dict[str, list[Decimal]] = {}
    for r in rows:
        v = _get(r, value_key)
        if v is None:
            continue
        vals.setdefault(str(_get(r, cluster_key)), []).append(Decimal(str(v)))
    if not vals:
        return None, None, None
    keys = sorted(vals)
    allv = [v for k in keys for v in vals[k]]
    point = sum(allv, Decimal(0))
    if statistic == "mean":
        point = point / len(allv)
    point = point.quantize(Q10, rounding=ROUND_HALF_EVEN)
    sums = np.array([float(sum(vals[k], Decimal(0))) for k in keys])
    counts = np.array([len(vals[k]) for k in keys], dtype=float)
    n = len(keys)
    rng = np.random.default_rng(int(seed))
    idx = rng.integers(0, n, size=(int(resamples), n))
    s = sums[idx].sum(axis=1)
    stat = s / counts[idx].sum(axis=1) if statistic == "mean" else s
    a = (1.0 - float(Decimal(str(interval)))) / 2.0
    lo, hi = np.quantile(stat, [a, 1.0 - a])
    if n == 1:   # a single cluster has no resampling variation; keep exact values
        return point, point, point
    return point, _to_dec(lo), _to_dec(hi)
