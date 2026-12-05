"""`desk lake coverage`: parity spot at decision instants for every event with quotes, plus a THROUGH/RUNUP
join dry-run (7.1 gate-only selection at t0, exit frame) with reason codes. Writes
$LAKE_ROOT/spot/parity_spot.parquet (decision-side instants only: S-3 15:45, S 15:30, S 15:45, S 15:59).
"""
from __future__ import annotations

from datetime import time

import pandas as pd

from desk.providers.events.sessions import et_instant

from . import api
from .gate import first_exit_frame, select_straddle
from .paths import calendar_dir, spot_dir

INSTANTS = [("S_minus_3", time(15, 45), "runup_t0"), ("S", time(15, 30), "through_tf"),
            ("S", time(15, 45), "through_t0"), ("S", time(15, 59), "S_1559")]


def main() -> int:
    ev = pd.read_parquet(calendar_dir() / "events.parquet")
    ev = ev[ev["quotes_available"]]
    spots, joins = [], []
    for e in ev.itertuples(index=False):
        for col, t, label in INSTANTS:
            d = getattr(e, col)
            k = pd.Timestamp(et_instant(d, t))
            sq, info = api.spot_at(e.ticker, k, with_info=True)
            spots.append(dict(event_id=e.event_id, ticker=e.ticker, instant=label, ts=k,
                              bid=None if sq is None else sq.bid, ask=None if sq is None else sq.ask,
                              mid=None if sq is None else sq.mid, source="parity_cbbo1m",
                              reason=None if sq is not None else ("NO_QUOTE_WINDOW" if not api.partition_exists(e.ticker, d) else "NO_SPOT"),
                              atm_strike=None if info is None else info["strike"],
                              atm_expiration=None if info is None else info["expiration"]))
        for policy, entry_day, exit_day, exit_t in (("THROUGH", e.S, e.N, time(10, 0)), ("RUNUP", e.S_minus_3, e.S, time(15, 45))):
            if policy == "RUNUP" and e.universe == "cohort":
                continue
            t0 = pd.Timestamp(et_instant(entry_day, time(15, 45)))
            u = pd.Timestamp(et_instant(exit_day, exit_t))
            row = dict(event_id=e.event_id, policy=policy, t0=t0, reason=None)
            sq = api.spot_at(e.ticker, t0)
            if sq is None:
                row["reason"] = "NO_SPOT"
                joins.append(row)
                continue
            sel, skipped, why = select_straddle(e.ticker, t0, e.N, sq.mid)
            if sel is None:
                row["reason"] = why
                joins.append(row)
                continue
            q = sel["quote"]
            p0 = (q.ask + q.bid) / 2
            row.update(strike=sel["strike"], expiration=sel["expiration"], P0=p0, s0=(q.ask - q.bid) / p0,
                       n_skipped=len(skipped))
            if policy == "RUNUP" and exit_day == entry_day:
                pass
            if policy == "THROUGH":
                ex, _, _, _ = first_exit_frame(e.ticker, sel["call"]["raw_symbol"], sel["put"]["raw_symbol"], exit_day, u)
            else:
                ex, _, _, _ = first_exit_frame(e.ticker, sel["call"]["raw_symbol"], sel["put"]["raw_symbol"], exit_day, u, last_minutes=14)
            row["exit_ok"] = ex is not None
            if ex is None:
                zl, _, _, tr = first_exit_frame(e.ticker, sel["call"]["raw_symbol"], sel["put"]["raw_symbol"], exit_day, u,
                                                last_minutes=14 if policy == "RUNUP" else 30, zero_bid_label=True)
                row["reason"] = "LABEL_ZERO_LEG" if zl is not None else "MISSING_EXIT"
            joins.append(row)
    sp = pd.DataFrame(spots)
    spot_dir().mkdir(parents=True, exist_ok=True)
    sp.to_parquet(spot_dir() / "parity_spot.parquet", index=False)
    j = pd.DataFrame(joins)
    print(f"parity spot rows {len(sp)}; reasons {sp['reason'].value_counts().to_dict()} -> {spot_dir() / 'parity_spot.parquet'}")
    # sanity vs Yahoo close of S (15:59 parity vs 16:00 close)
    chk = sp[(sp["instant"] == "S_1559") & sp["mid"].notna()].merge(ev[["event_id", "ticker", "S"]], on=["event_id", "ticker"])
    dev = [abs(float(m) / float(api.daily_close(t, s, adjusted=False)) - 1)
           for m, t, s in zip(chk["mid"], chk["ticker"], chk["S"]) if api.daily_close(t, s)]
    if dev:
        s = pd.Series(dev)
        print(f"parity(15:59) vs Yahoo close(S): n={len(s)} median |dev|={s.median():.4%} max={s.max():.4%}")
    for pol, g in j.groupby("policy"):
        print(f"{pol}: events={len(g)} joined={int(g['reason'].isna().sum())} reasons={g['reason'].value_counts().to_dict()}")
    return 0
