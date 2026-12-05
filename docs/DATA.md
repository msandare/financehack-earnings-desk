# Pre-event data (Workstream A)

All data was downloaded before the event (Dec 4, 2026). **Data files are never committed** (see `.gitignore`); this repo
only holds `data/MANIFEST.sha256` (sha256 of every file, paths relative to `DATA_ROOT`).

`DATA_ROOT` = `/local/home/oliaalex/options_universe/data_raw` on the team dev desktop (set env `DESK_DATA_ROOT`).

| Path under DATA_ROOT | Content | Notes |
| --- | --- | --- |
| `databento/files/*.dbn.zst` | OPRA.PILLAR `definition` + `cbbo-1m`, parent symbology (`TICKER.OPT`) | **Licensed: never export raw rows.** Read with `databento.DBNStore.from_file(path).to_df()` |
| `databento/MANIFEST_6issuers.csv` | 426 files: 6 issuers × 71 releases (2024-01..2026-11), windows per plan §6.2: definition on S-3,S,N; cbbo-1m 15:30–16:00 ET on S-3 and S, 09:45–10:30 ET on N | Columns: file,ticker,release,schema,day,start,end,est_cost_usd,bytes,sha256. **Row for COST release 2024-06-06 is WRONG (Yahoo date error); use `MANIFEST_fix_cost.csv` (COST 2024-05-30) instead** |
| `databento/MANIFEST_fix_cost.csv` | 6 files, COST 2024-05-30 (correct Q3 FY24 release) | |
| `databento/MANIFEST_cohort.csv` | 140 files: 35 shared-cohort tickers × 1 release (THROUGH windows: definition S,N; cbbo-1m 15:30–16:00 S, 09:45–10:30 N) | |
| `edgar/edgar_8k_202_calendar_2022-01-01_2026-12-04.csv` | 8-K item 2.02 filings, six issuers, 120 rows | Cols: ticker,cik,company,form,filing_date,acceptance_et,accept_class,items,accession,primary_doc |
| `edgar/edgar_8k_202_calendar_2026-09-15_2026-12-04.csv` | Same for the 204-ticker EarningsWatcher universe | |
| `edgar/docs/<TICKER>/<filing_date>_<accession>/` | Every 8-K (all items): primary doc + exhibits (EX-99.1 press releases etc.) + `_meta.json` (acceptance_datetime, items, source_url) | Six issuers 2022-01..2026-12; cohort 2025-06..2026-12. Use `acceptance_datetime` as a conservative `available_at` |
| `cohort/cohort_events.csv` | 35 shared-cohort events: ticker,release,cls,windows | Selection log `cohort_selection_log.csv`; timing cross-check `cohort_timing_check.csv` |
| `yahoo/daily_prices.csv` | Daily OHLCV, unadjusted Close + Adj Close, 6 issuers + SPY, 2020-01-02..2026-12-04 | Long format: date,ticker,Open,High,Low,Close,Adj Close,Volume,Dividends,Stock Splits |
| `yahoo/yahoo_earnings_dates.csv` | Yahoo earnings timestamps 2014..2027 | **Times unreliable; one date wrong (COST 2024-06-06).** Use only with EDGAR agreement |
| `finnhub/news/<TICKER>_<release>.json` | Finnhub company news, [release−14d, release+1d], 61 events (Dec 2025..Nov 2026) | `datetime` = UNIX publish time. **Contains post-release articles: filter published < cutoff.** WMT 2025-11-20, ADI 2025-11-25 have 0 (outside free 1-year window) |
| `dolthub/chains/<TICKER>_<date>.csv` | DoltHub daily EOD chains (bid,ask,vol,greeks), ~4 expiries/day | Backup/cross-check only. 2024 Tue/Thu missing; see `dolthub/coverage_manifest.csv`. Never impute |
| `earningswatcher/repo/earnings_implied_moves.csv` | 3,393 reports 2021-03..2026-09, implied vs actual (commit 18f4a1b, CC BY 4.0) | `beat_implied` uses PEAK move; recompute from `close_move_pct` |

## Release-timing facts (verified against EDGAR acceptance + Yahoo)
- AMC issuers: COST, TXN, NXPI. BMO issuers: WMT, TGT, ADI. NXPI **files its 8-K the next morning (~06:00 ET)** after an after-close release, so EDGAR acceptance is only an upper bound on the release time (classify NXPI as AMC on the Yahoo/issuer date).
- 70 of 71 six-issuer releases agree between Yahoo dates and EDGAR; COST "2024-06-06" was wrong → 2024-05-30.
- TGT 2026-02-11 8-K item 2.02 is an off-cycle results filing (pre-announcement); research evidence only, not a trade event.
- Cohort classes come from EDGAR+Yahoo agreement, **not** from dated advance notices (deviation from plan §3.4 CONFIRMED; record it).

## Data-quality flags
- Databento marks **2025-10-22 degraded**: affects TXN 2025-10-21 THROUGH exit (N) and NXPI 2025-10-27 RUNUP entry (S-3). Our window looked complete (TXN exit 56,717 records / 1,289 instruments vs 56,804 / 1,285 on a normal day). Flag as sensitivity, do not drop.
- All 572 Databento files readable, none empty, 100% of quote instrument_ids present in same-day definitions.
- No Alpaca stock quotes yet (no key). Spot fallback: put-call parity on the ATM pair from cbbo-1m, or Yahoo daily close for daily moves.

## Keys (never commit; files are mode 600)
`~/.databento_key`, `~/.finnhub_key`. Load as env vars: `export DATABENTO_API_KEY=$(cat ~/.databento_key)`.
No further Databento downloads are needed; any new request must be cost-estimated first (`metadata.get_cost`, free).
