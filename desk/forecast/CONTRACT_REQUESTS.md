# A6 contract requests (to A0 / Workstream B, label `contract-change`)

Status after integration (fix/forecast): A6 now uses `desk.contracts.types.MoveForecast` as its record
(`desk/forecast/record.py`), and exposes `desk.forecast.store:load_move_forecasts(cfg) -> list[MoveForecast]`.
`im_f: Decimal | None` is already in the contract (request 1a closed).

1. **Additive `MoveForecast.flags: tuple[str, ...] = ()`** (new optional trailing field). A6 needs reason codes
   per record: `BASELINE_SUBSTITUTED`, `NO_HISTORY_SUPPORT`, `NO_POOL_SUPPORT`, `IM_F_MISSING[:reason]`,
   `CROSSING_QUANTILES`, `NEGATIVE_QUANTILE`, `NON_FINITE_QUANTILE`, `BAD_QUANTILE_KEYS`, `MISSING_QUANTILES`,
   `REFUSAL`, `CACHE_HIT`, `UNVERIFIED_CITATIONS_DROPPED=n`, `PROSPECTIVE`, `HORIZON_HOURS_TO_T_F=x`, `K=n`,
   `POOL_N=n`, `MOVES_BASIS=...`, `LEGACY_EVENT_ID=...`, `RELABEL_OF_SHA256=...`, `RESEALED_AT=...`.
   Until then flags live in a side table: `IssuedForecast(record, flags)` in memory, a `flags` column in
   `move_forecasts.parquet` (next to `contract_json` = exact contract record), and a top-level `flags` key in
   sealed files (ignored by `codec.from_dict`). Once the field exists, `IssuedForecast` collapses to the record.
2. **Codec: typed quantile values.** `codec.from_dict(MoveForecast, d)` leaves `quantiles` values as `str`
   (the field is an untyped `dict`), so `fixture.load_fixture("WF-0").move_forecasts[i].quantiles["0.50"]` is
   `"0.045"`, not `Decimal`. Suggest typing it `dict[str, Decimal]` (the codec then needs a `dict` branch that
   decodes values) or documenting str values. A6 normalizes with `record.decode_record`.
3. **Reason codes** to add to the enum (Flag or a forecast-specific enum): `IM_F_MISSING`,
   `NO_HISTORY_SUPPORT`, `NO_POOL_SUPPORT`, `SPEND_CAP_REACHED`, `UNVERIFIED_CITATIONS_DROPPED`.
4. **Event ids are opaque.** A6 accepts any `event_id`; the shared manifest, baseline forecasts and prospective
   seals now use the WF-0 style ids (`NXPI-2025Q3`, `AVGO-2026Q4`, `COST-2027Q1`). Requested (same as A3):
   additive `PlannedEvent.legacy_event_id: str | None = None` so older artifacts can be joined.
5. **Lake root env var.** `desk/contracts/env.py` has `DESK_LAKE_DIR` (default `./data/lake`); A1/A3/A6 also
   honour `LAKE_ROOT` / `DESK_LAKE_ROOT`. Please pick one canonical name and add `DESK_DATA_ROOT` (raw
   provider downloads) so CI can point both away from local data.
6. **A2 / contracts mismatch seen while integrating (not A6-owned):** `desk/lake/api.py:spot_at` builds
   `SpotQuote(..., source="parity_cbbo1m")` but the contract `SpotQuote` has no `source` field (it has
   `issuer` and `feed`), so the A2 lake API raises `TypeError`; `tests/policy/*` and `tests/unit/test_a2_*`
   fail on the same mismatch. A6 `implied.py` falls back to the local DBN files when the lake API raises.
7. **Note for A3 (research tools) and A2 (lake)**: Finnhub `datetime` is not UTC for Benzinga. Benzinga
   items are stamped with US/Eastern wall-clock (EDT, UTC-4) written as UTC, so e.g. "Texas Instruments Q3
   EPS $2.62 Beats" (released 20:01 UTC on 2026-10-21) carries 16:02 "UTC" and passes a naive
   `published < 15:30 ET` filter. `desk/forecast/tools.py` applies available_at = datetime + 4 h for Benzinga,
   + 0 for Yahoo, + 5 h (conservative) for other sources.
8. **Two AGENT models per event.** `load_move_forecasts(cfg)` now returns AGENT rows from two models
   (`claude-opus-5-5` on all 40 shared events, `gemini-3.8-flash` on 16), distinguished only by `model_id`
   (`source` stays `AGENT` per the contract). Consumers that key forecasts by `(event_id, source)` (A9 evaluator,
   scorecard) must key by `(event_id, source, model_id)` or pick a model explicitly. Suggest documenting the
   key in 8.3 / `types.py`.
