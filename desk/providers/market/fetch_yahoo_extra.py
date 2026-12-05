"""One-off acquisition: Yahoo daily prices + earnings timestamps for the shared cohort and AVGO.

Writes DATA_ROOT/yahoo/daily_prices_extra.csv (same long format as daily_prices.csv) and
DATA_ROOT/yahoo/yahoo_earnings_dates_extra.csv. Free source (yfinance); no paid data.
Usage: python -I -m desk.providers.market.fetch_yahoo_extra
"""
import os
import sys
import time
from pathlib import Path

import pandas as pd

DATA_ROOT = Path(os.environ.get("DESK_DATA_ROOT", "/local/home/oliaalex/options_universe/data_raw"))


def main() -> None:
    import yfinance as yf  # data-acquisition only; not a CI dependency
    tickers = sorted(set(pd.read_csv(DATA_ROOT / "cohort/cohort_events.csv")["ticker"]) | {"AVGO"})
    if len(sys.argv) > 1:
        tickers = sys.argv[1:]
    px = yf.download(tickers, start="2020-01-01", end="2026-12-05", auto_adjust=False, actions=True,
                     group_by="ticker", progress=False, threads=True)
    long = px.stack(level=0, future_stack=True).rename_axis(["date", "ticker"]).reset_index()
    long = long.dropna(subset=["Close"])
    long.to_csv(DATA_ROOT / "yahoo/daily_prices_extra.csv", index=False)
    print("prices", long.shape, long["date"].min(), long["date"].max(), long["ticker"].nunique())
    rows = []
    for tk in tickers:
        try:
            ed = yf.Ticker(tk).get_earnings_dates(limit=40)
        except Exception as exc:  # noqa: BLE001
            print("earnings fail", tk, repr(exc))
            continue
        if ed is None:
            print("earnings none", tk)
            continue
        ed = ed.reset_index().rename(columns={"Earnings Date": "earnings_ts"})
        ed.insert(0, "ticker", tk)
        rows.append(ed)
        time.sleep(1)
    cal = pd.concat(rows, ignore_index=True)
    cal["earnings_ts"] = cal["earnings_ts"].astype(str)
    cal.to_csv(DATA_ROOT / "yahoo/yahoo_earnings_dates_extra.csv", index=False)
    print("earnings rows", len(cal), cal["ticker"].nunique())


if __name__ == "__main__":
    main()
