"""Shadow selection inputs (section 8.5), THROUGH policy, shared manifest.

    rho_med   = median of the issuer's prior moves (K <= 12, resolved before t_f) / IM_f
    rho_agent = agent Q0.50 / IM_f
    tau_med   = median of rho_med over the Train rows of the execution manifest (six issuers), computed
                from features only (IM_f at 15:30 on S and prior moves), never from labels.

Selection flags per event: ALWAYS_BUY_SHARED (every event with an IM_f benchmark), HIST_GATED
(rho_med >= tau_med), AGENT_GATED (rho_agent >= tau_med; abstained/invalid/missing agent rows are skipped,
Q25). Ties (rho = tau) select. The accounts themselves (sizing, fills, ROI) are run by the replay/execution
side; this module only publishes the selection inputs.
"""
from __future__ import annotations

import numpy as np
import pandas as pd


def tau_from_train(train_rows: pd.DataFrame) -> dict:
    r = train_rows["rho_med"].astype(float)
    r = r[np.isfinite(r)]
    return {"tau_med": float(np.median(r)) if len(r) else None, "n_train_rows": int(len(r)),
            "n_train_events": int(len(train_rows))}


def selection_inputs(manifest_rows: pd.DataFrame, tau: float | None) -> pd.DataFrame:
    """manifest_rows: event_id, im_f, hist_median, agent_q50, agent_status."""
    df = manifest_rows.copy()
    imf = df["im_f"].astype(float)
    df["rho_med"] = df["hist_median"].astype(float) / imf
    df["rho_agent"] = np.where(df["agent_status"] == "OK", df["agent_q50"].astype(float) / imf, np.nan)
    has_im = np.isfinite(imf) & (imf > 0)
    df["tau_med"] = tau
    df["select_always_buy_shared"] = has_im
    if tau is None:
        df["select_hist_gated"] = False
        df["select_agent_gated"] = False
        df["shadow_reason"] = "NO_TAU"
    else:
        df["select_hist_gated"] = has_im & np.isfinite(df["rho_med"]) & (df["rho_med"] >= tau)
        df["select_agent_gated"] = has_im & np.isfinite(df["rho_agent"]) & (df["rho_agent"] >= tau)
        df["shadow_reason"] = np.where(~has_im, "IM_F_MISSING",
                                       np.where(df["agent_status"] != "OK", "AGENT_NOT_OK", "OK"))
    return df


def selection_counts(df: pd.DataFrame) -> dict:
    return {"n_events": int(len(df)), "always_buy_shared": int(df["select_always_buy_shared"].sum()),
            "hist_gated": int(df["select_hist_gated"].sum()), "agent_gated": int(df["select_agent_gated"].sum()),
            "agent_skipped_not_ok": int((df["agent_status"] != "OK").sum())}
