"""First data gate (plan 6.2, G2): end-to-end THROUGH join for NXPI 2025-10-27.

Trace: dated-notice proxy -> decision-time spot -> definitions -> 15:45 ATM straddle selected per 7.1 ->
later pre-release frame -> exit frame after 10:00 ET on N for the same contracts (raw_symbol persisted;
instrument_ids are re-mapped because OPRA ids are valid only inside their daily definition interval).
The selection code here is a gate-only re-statement of 7.1; A5 owns the production selector.
"""
from __future__ import annotations

from datetime import time, timedelta
from decimal import Decimal

import pandas as pd

from desk.providers.events.sessions import et_instant

from . import api
from .paths import calendar_dir

EVENT_ID = "NXPI-2025Q3"
MAX_DTE = 21
FALLBACKS = 2


def select_straddle(ticker: str, t0, N, spot_mid: Decimal):
    """7.1: expiry = earliest standard expiry > N and <= t0 + 21 calendar days; strike nearest spot (ties lower);
    quote checks at t0 (bid>0, ask>=bid, sizes>=1) with up to two fallback strikes. Returns (sel, skipped, reason)."""
    t0 = pd.Timestamp(t0)
    day = t0.tz_convert(api.ET_TZ).date()
    d = api.definitions(ticker, day, as_of_utc=t0)
    d = d[d["multiplier"] == 100]
    exps = sorted(e for e in d["expiration"].unique() if e > N and e <= day + timedelta(days=MAX_DTE))
    if not exps:
        return None, [], "NO_EXPIRY"
    exp = exps[0]
    e = d[d["expiration"] == exp]
    strikes = sorted(set(e[e["right"] == "C"]["strike"]) & set(e[e["right"] == "P"]["strike"]),
                     key=lambda k: (abs(k - spot_mid), k))
    skipped = []
    for kk in strikes[: 1 + FALLBACKS]:
        c = e[(e["strike"] == kk) & (e["right"] == "C")].iloc[0]
        p = e[(e["strike"] == kk) & (e["right"] == "P")].iloc[0]
        pq, why = api.package_quote_reason(ticker, c["instrument_id"], p["instrument_id"], t0)
        if pq is None:
            skipped.append((kk, why))
            continue
        return dict(expiration=exp, strike=kk, call=c, put=p, quote=pq), skipped, None
    return None, skipped, "NO_ADMISSIBLE_STRIKE"


def first_exit_frame(ticker, call_sym, put_sym, N, u, last_minutes=30, zero_bid_label=False):
    """First frame strictly after u where both legs (re-mapped by raw_symbol on N) are admissible.

    zero_bid_label=True: a ZERO_BID_LEG leg counts at bid 0 (label flag LABEL_ZERO_LEG appended to tried)."""
    cid = api.instrument_for_symbol(ticker, call_sym, N)
    pid = api.instrument_for_symbol(ticker, put_sym, N)
    if cid is None or pid is None:
        return None, cid, pid, ["NO_DEFINITION"]
    tried = []
    for m in range(1, last_minutes + 1):
        k = pd.Timestamp(u) + pd.Timedelta(minutes=m)
        if zero_bid_label:
            pq, why = api.package_quote_reason_exit(ticker, cid, pid, k)
            if pq is not None:
                return pq, cid, pid, tried + ([why] if why else [])
        else:
            pq, why = api.package_quote_reason(ticker, cid, pid, k)
            if pq is not None:
                return pq, cid, pid, tried
        tried.append(f"{k.tz_convert(api.ET_TZ):%H:%M} {why}")
    return None, cid, pid, tried


def _leg(row) -> "Leg":
    from desk.contracts.types import Leg

    return Leg(raw_symbol=row["raw_symbol"], instrument_id=int(row["instrument_id"]), right=row["right"],
               strike=Decimal(str(row["strike"])), expiration=row["expiration"], multiplier=int(row["multiplier"]))


def factory_trace(event_id: str, sel, t0, u) -> bool:
    """Re-run the join through the AGENTS.md factories (what `desk replay --mode historical` calls)."""
    from desk.contracts.clock import et
    from desk.contracts.config import load_config
    from desk.providers.events.calendar import load_calendar

    from .sources import open_bar_source, open_quote_source

    cfg = load_config()
    cal = load_calendar(cfg)
    evs = [e for e in cal.events(["train", "validation", "test", "shared", "prospective"]) if e.event_id == event_id]
    print(f"[F1] load_calendar(cfg).events(all): {event_id} found={len(evs) == 1}")
    if len(evs) != 1:
        return False
    pe = evs[0]
    print(f"     PlannedEvent fiscal_period={pe.fiscal_period!r} partition={pe.partition.value} class={pe.planned_class.value}"
          f" timing={pe.timing_class.value} S={pe.planned_s} N={pe.planned_n} S-3={pe.runup_s_minus_3} notice={pe.notice_id}")
    qs = open_quote_source(cfg)
    legs = (_leg(sel["call"]), _leg(sel["put"]))
    ok = True
    for hhmm in ("15:45", "15:46", "15:47"):
        k = et(pe.planned_s, hhmm)
        qq = [qs.leg_quote(leg, k) for leg in legs]
        txt = " | ".join("None" if q is None else f"{q.status.value} id={q.instrument_id} {q.bid}/{q.ask} "
                         f"sz={q.bid_size}/{q.ask_size} rec={_et(q.record_ts)}" for q in qq)
        print(f"[F2] leg_quote S {hhmm} ET: {txt}")
        ok &= hhmm != "15:45" or all(q is not None for q in qq)
    exit_ok = False
    for m in range(1, 31):
        k = pd.Timestamp(u).to_pydatetime() + timedelta(minutes=m)
        qq = [qs.leg_quote(leg, k) for leg in legs]
        if all(q is not None for q in qq):
            b = sum(q.bid for q in qq)
            print(f"[F3] exit frame {_et(k)}: " + " | ".join(
                f"{q.status.value} id={q.instrument_id} {q.bid}/{q.ask}" for q in qq) + f" package bid={b}")
            exit_ok = True
            break
    if not exit_ok:
        print("[F3] exit: no admissible frame in 30 minutes after u (MISSING_EXIT)")
    bars = open_bar_source(cfg)
    print(f"[F4] open_bar_source(cfg).close: S={bars.close(pe.issuer, pe.planned_s)} N={bars.close(pe.issuer, pe.planned_n)}")
    return ok and exit_ok


