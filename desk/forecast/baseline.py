"""HIST_BASELINE (section 8.3): issuer mean of prior moves x pooled normalized-move quantiles.

    Q_p = mbar_hist,i * Q_p({ m_e / mbar_hist,i(e) : e in pool })

* mbar_hist,i: mean of issuer i's most recent K <= 12 moves resolved at or before t_f (minimum 4).
* pool: every release e of any issuer resolved at or before t_f (label available_at <= t_f) whose own
  issuer had >= 4 strictly earlier releases; e is normalized by the mean of its issuer's K <= 12
  releases dated before e. Normalizers use only releases before e, so they are available at e's t_f.
* quantiles: numpy 'linear' (type 7). Deterministic: no randomness, inputs sorted.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

import numpy as np
import pandas as pd

from .config import HIST_K_MAX, HIST_K_MIN, QUANTILE_LEVELS, QUANTILE_METHOD
from .data import MoveStore
from .record import IssuedForecast, make_forecast, sha256_hex

BASELINE_MODEL_ID = "HIST_BASELINE-v1"
BASELINE_SPEC = (f"HIST_BASELINE v1: issuer mean K<={HIST_K_MAX} min {HIST_K_MIN}; pool normalized by "
                 f"prior-release issuer mean; numpy quantile method={QUANTILE_METHOD}; levels={QUANTILE_LEVELS}")
BASELINE_PROMPT_HASH = "sha256:" + sha256_hex(BASELINE_SPEC)
MIN_POOL = 20


@dataclass(frozen=True)
class BaselineInputs:
    hist_mean: float | None
    hist_median: float | None
    k_used: int
    prior_moves: tuple[tuple[str, float], ...]   # (release_date iso, move) most recent first
    pool_n: int
    pool_quantiles: tuple[float, ...] | None
    reason: str


def _with_normalizers(df: pd.DataFrame) -> pd.DataFrame:
    """Attach, per row, the issuer mean of its K<=12 strictly earlier releases (NaN if < 4)."""
    df = df.sort_values(["ticker", "release_date"]).copy()
    norm = np.full(len(df), np.nan)
    pos = 0
    for _, g in df.groupby("ticker", sort=True):
        mv = g["move_abs"].to_numpy(dtype=float)
        for j in range(len(mv)):
            prior = mv[max(0, j - HIST_K_MAX):j]
            if len(prior) >= HIST_K_MIN:
                norm[pos + j] = prior.mean()
        pos += len(g)
    df["prior_mean"] = norm
    df["norm_move"] = df["move_abs"] / df["prior_mean"]
    return df


class HistBaseline:
    def __init__(self, store: MoveStore):
        self.store = store
        self._norm = _with_normalizers(store.df)
        self._norm = self._norm[np.isfinite(self._norm["norm_move"]) & (self._norm["prior_mean"] > 0)]

    def inputs(self, ticker: str, t_f: datetime) -> BaselineInputs:
        prior = self.store.resolved_before(t_f, ticker).sort_values("release_date", ascending=False)
        prior = prior.head(HIST_K_MAX)
        pool = self._norm[self._norm["available_at"] <= pd.Timestamp(t_f)]
        pool_vals = np.sort(pool["norm_move"].to_numpy(dtype=float))
        pq = None
        if len(pool_vals) >= MIN_POOL:
            pq = tuple(float(x) for x in np.quantile(pool_vals, QUANTILE_LEVELS, method=QUANTILE_METHOD))
        k = len(prior)
        moves = tuple((r.release_date.isoformat(), float(r.move_abs)) for r in prior.itertuples())
        if k < HIST_K_MIN:
            return BaselineInputs(None, None, k, moves, len(pool_vals), pq, "NO_HISTORY_SUPPORT")
        mv = prior["move_abs"].to_numpy(dtype=float)
        reason = "OK" if pq is not None else "NO_POOL_SUPPORT"
        return BaselineInputs(float(mv.mean()), float(np.median(mv)), k, moves, len(pool_vals), pq, reason)

    def forecast(self, event_id: str, ticker: str, t_f: datetime, issued_at: datetime | None = None,
                 im_f=None, extra_flags: tuple[str, ...] = ()) -> tuple[IssuedForecast, BaselineInputs]:
        inp = self.inputs(ticker, t_f)
        flags = tuple(extra_flags) + (f"K={inp.k_used}", f"POOL_N={inp.pool_n}", f"MOVES_BASIS={self.store.basis}")
        if im_f is None:
            flags += ("IM_F_MISSING",)
        common = dict(event_id=event_id, source="HIST_BASELINE", issued_at=issued_at or t_f, im_f=im_f,
                      model_id=BASELINE_MODEL_ID, prompt_hash=BASELINE_PROMPT_HASH, contamination="NONE",
                      cost_usd=0)
        if inp.reason != "OK":
            return make_forecast(quantiles=None, status="ABSTAIN", flags=flags + (inp.reason,), **common), inp
        q = {lvl: inp.hist_mean * pq for lvl, pq in zip(QUANTILE_LEVELS, inp.pool_quantiles)}
        p_exceed = None
        if im_f is not None and float(im_f) > 0:
            # P(m > im_f) under the pooled shape scaled by the issuer mean (empirical, deterministic)
            pool = self._norm[self._norm["available_at"] <= pd.Timestamp(t_f)]["norm_move"].to_numpy(dtype=float)
            p_exceed = float((pool * inp.hist_mean > float(im_f)).mean())
        return make_forecast(quantiles=q, status="OK", p_exceed=p_exceed, flags=flags, **common), inp
