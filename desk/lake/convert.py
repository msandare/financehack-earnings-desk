"""A2: convert Databento DBN files to Parquet partitions (local-first lake).

$LAKE_ROOT/quotes/definitions/ticker=X/day=YYYY-MM-DD/part.parquet
$LAKE_ROOT/quotes/cbbo1m/ticker=X/day=YYYY-MM-DD/part.parquet

Prices: provider int64 fixed-point (1 unit = 1e-9 USD) -> exact Decimal (decimal128(19,9)) by integer
scaling; INT64_MAX (undefined) -> null. The raw nanos are kept as nullable int64 `*_nanos` for fast math.
Timestamps: uint64 ns; UINT64_MAX -> null.
Multiplier: OPRA definitions carry contract_multiplier / unit_of_measure_qty as sentinels (verified on every
file). Plan 6.3 forbids inferring the multiplier from symbol text; with no provider value we record
multiplier=100 with multiplier_source='occ_standard_root' ONLY when the OCC root equals the underlying
(standard deliverable; adjusted series get numbered roots such as 'NXPI1'), else null -> NONSTANDARD_DELIVERABLE.
This deviation is listed in desk/lake/CONTRACT_REQUESTS.md.
Raw rows stay local (licensed); the lake lives outside the repository.
"""
from __future__ import annotations

import os
from concurrent.futures import ProcessPoolExecutor
from decimal import Decimal
from pathlib import Path

import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq

from .paths import DATA_ROOT, quotes_dir

INT64_MAX = 2**63 - 1
UINT64_MAX = 2**64 - 1
INT32_MAX = 2**31 - 1
PRICE_SCALE = 9
PRICE_TYPE = pa.decimal128(19, PRICE_SCALE)
MANIFESTS = [("MANIFEST_6issuers.csv", {("COST", "2024-06-06")}), ("MANIFEST_fix_cost.csv", set()),
             ("MANIFEST_cohort.csv", set())]


def nanos_to_decimal(v) -> Decimal | None:
    """Exact fixed-point conversion; sentinel or null -> None."""
    if v is None or pd.isna(v) or int(v) == INT64_MAX:
        return None
    return Decimal(int(v)).scaleb(-PRICE_SCALE)


def _price_cols(series: pd.Series) -> tuple[pa.Array, pa.Array]:
    vals = series.astype("int64").to_numpy()
    nanos = [None if int(v) == INT64_MAX else int(v) for v in vals]
    dec = [None if n is None else Decimal(n).scaleb(-PRICE_SCALE) for n in nanos]
    return pa.array(nanos, pa.int64()), pa.array(dec, PRICE_TYPE)


def _ts_col(series: pd.Series) -> tuple[pa.Array, pa.Array]:
    vals = series.astype("uint64").to_numpy()
    ns = [None if int(v) == UINT64_MAX else int(v) for v in vals]
    return pa.array(ns, pa.int64()), pa.array(ns, pa.timestamp("ns", tz="UTC"))


def file_list(root: Path = DATA_ROOT) -> pd.DataFrame:
    frames = []
    for name, drop in MANIFESTS:
        m = pd.read_csv(root / "databento" / name)
        m = m[~m.apply(lambda r: (r["ticker"], r["release"]) in drop, axis=1)]
        m["manifest"] = name
        frames.append(m)
    return pd.concat(frames, ignore_index=True)


def _read(path: Path) -> pd.DataFrame:
    import databento as db

    return db.DBNStore.from_file(path).to_df(price_type="fixed", pretty_ts=False, map_symbols=False).reset_index()


