"""!!! PROVISIONAL LABEL BUILDER: TO BE REPLACED BY A9 (Workstream B evaluator) !!!

The plan makes A9 the ONLY producer of outcome labels (14.4). This module exists solely to unblock A4 training
on Saturday before A9 publishes $LAKE_ROOT/labels/train_labels.parquet. It:
  * builds labels for the TRAIN partition only; it raises on any other partition (never validation/test);
  * follows 7.2: y = B_exit / P0, B_exit = package bid (sum of leg bids) at the first frame strictly after u
    on the SAME legs selected at t0, with an admissible quote for both legs (no imputation -> MISSING_EXIT);
  * stamps every row provenance = "PROVISIONAL_A4" and label_available_at = end of the exit frame;
  * records labels for s0 <= 0.25 (label_max_spread) so the 0.08 funded filter can be measured.
Decision-side code (desk/policy) must never import this module: it reads post-t0 quotes.
Opt-in only: `python -m desk.models train` reads A9's released labels (DESK_RELEASED_LABELS) and uses this
module's output only when DESK_ALLOW_PROVISIONAL_LABELS=1 is set and A9's file is absent (loud warning).
"""
from __future__ import annotations

import warnings
from datetime import timedelta
from decimal import Decimal

import pandas as pd

from desk.policy.canonical import sha256_hex
from desk.policy.config import DeskConfig, lake_root

PROVENANCE = "PROVISIONAL_A4"
MAX_EXIT_FRAMES = 30          # look at most 30 one-minute frames after u
ENTRY_FRAMES = 2              # (t0, t0 + 120 s]


def _utc(x):
    t = pd.Timestamp(x)
    return (t.tz_localize("UTC") if t.tzinfo is None else t.tz_convert("UTC")).to_pydatetime()


def _ids_on(lake, ticker: str, symbols: tuple[str, str], day) -> tuple[int, int] | None:
    """Provider instrument_ids are reassigned per session day: re-map the t0 legs by raw_symbol (padding kept)."""
    out = []
    for sym in symbols:
        if hasattr(lake, "instrument_for_symbol"):
            iid = lake.instrument_for_symbol(ticker, sym, day)
        else:
            d = lake.definitions(ticker, day)
            hit = d[d["raw_symbol"] == sym] if len(d) else d
            iid = int(hit["instrument_id"].iloc[-1]) if len(hit) else None
        if iid is None:
            return None
        out.append(int(iid))
    return out[0], out[1]


def build_train_labels(lake, opportunities: pd.DataFrame, partition: str = "train", cfg: DeskConfig = DeskConfig(),
                       write: bool = True) -> pd.DataFrame:
    if partition != "train":
        raise ValueError("PROVISIONAL labels are TRAIN only; validation/test labels come from A9 after sealing")
    warnings.warn("PROVISIONAL labels (A4 stand-in for A9) are being generated", stacklevel=2)
    opp = opportunities[opportunities["partition"].isin(("train", "dev")) & opportunities["call_id"].notna()]
    rows = []
    for o in opp.to_dict("records"):
        s0 = Decimal(str(o["s0"]))
        rec = {"event_id": o["event_id"], "policy": o["policy"], "p0": o["p0"], "s0": o["s0"],
               "provenance": PROVENANCE, "flags": ""}
        if s0 > cfg.label_max_spread:
            continue
        p0 = Decimal(str(o["p0"]))
        t0, u = _utc(o["t0"]), _utc(o["u"])
        cid, pid = int(o["call_id"]), int(o["put_id"])
        a_fill = None
        for k in range(1, ENTRY_FRAMES + 1):
            pq = lake.package_quote(o["ticker"], cid, pid, t0 + timedelta(minutes=k))
            if pq is not None and pq.ask is not None:
                a_fill = pq.ask
                break
        b_exit, exit_frame = None, None
        u_day = pd.Timestamp(u).tz_convert("America/New_York").date()
        t0_day = pd.Timestamp(t0).tz_convert("America/New_York").date()
        ids = (cid, pid) if u_day == t0_day else _ids_on(lake, o["ticker"], (o["call_symbol"], o["put_symbol"]), u_day)
        for k in range(1, MAX_EXIT_FRAMES + 1 if ids else 1):
            fe = u + timedelta(minutes=k)
            pq = lake.package_quote(o["ticker"], ids[0], ids[1], fe)
            if pq is not None and pq.bid is not None:
                b_exit, exit_frame = pq.bid, fe
                break
        if b_exit is None:
            rec.update(y=None, b_exit=None, a_fill=None if a_fill is None else str(a_fill),
                       label_available_at=None, flags="MISSING_EXIT")
        else:
            y = b_exit / p0
            rec.update(y=str(y), b_exit=str(b_exit), a_fill=None if a_fill is None else str(a_fill),
                       label_available_at=pd.Timestamp(exit_frame), exit_frame_end=pd.Timestamp(exit_frame),
                       flags="LABEL_SPREAD_ONLY" if s0 > cfg.funded_max_spread else "")
        rec["label_id"] = sha256_hex([PROVENANCE, rec["event_id"], rec["policy"], rec.get("b_exit"),
                                      str(rec.get("label_available_at"))])[:16]
        rows.append(rec)
    df = pd.DataFrame(rows)
    if len(df):
        df = df[df["y"].notna()].reset_index(drop=True)
        df["y"] = df["y"].astype(float)
        df["label_available_at"] = pd.to_datetime(df["label_available_at"], utc=True)
    if write:
        p = lake_root() / "labels" / "train_labels.parquet"
        p.parent.mkdir(parents=True, exist_ok=True)
        if p.exists():
            old = pd.read_parquet(p)
            if "provenance" not in old.columns or (old["provenance"] != PROVENANCE).any():
                raise RuntimeError(f"{p} exists and was not written by the provisional builder (A9 file?); refusing")
        df.to_parquet(p, index=False)
    return df
