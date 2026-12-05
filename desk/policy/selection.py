"""Contract selection at t0 (section 7.1).

1. Expiry: earliest expiration with a standard 100-share deliverable, strictly after N's date and at most
   21 calendar days after t0 (ET date). None -> NO_EXPIRY.
2. Strike: minimize |K - spot_mid| at t0, ties to the lower strike; if it fails a quote check try the next two
   nearest strikes in order (same ordering), recording every skipped strike and reason.
3. Quote checks at the t0 frame, both legs: bid > 0, ask >= bid, displayed sizes >= 1. s0 = (A0 - B0) / P0.
4. Spread filter: funded requires s0 <= 0.08 (EXCESS_SPREAD otherwise); labels recorded for s0 <= 0.25.
Only data with timestamps <= t0 is read (chain_at/package_quote at frame_end = t0, spot_at at t0).
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from decimal import Decimal

import pandas as pd

from desk.contracts.types import Leg, SpotQuote
from desk.policy import reasons as R
from desk.policy.config import DeskConfig
from desk.policy.timing import ET


def D(x) -> Decimal | None:
    """Exact-ish Decimal from provider values (floats go through repr, which round-trips)."""
    if x is None:
        return None
    if isinstance(x, Decimal):
        return x
    if isinstance(x, float):
        if not math.isfinite(x):
            return None
        return Decimal(repr(float(x)))
    try:
        if pd.isna(x):
            return None
    except (TypeError, ValueError):
        pass
    return Decimal(str(x))


def _to_date(x) -> date:
    if isinstance(x, datetime):
        return x.date()
    if isinstance(x, date):
        return x
    return pd.Timestamp(x).date()


@dataclass(frozen=True)
class SkippedStrike:
    strike: Decimal
    reason: str
    detail: str = ""


@dataclass(frozen=True)
class Selection:
    reason: str | None                       # terminal eligibility reason, None if a package was selected
    t0: datetime
    spot: SpotQuote | None = None
    expiry: date | None = None
    legs: tuple[Leg, Leg] | None = None      # (call, put)
    a0: Decimal | None = None
    b0: Decimal | None = None
    p0: Decimal | None = None
    s0: Decimal | None = None
    funded_eligible: bool = False            # s0 <= 0.08
    label_eligible: bool = False             # s0 <= 0.25
    skipped: tuple[SkippedStrike, ...] = ()
    flags: tuple[str, ...] = ()


def check_spot(spot: SpotQuote | None, t0: datetime, cfg: DeskConfig) -> bool:
    if spot is None or spot.mid is None:
        return False
    if spot.ts > t0:                         # never a post-t0 price
        return False
    if (t0 - spot.ts).total_seconds() > cfg.spot_max_age_s:
        return False
    return spot.mid > 0


def _leg_check(row) -> str | None:
    bid, ask = D(row.get("bid")), D(row.get("ask"))
    if bid is None or ask is None:
        return R.SKIP_NO_QUOTE
    if not bid > 0:
        return R.SKIP_BID_NOT_POSITIVE
    if ask < bid:
        return R.SKIP_ASK_BELOW_BID
    bsz, asz = row.get("bid_sz"), row.get("ask_sz")
    try:
        if bsz is None or asz is None or pd.isna(bsz) or pd.isna(asz) or int(bsz) < 1 or int(asz) < 1:
            return R.SKIP_SIZE_ZERO
    except (TypeError, ValueError):
        return R.SKIP_SIZE_ZERO
    return None


def _make_leg(row) -> Leg:
    return Leg(raw_symbol=str(row["raw_symbol"]), instrument_id=int(row["instrument_id"]),
               right=str(row["right"]).upper()[0], strike=D(row["strike"]),
               expiration=_to_date(row["expiration"]), multiplier=int(row["multiplier"]))


def select_contracts(lake, ticker: str, t0: datetime, n_date: date, cfg: DeskConfig = DeskConfig(),
                     spot: SpotQuote | None = None) -> Selection:
    if spot is None:
        spot = lake.spot_at(ticker, t0)
    if not check_spot(spot, t0, cfg):
        return Selection(R.NO_SPOT, t0, spot=spot)
    spot_mid = spot.mid

    t0_date = t0.astimezone(ET).date()
    chain = lake.chain_at(ticker, t0)
    chain = pd.DataFrame(columns=["instrument_id"]) if chain is None else chain
    # Strike universe = listed definitions received <= t0 (the A2 chain only holds contracts with admissible
    # quotes, so a nearest strike with a bad quote would otherwise vanish instead of being recorded as skipped).
    try:
        defs = lake.definitions(ticker, t0_date)
    except Exception:
        defs = None
    if defs is not None and len(defs) and {"instrument_id", "strike", "right", "expiration", "multiplier"} <= set(defs.columns):
        if "ts_recv_ns" in defs.columns:
            defs = defs[defs["ts_recv_ns"] <= int(pd.Timestamp(t0).value)]
        if "security_update_action" in defs.columns:
            defs = defs[defs["security_update_action"] != "D"]
        keep = ["instrument_id", "raw_symbol", "right", "strike", "expiration", "multiplier"]
        q = chain[[c for c in ("instrument_id", "bid", "ask", "bid_sz", "ask_sz") if c in chain.columns]]
        chain = defs[keep].drop_duplicates("instrument_id", keep="last").merge(q, on="instrument_id", how="left")
    if len(chain) == 0:
        return Selection(R.NO_DEFINITION, t0, spot=spot)
    chain = chain.copy()
    chain["right"] = chain["right"].astype(str).str.upper().str[0]
    chain["_exp"] = chain["expiration"].map(_to_date)
    chain["_K"] = chain["strike"].map(D)
    std = chain[pd.to_numeric(chain["multiplier"], errors="coerce") == 100]
    if len(std) == 0:
        return Selection(R.NONSTANDARD_DELIVERABLE, t0, spot=spot)

    max_exp = t0_date + timedelta(days=cfg.max_days_to_expiry)
    exps = sorted({e for e in std["_exp"] if e > n_date and e <= max_exp})
    if not exps:
        return Selection(R.NO_EXPIRY, t0, spot=spot)
    expiry = exps[0]
    ex = std[std["_exp"] == expiry]

    strikes = sorted(set(ex["_K"]), key=lambda k: (abs(k - spot_mid), k))   # tie -> lower strike
    candidates = strikes[: 1 + cfg.strike_fallbacks]
    skipped: list[SkippedStrike] = []
    for K in candidates:
        at = ex[ex["_K"] == K]
        calls, puts = at[at["right"] == "C"], at[at["right"] == "P"]
        if len(calls) != 1 or len(puts) != 1:
            skipped.append(SkippedStrike(K, R.SKIP_MISSING_LEG, f"calls={len(calls)} puts={len(puts)}"))
            continue
        c, p = calls.iloc[0], puts.iloc[0]
        bad = _leg_check(c) or _leg_check(p)
        if bad:
            which = "C" if _leg_check(c) else "P"
            skipped.append(SkippedStrike(K, bad, which))
            continue
        call_leg, put_leg = _make_leg(c), _make_leg(p)
        pq = lake.package_quote(ticker, call_leg.instrument_id, put_leg.instrument_id, t0)
        if pq is None:
            skipped.append(SkippedStrike(K, R.SKIP_NO_QUOTE, "package_quote None"))
            continue
        a0, b0 = D(pq.ask), D(pq.bid)
        if a0 is None or b0 is None or not b0 > 0 or a0 < b0 or pq.bid_size < 1 or pq.ask_size < 1:
            skipped.append(SkippedStrike(K, R.SKIP_NO_QUOTE, "package quote failed checks"))
            continue
        p0 = (a0 + b0) / 2
        s0 = (a0 - b0) / p0
        funded = s0 <= cfg.funded_max_spread
        label_ok = s0 <= cfg.label_max_spread
        flags = () if funded else ((R.LABEL_SPREAD_ONLY,) if label_ok else ())
        return Selection(None if funded else R.EXCESS_SPREAD, t0, spot=spot, expiry=expiry,
                         legs=(call_leg, put_leg), a0=a0, b0=b0, p0=p0, s0=s0,
                         funded_eligible=funded, label_eligible=label_ok, skipped=tuple(skipped), flags=flags)
    return Selection(R.NO_MATCHED_FRAME, t0, spot=spot, expiry=expiry, skipped=tuple(skipped))