def _et(ts) -> str:
    return pd.Timestamp(ts).tz_convert(api.ET_TZ).strftime("%Y-%m-%d %H:%M:%S %Z")


def main(event_id: str = EVENT_ID) -> int:
    ok = True
    ev = pd.read_parquet(calendar_dir() / "events.parquet")
    row = ev[ev["event_id"] == event_id]
    if row.empty:
        print("GATE FAIL: event not in calendar", event_id)
        return 1
    r = row.iloc[0]
    tk, S, N = r["ticker"], r["S"], r["N"]
    print(f"== G2 first data gate: {event_id} THROUGH ==")
    print(f"[1] notice: NO dated advance notice scraped (deviation 3.4). Proxy: {r['timing_basis']}")
    print(f"    planned_class={r['planned_class']} timing_class={r['timing_class']} edgar_accession={r['edgar_accession']}"
          f" edgar_acceptance={_et(r['edgar_acceptance_utc'])} (upper bound on R; 8-K primary doc dated 2025-10-27)")
    print(f"    S={S} N={N} S-3={r['S_minus_3']} partition={r['partition']} flags={r['data_quality_flags'] or '-'}")
    t0 = pd.Timestamp(et_instant(S, time(15, 45)))
    u = pd.Timestamp(et_instant(N, time(10, 0)))
    sq, info = api.spot_at(tk, t0, with_info=True)
    if sq is None:
        print("[2] spot: NO_SPOT")
        return 1
    print(f"[2] spot at t0={_et(t0)}: mid={sq.mid} bid={sq.bid} ask={sq.ask} feed={sq.feed} "
          f"(ATM parity pair K={info['strike']} exp={info['expiration']})")
    print(f"    cross-check Yahoo close(S)={api.daily_close(tk, S)} (16:00, after t0; not a decision input)")
    d_all = api.definitions(tk, S)
    d_t0 = api.definitions(tk, S, as_of_utc=t0)
    print(f"[3] definitions on S: {len(d_all)} instruments, {len(d_t0)} received <= t0, "
          f"{int((d_t0['multiplier'] == 100).sum())} standard (multiplier_source={d_t0['multiplier_source'].unique().tolist()})")
    sel, skipped, why = select_straddle(tk, t0, N, sq.mid)
    if sel is None:
        print("[4] selection FAILED:", why, skipped)
        return 1
    q0 = sel["quote"]
    a0, b0 = q0.ask, q0.bid
    p0 = (a0 + b0) / 2
    s0 = (a0 - b0) / p0
    im0 = p0 / sq.mid
    print(f"[4] 7.1 selection at t0: expiry={sel['expiration']} strike={sel['strike']} skipped={skipped or 'none'}")
    print(f"    call {sel['call']['raw_symbol']!r} id={sel['call']['instrument_id']}  put {sel['put']['raw_symbol']!r} id={sel['put']['instrument_id']}")
    print(f"    t0 frame_end={_et(q0.frame_end)} A0={a0} B0={b0} P0={p0} s0={s0:.4f} sizes bid/ask={q0.bid_size}/{q0.ask_size} "
          f"tslr={q0.time_since_last_record_s}s IM0={im0:.4f} funded_spread_ok={s0 <= Decimal('0.08')}")
    for hhmm in ((15, 50), (15, 59)):
        k = pd.Timestamp(et_instant(S, time(*hhmm)))
        pq, why = api.package_quote_reason(tk, sel["call"]["instrument_id"], sel["put"]["instrument_id"], k)
        if pq is None:
            print(f"[5] pre-release frame {_et(k)}: NONE ({why})")
            ok = False
        else:
            print(f"[5] pre-release frame {_et(k)}: bid={pq.bid} ask={pq.ask} sizes={pq.bid_size}/{pq.ask_size} tslr={pq.time_since_last_record_s}s")
    ex, cid, pid, tried = first_exit_frame(tk, sel["call"]["raw_symbol"], sel["put"]["raw_symbol"], N, u)
    print(f"[6] exit on N: u={_et(u)}; same contracts re-mapped on {N}: call id={cid} put id={pid}")
    if ex is None:
        print("    MISSING_EXIT", tried[:5])
        ok = False
    else:
        y = ex.bid / p0
        print(f"    first admissible frame strictly after u: {_et(ex.frame_end)} B_exit={ex.bid} (ask {ex.ask}) "
              f"sizes={ex.bid_size}/{ex.ask_size} y=B_exit/P0={y:.4f} skipped_frames={tried or 'none'}")
        print(f"    label available_at={_et(ex.frame_end)} (evaluator side)")
    cs, cn = api.daily_close(tk, S), api.daily_close(tk, N)
    if cs and cn:
        print(f"[7] reaction move m=|close(N)/close(S)-1|={abs(cn / cs - 1):.4f} (close S {cs}, N {cn}); "
              f"available_at {_et(r['N_close_utc'])}")
    ok &= factory_trace(event_id, sel, t0, u)
    print("GATE", "PASS" if ok else "FAIL")
    return 0 if ok else 1
