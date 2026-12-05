"""IM_f benchmark (section 8.1): package mid / spot mid of benchmark legs selected at t_f = 15:30 ET on S
from 15:30 spot, quotes and definitions only, by the rules of section 7.1. Selected independently of the
15:45 execution legs (Q29).

Provider order: ``desk.lake`` (A2) if it exposes ``chain_at``/``spot_at``/``package_quote``; otherwise a
minimal local reader of the pre-downloaded OPRA files (DATA.md). Local-reader rules:

* Only the cbbo-1m frame whose end (ts_recv) is exactly t_f is used; nothing later, and no carry-forward
  from earlier frames (the S window starts at 15:30, so there is nothing earlier anyway).
* Standard deliverable: OCC root equals the ticker (adjusted roots such as ``TXN1`` are excluded).
* Expiry: earliest expiration strictly after N and at most 21 calendar days after t_f.
* Spot mid: put-call parity on the expiry's strike with the smallest |C_mid - P_mid| at the t_f frame
  (spot = K + C_mid - P_mid). DATA.md documents this fallback because no stock quotes are in the lake.
  basis = PARITY_CBBO1M.
* Strike: min |K - spot|, ties to the lower strike; if quote checks fail, the next two nearest strikes.
* Quote checks: bid > 0, ask >= bid, sizes >= 1 on both legs.

Missing anything -> returns None with a reason; nothing is imputed. Raw licensed rows never leave this
module; only the derived benchmark numbers are persisted.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import pandas as pd

from .config import ForecastConfig


@dataclass(frozen=True)
class ImpliedMove:
    event_id: str
    t_f: datetime
    im_f: float | None
    reason: str
    spot_mid: float | None = None
    spot_basis: str | None = None
    strike: float | None = None
    expiration: str | None = None
    call_symbol: str | None = None
    put_symbol: str | None = None
    package_bid: float | None = None
    package_ask: float | None = None
    package_mid: float | None = None
    skipped: str = ""
    provider: str = "LOCAL_DBN"

    def to_dict(self) -> dict:
        d = asdict(self)
        d["t_f"] = self.t_f.astimezone(timezone.utc).isoformat()
        return d


def _lake_provider():
    try:
        import desk.lake as lake  # A2
    except Exception:  # noqa: BLE001
        return None
    if all(hasattr(lake, n) for n in ("chain_at", "spot_at", "package_quote")):
        return lake
    return None


def _file(cfg: ForecastConfig, ticker: str, schema: str, day: date, suffix: str) -> Path | None:
    """Exact file for (ticker, schema, session day); definition files start at local midnight (0400/0500 UTC)."""
    root = cfg.data_root / "databento" / "files"
    if suffix != "*":
        p = root / f"{ticker}_{schema}_{day.isoformat()}_{suffix}.dbn.zst"
        return p if p.exists() else None
    hits = sorted(root.glob(f"{ticker}_{schema}_{day.isoformat()}_*.dbn.zst"))
    return hits[0] if hits else None


def _read(path: Path) -> pd.DataFrame:
    import databento as db
    return db.DBNStore.from_file(str(path)).to_df()


def implied_move_at(cfg: ForecastConfig, event_id: str, ticker: str, s: date, n: date, t_f: datetime) -> ImpliedMove:
    lake = _lake_provider()
    if lake is not None:  # pragma: no cover - activated when A2 lands
        try:
            im = _via_lake(lake, event_id, ticker, n, t_f)
            if im.im_f is not None:
                return im
        except Exception:  # noqa: BLE001 - A2 API not usable here: fall back to the local DBN files below
            pass
    hhmm = t_f.astimezone(timezone.utc).strftime("%H%M")
    defs_p = _file(cfg, ticker, "definition", s, "*")
    q_p = _file(cfg, ticker, "cbbo-1m", s, hhmm)
    if defs_p is None or q_p is None:
        return ImpliedMove(event_id, t_f, None, "IM_F_MISSING:NO_OPRA_FILES")
    try:
        defs = _read(defs_p)
        quotes = _read(q_p)
    except Exception as exc:  # noqa: BLE001
        return ImpliedMove(event_id, t_f, None, f"IM_F_MISSING:READ_ERROR:{type(exc).__name__}")
    return select_benchmark(event_id, ticker, n, t_f, defs, quotes)


def select_benchmark(event_id: str, ticker: str, n: date, t_f: datetime, defs: pd.DataFrame,
                     quotes: pd.DataFrame) -> ImpliedMove:
    defs = defs.reset_index()
    # definitions published at or before t_f only
    if "ts_recv" in defs.columns:
        defs = defs[pd.to_datetime(defs["ts_recv"], utc=True) <= pd.Timestamp(t_f)]
    defs = defs[defs["instrument_class"].isin(["C", "P"])].copy()
    defs["root"] = defs["raw_symbol"].str[:6].str.strip()
    defs = defs[defs["root"] == ticker]
    defs["exp"] = pd.to_datetime(defs["expiration"], utc=True).dt.date
    defs = defs.drop_duplicates("instrument_id", keep="last")
    lim = (t_f + timedelta(days=21)).date()
    exps = sorted(e for e in defs["exp"].unique() if n < e <= lim)
    if not exps:
        return ImpliedMove(event_id, t_f, None, "IM_F_MISSING:NO_EXPIRY")
    exp = exps[0]
    q = quotes.reset_index()
    q = q[pd.to_datetime(q["ts_recv"], utc=True) == pd.Timestamp(t_f)]
    if q.empty:
        return ImpliedMove(event_id, t_f, None, "IM_F_MISSING:NO_FRAME_AT_T_F", expiration=exp.isoformat())
    q = q.drop_duplicates("instrument_id", keep="last").set_index("instrument_id")
    legs = defs[defs["exp"] == exp].set_index("instrument_id")
    legs = legs.join(q[["bid_px_00", "ask_px_00", "bid_sz_00", "ask_sz_00"]], how="left")
    legs["ok"] = ((legs["bid_px_00"] > 0) & (legs["ask_px_00"] >= legs["bid_px_00"])
                  & (legs["bid_sz_00"] >= 1) & (legs["ask_sz_00"] >= 1))
    legs["mid"] = (legs["bid_px_00"] + legs["ask_px_00"]) / 2
    calls = legs[legs["instrument_class"] == "C"].set_index("strike_price")
    puts = legs[legs["instrument_class"] == "P"].set_index("strike_price")
    calls = calls[~calls.index.duplicated()]
    puts = puts[~puts.index.duplicated()]
    strikes = sorted(set(calls.index) & set(puts.index))
    both_ok = [k for k in strikes if bool(calls.loc[k, "ok"]) and bool(puts.loc[k, "ok"])]
    if not both_ok:
        return ImpliedMove(event_id, t_f, None, "IM_F_MISSING:NO_QUOTED_PAIR", expiration=exp.isoformat())
    k_atm = min(both_ok, key=lambda k: (abs(calls.loc[k, "mid"] - puts.loc[k, "mid"]), k))
    spot = float(k_atm + calls.loc[k_atm, "mid"] - puts.loc[k_atm, "mid"])
    if not spot > 0:
        return ImpliedMove(event_id, t_f, None, "IM_F_MISSING:BAD_SPOT", expiration=exp.isoformat())
    order = sorted(strikes, key=lambda k: (abs(k - spot), k))[:3]
    skipped = []
    for k in order:
        c, p = calls.loc[k], puts.loc[k]
        if bool(c["ok"]) and bool(p["ok"]):
            bid = float(c["bid_px_00"] + p["bid_px_00"])
            ask = float(c["ask_px_00"] + p["ask_px_00"])
            mid = (bid + ask) / 2
            return ImpliedMove(event_id, t_f, mid / spot, "OK", spot_mid=spot, spot_basis="PARITY_CBBO1M",
                               strike=float(k), expiration=exp.isoformat(), call_symbol=str(c["raw_symbol"]),
                               put_symbol=str(p["raw_symbol"]), package_bid=bid, package_ask=ask,
                               package_mid=mid, skipped=";".join(skipped))
        skipped.append(f"{k}:QUOTE_CHECK")
    return ImpliedMove(event_id, t_f, None, "IM_F_MISSING:STRIKES_FAILED_QUOTE_CHECK", spot_mid=spot,
                       spot_basis="PARITY_CBBO1M", expiration=exp.isoformat(), skipped=";".join(skipped))


def _via_lake(lake, event_id, ticker, n, t_f):  # pragma: no cover - A2 interface, provisional
    spot = lake.spot_at(ticker, t_f)
    chain = lake.chain_at(ticker, t_f)
    defs = pd.DataFrame(chain)
    quotes = defs.rename(columns={"frame_end": "ts_recv", "bid": "bid_px_00", "ask": "ask_px_00",
                                  "bid_size": "bid_sz_00", "ask_size": "ask_sz_00"})
    im = select_benchmark(event_id, ticker, n, t_f, defs, quotes)
    return im if spot is None else im