def convert_definitions(paths: list[Path], ticker: str, day: str) -> pa.Table:
    df = pd.concat([_read(p) for p in paths], ignore_index=True)
    df = df.sort_values(["ts_recv", "instrument_id"], kind="mergesort").drop_duplicates()
    ts_ns, ts = _ts_col(df["ts_recv"])
    strike_nanos, strike = _price_cols(df["strike_price"])
    exp = pd.to_datetime(df["expiration"].astype("int64"), unit="ns", utc=True).dt.date
    root = df["raw_symbol"].str[:6].str.strip()
    provider_mult = [None if int(v) in (INT32_MAX,) else int(v) for v in df["contract_multiplier"]]
    std_root = (root == df["underlying"]) & (df["underlying"] == ticker)
    mult, msrc = [], []
    for pm, std in zip(provider_mult, std_root):
        if pm is not None:
            mult.append(pm)
            msrc.append("provider")
        elif std:
            mult.append(100)
            msrc.append("occ_standard_root")
        else:
            mult.append(None)
            msrc.append("unknown")
    return pa.table({
        "ts_recv_ns": ts_ns, "ts_recv": ts,
        "instrument_id": pa.array(df["instrument_id"].astype("int64")),
        "raw_symbol": pa.array(df["raw_symbol"].astype(str)),
        "right": pa.array(df["instrument_class"].astype(str)),
        "strike": strike, "strike_nanos": strike_nanos,
        "expiration": pa.array(list(exp), pa.date32()),
        "multiplier": pa.array(mult, pa.int32()), "multiplier_source": pa.array(msrc),
        "underlying": pa.array(df["underlying"].astype(str)),
        "security_update_action": pa.array(df["security_update_action"].astype(str)),
        "def_day": pa.array([pd.Timestamp(day).date()] * len(df), pa.date32()),
    })


def convert_cbbo(paths: list[Path], ticker: str, day: str) -> pa.Table:
    df = pd.concat([_read(p) for p in paths], ignore_index=True)
    df = df.sort_values(["ts_recv", "instrument_id"], kind="mergesort").drop_duplicates()
    ts_ns, ts = _ts_col(df["ts_recv"])
    ev_ns, _ = _ts_col(df["ts_event"])
    bn, bd = _price_cols(df["bid_px_00"])
    an, ad = _price_cols(df["ask_px_00"])
    tn, td = _price_cols(df["price"])
    return pa.table({
        "ts_recv_ns": ts_ns, "ts_recv": ts, "ts_event_ns": ev_ns,
        "instrument_id": pa.array(df["instrument_id"].astype("int64")),
        "bid_px": bd, "ask_px": ad, "bid_px_nanos": bn, "ask_px_nanos": an,
        "bid_sz": pa.array(df["bid_sz_00"].astype("int64")), "ask_sz": pa.array(df["ask_sz_00"].astype("int64")),
        "trade_px": td, "trade_sz": pa.array(df["size"].astype("int64")),
        "side": pa.array(df["side"].astype(str)),
        "flags": pa.array(df["flags"].astype("int64")),
    })


def _job(args) -> str:
    schema, ticker, day, paths, out, force = args
    out = Path(out)
    if out.exists() and not force:
        return f"skip {out}"
    fn = convert_definitions if schema == "definition" else convert_cbbo
    tbl = fn([Path(p) for p in paths], ticker, day)
    out.parent.mkdir(parents=True, exist_ok=True)
    tmp = out.with_suffix(".tmp")
    pq.write_table(tbl, tmp)
    os.replace(tmp, out)
    return f"wrote {out} rows={tbl.num_rows}"


def partition_path(schema: str, ticker: str, day: str) -> Path:
    sub = "definitions" if schema == "definition" else "cbbo1m"
    return quotes_dir() / sub / f"ticker={ticker}" / f"day={day}" / "part.parquet"


def build_lake(tickers=None, force=False, workers: int = 8, root: Path = DATA_ROOT) -> int:
    fl = file_list(root)
    if tickers:
        fl = fl[fl["ticker"].isin(tickers)]
    jobs = []
    for (schema, tk, day), g in fl.groupby(["schema", "ticker", "day"]):
        paths = sorted({str(root / "databento" / "files" / f) for f in g["file"]})
        jobs.append((schema, tk, day, paths, str(partition_path(schema, tk, day)), force))
    n_ok = 0
    with ProcessPoolExecutor(workers) as ex:
        for msg in ex.map(_job, jobs):
            n_ok += 1
            if n_ok % 50 == 0 or n_ok == len(jobs):
                print(f"[{n_ok}/{len(jobs)}] {msg}", flush=True)
    # file index: which manifest rows fed which partition (for audit)
    fl.assign(partition=[str(partition_path(s, t, d)) for s, t, d in zip(fl["schema"], fl["ticker"], fl["day"])]) \
      .to_parquet(quotes_dir() / "file_index.parquet", index=False)
    print(f"lake build done: {len(jobs)} partitions from {len(fl)} files -> {quotes_dir()}")
    return 0
