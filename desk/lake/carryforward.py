"""`desk lake carryforward-check`: internal-consistency check of cbbo-1m carry-forward semantics (plan 6.4).

Plan 6.4 requires comparing carried-forward cbbo-1m values with cbbo-1s at the same boundaries on one
development symbol-day. cbbo-1s was NOT downloaded (no new purchases), so that comparison is NOT RUN and
the adapter status stays PROVISIONAL. What is checked instead, per case symbol-day:
  C1 raw DBN record order: ts_recv non-decreasing in file order
  C2 ts_recv are interval ends: every ts_recv on an exact minute boundary, inside the requested window
  C3 at most one record per (instrument_id, ts_recv)
  C4 ts_event <= ts_recv when defined (sentinel -> null)
  C5 every quoted instrument_id has a same-day definition
  C6 book sanity: counts of bid>ask (crossed), null prices (sentinel), zero sizes -> reported; crossed must be 0
     among records with both sides defined and positive size, else they are inadmissible by rule 3
  C7 carry-forward self-consistency: for every minute boundary in the window and 50 instruments chosen by a
     fixed seed, leg_quote() equals a brute-force "last record <= k" lookup, and no record is carried across
     the session open or a definition-day boundary
"""
from __future__ import annotations

import random

import numpy as np
import pandas as pd

from . import api
from .convert import _read, file_list
from .paths import DATA_ROOT

CASES = {"NXPI-2025Q3": ("NXPI", "2025-10-27"), "TXN-2025Q3": ("TXN", "2025-10-21"), "COST-FY2025Q4": ("COST", "2025-09-25")}


def check_case(ticker: str, release: str) -> int:
    fails = 0
    fl = file_list()
    fl = fl[(fl["ticker"] == ticker) & (fl["release"] == release) & (fl["schema"] == "cbbo-1m")]
    print(f"== {ticker} release {release}: {len(fl)} cbbo-1m files ==")
    for f in fl.itertuples(index=False):
        raw = _read(DATA_ROOT / "databento" / "files" / f.file)
        ts = raw["ts_recv"].astype("uint64").to_numpy().astype("int64")
        start, end = pd.Timestamp(f.start).value, pd.Timestamp(f.end).value
        c1 = bool((np.diff(ts) >= 0).all())
        c2 = bool((ts % 60_000_000_000 == 0).all() and (ts >= start).all() and (ts < end).all())
        c3 = not raw.duplicated(subset=["instrument_id", "ts_recv"]).any()
        ev = raw["ts_event"].astype("uint64")
        evd = ev[ev != 2**64 - 1].astype("int64").to_numpy()
        c4 = bool((evd <= ts[(ev != 2**64 - 1).to_numpy()]).all())
        defs = api.definitions(ticker, f.day)
        c5 = bool(set(raw["instrument_id"].astype("int64")) <= set(defs["instrument_id"]))
        bid, ask = raw["bid_px_00"].astype("int64"), raw["ask_px_00"].astype("int64")
        defined = (bid != 2**63 - 1) & (ask != 2**63 - 1)
        pos = (raw["bid_sz_00"] > 0) & (raw["ask_sz_00"] > 0) & (bid > 0)
        crossed = int((defined & pos & (bid > ask)).sum())
        c6 = crossed == 0
        stats = dict(records=len(raw), instruments=raw["instrument_id"].nunique(), null_bid_or_ask=int((~defined).sum()),
                     zero_bid=int((defined & (bid == 0)).sum()), zero_size=int(((raw["bid_sz_00"] == 0) | (raw["ask_sz_00"] == 0)).sum()),
                     crossed=crossed, trade_records=int((raw["side"] != "N").sum()))
        for name, ok in (("C1 order", c1), ("C2 minute interval ends in window", c2), ("C3 unique (id, ts_recv)", c3),
                         ("C4 ts_event<=ts_recv", c4), ("C5 ids defined same day", c5), ("C6 no crossed admissible", c6)):
            fails += not ok
            print(f"  [{'PASS' if ok else 'FAIL'}] {f.file} {name}")
        print(f"         stats {stats}")
        # C7 brute-force carry-forward comparison
        q = api._cbbo(ticker, f.day)
        rng = random.Random(20261205)
        ids = sorted(q["instrument_id"].unique())
        sample = rng.sample(ids, min(50, len(ids)))
        boundaries = pd.date_range(pd.Timestamp(start, tz="UTC"), pd.Timestamp(end, tz="UTC"), freq="1min", inclusive="left")
        mism = checked = 0
        open_ns = pd.Timestamp(api._session_bounds(pd.Timestamp(f.day).date())[0], tz="UTC").value
        for iid in sample:
            sub = q[q["instrument_id"] == iid]
            for k in boundaries:
                lq = api.leg_quote(ticker, int(iid), k)
                prior = sub[sub["ts_recv_ns"] <= k.value]
                checked += 1
                if k.value <= open_ns:
                    exp_ok = False
                elif prior.empty:
                    exp_ok = False
                else:
                    r = prior.iloc[-1]
                    exp_ok = (r["ts_recv_ns"] > open_ns and pd.notna(r["bid_px_nanos"]) and pd.notna(r["ask_px_nanos"])
                              and r["bid_px_nanos"] > 0 and r["ask_px_nanos"] >= r["bid_px_nanos"]
                              and r["bid_sz"] > 0 and r["ask_sz"] > 0)
                    if lq.ok and (lq.bid != r["bid_px"] or lq.ask != r["ask_px"]):
                        mism += 1
                if lq.ok != exp_ok:
                    mism += 1
        ok7 = mism == 0
        fails += not ok7
        print(f"  [{'PASS' if ok7 else 'FAIL'}] {f.file} C7 carry-forward self-consistency ({checked} leg-boundaries, {mism} mismatches)")
    return fails


def main(case: str = "NXPI-2025Q3") -> int:
    cases = CASES if case == "all" else {case: CASES[case]}
    fails = sum(check_case(*v) for v in cases.values())
    print("cbbo-1s comparison (plan 6.4): NOT RUN -- cbbo-1s not downloaded (pending data; no purchase made).")
    print("  The frame rule stays PROVISIONAL until a cbbo-1s symbol-day confirms carried-forward values.")
    print("CARRYFORWARD INTERNAL CHECK", "PASS" if fails == 0 else f"FAIL ({fails})", "| ADAPTER STATUS: PROVISIONAL (cbbo-1s pending)")
    return 0 if fails == 0 else 1
