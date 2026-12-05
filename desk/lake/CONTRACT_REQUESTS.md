# Contract requests and recorded deviations from Workstream A (A1/A2)

Requests to A0 (owner of `desk/contracts`). Nothing in `desk/contracts` was edited.

1. **Leg.instrument_id is per-day.** OPRA instrument_ids are reassigned every session (e.g. `NXPI  251031C00220000`
   is 989883697 on 2025-10-27 and 989877251 on 2025-10-28). "Leg IDs selected at t0 are used through exit"
   must mean *the same raw_symbol*, re-mapped with `desk.lake.instrument_for_symbol(ticker, raw_symbol, day)`.
   Request: document on `Leg` that `raw_symbol` is the persistent key and `instrument_id` is valid only on its
   definition day (already hinted by the comment).
2. **PackageQuote has no reason / flags field.** `package_quote` returns `None` when not admissible; the reason
   code is available from `desk.lake.package_quote_reason(...)` / `leg_quote(...).reason`
   (`NO_RECORD`, `NO_DEFINITION`, `INADMISSIBLE_RECORD`, `ZERO_BID_LEG`, `CF_CROSS_SESSION`, `CF_GAP`,
   `OUTSIDE_SESSION`, `NO_QUOTE_DATA`). Request: optional `reason: str | None` or a `QuoteUnavailable` type.
3. **ReleaseClass for planned events** only uses AMC/BMO here; OFF_SESSION/INTRADAY are produced by
   `classify_release` for instants.

## Recorded deviations

- **Timing evidence (plan 3.4).** No dated advance notices were scraped. `planned_class` is resolved from EDGAR
  8-K item 2.02 acceptance + Yahoo earnings date agreement (after-the-fact evidence). `timing_class` is
  `INFERRED` when the four most recent prior releases resolved to the same class (history half of the
  3.4 rule), else `UNCONFIRMED`; nothing is `CONFIRMED`. Every row's `notes` carries this deviation.
- **Multiplier (plan 6.3).** OPRA definitions carry `contract_multiplier` / `unit_of_measure_qty` as
  sentinels on every file. With no provider value, `multiplier=100` is recorded with
  `multiplier_source='occ_standard_root'` only when the OCC root equals the underlying (adjusted series get
  numbered roots); otherwise null (-> NONSTANDARD_DELIVERABLE). This is inference from symbol text, which 6.3
  forbids; flagged here for review.
- **Spot (plan 6.3).** No Alpaca SIP quotes. `spot_at` = put-call parity on the ATM pair (nearest expiry after
  the session day, strike minimising |C_mid - P_mid|): mid = K + C_mid - P_mid, bid = K + C_bid - P_ask,
  ask = K + C_ask - P_bid, `source='parity_cbbo1m'`. Ignores discounting/dividends/early exercise (about 0.1%
  at a one-week expiry). Spot is taken at the last minute boundary <= ts (age <= 60 s by construction).
- **Daily bars.** Yahoo split-adjusted `Close` (not Alpaca SIP). Moves with a split in (S, N] -> CORPORATE_ACTION.
- **cbbo-1s comparison (6.4) NOT RUN**: cbbo-1s not downloaded; `carryforward-check` runs internal-consistency
  checks only and reports ADAPTER STATUS: PROVISIONAL.
- **Degraded day 2025-10-22**: flagged in `events.data_quality_flags`; carry-forward allowed by default
  (`strict_degraded=True` treats the day as a gap) per DATA.md "flag as sensitivity, do not drop".
- **Quote windows**: only 15:30-16:00 ET (S-3, S) and 09:45-10:30 ET (N) were downloaded; a leg with no record
  inside the window before k is `NO_RECORD` (an older pre-window record is unknown, never assumed).
- **`.gitignore`**: `lake/` anchored to `/lake/` so the `desk/lake` package is tracked.
