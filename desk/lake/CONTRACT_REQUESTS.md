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

4. **Partition has no DEV / HISTORY / COHORT values.** `load_calendar(cfg).events(...)` maps events.parquet
   partitions: `train/validation/test/prospective` -> same-named `Partition`; `dev` (plan 3.5 development cases
   COST-2025Q4, TXN-2025Q3, NXPI-2025Q3, all inside the Train window) -> `Partition.TRAIN`; `cohort` (broader
   forecast cohort, 35 events) -> `Partition.SHARED`. `history` (pre-2024 feature history) and `post_window` rows
   are never returned. `events()` also accepts the strings "dev"/"cohort" as aliases. Request (optional):
   `Partition.DEV` if B wants to tell development cases apart; until then the parquet column `partition` keeps "dev".
5. **config/hack.yaml `calendar.development_cases`** lists `COST-FY2025Q4`; the A1 id is `COST-2025Q4`
   (format `{ISSUER}-{FY}Q{q}`, no "FY" prefix). Request: change the YAML entry (A0 owns config/).
6. **Event ids (A1 is the single source).** `event_id = f"{ISSUER}-{FY}Q{q}"`, `fiscal_period = f"Q{q} {FY}"`, FY as
   the issuer names it (rules in `desk/providers/events/event_ids.py`). Cohort issuers (fiscal calendar unknown):
   calendar quarter of (release_date - 25 days), flagged `FISCAL_PERIOD_APPROX` in events.parquet `fiscal_flags`
   and `notes` (a collision is bumped to the next quarter). The old date id is kept as `legacy_event_id`;
   `$LAKE_ROOT/calendar/event_id_map.parquet` (legacy_event_id, event_id, ticker, release_date, fiscal_period,
   fiscal_period_approx) maps every OK release + prospective target. events.parquet and resolved_moves.parquet
   were rebuilt with the new ids (old files backed up in `$LAKE_ROOT/calendar/_legacy_ids_backup/`). Lake outputs
   owned by other tickets (forecast/, labels/, policy/) still carry legacy ids until their owners rebuild.
7. **PlannedEvent notice fields are None.** No dated advance notice exists in our data; the EDGAR 8-K item 2.02
   accession/acceptance is the release itself (accepted after R), so it is not used as `notice_id` /
   `notice_available_at` (it stays in events.parquet `edgar_accession` / `edgar_acceptance_utc`). `timing_class` is
   INFERRED (4 prior releases resolved in the same class) or UNCONFIRMED; all six-issuer Train/Validation/Test/dev
   events are INFERRED. Consumers that require a notice for eligibility should key on `timing_class` instead.
8. **LegQuote.instrument_id from `open_quote_source`** is the id valid on `frame_end`'s session day, resolved from
   `Leg.raw_symbol`; it differs from `Leg.instrument_id` on any later day (e.g. the exit session). Engines should
   match quotes to legs by the Leg they asked about, not by `instrument_id`. Inadmissible books return `None`
   (status `INADMISSIBLE` is never emitted). Spot from the lake is `SpotQuote(feed="parity_cbbo1m")`.
9. **Env names.** `desk.contracts.env.DESK_LAKE_DIR` defaults to `./data/lake`; A2 reads `DESK_LAKE_DIR`, then
   `DESK_LAKE_ROOT`, then `LAKE_ROOT`, default `/local/home/oliaalex/desk_lake`. Raw data: `DESK_DATA_ROOT`, then
   `DATA_ROOT`. Request: add `DESK_DATA_ROOT` to env.py. Tests needing either root skip when absent.
10. **AsOfView (A2)**: `desk.lake.sources.open_asof_view(cfg, cutoff)`. `spot()` returns None (not raise) when no
    parity spot exists; `chain()` returns dicts (Decimal prices, UTC datetimes); `documents()` is empty (research
    documents live in the A3 store); `resolved_events()` returns REACTION_MOVE rows with available_at <= cutoff
    only (EXIT_BID/PNL labels are A9's).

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
  ask = K + C_ask - P_bid, `SpotQuote.feed='parity_cbbo1m'`. Ignores discounting/dividends/early exercise (about 0.1%
  at a one-week expiry). Spot is taken at the last minute boundary <= ts (age <= 60 s by construction).
- **Daily bars.** Yahoo split-adjusted `Close` (not Alpaca SIP). Moves with a split in (S, N] -> CORPORATE_ACTION.
- **cbbo-1s comparison (6.4) NOT RUN**: cbbo-1s not downloaded; `carryforward-check` runs internal-consistency
  checks only and reports ADAPTER STATUS: PROVISIONAL.
- **Degraded day 2025-10-22**: flagged in `events.data_quality_flags`; carry-forward allowed by default
  (`strict_degraded=True` treats the day as a gap) per DATA.md "flag as sensitivity, do not drop".
- **Quote windows**: only 15:30-16:00 ET (S-3, S) and 09:45-10:30 ET (N) were downloaded; a leg with no record
  inside the window before k is `NO_RECORD` (an older pre-window record is unknown, never assumed).
- **`.gitignore`**: `lake/` anchored to `/lake/` so the `desk/lake` package is tracked.
