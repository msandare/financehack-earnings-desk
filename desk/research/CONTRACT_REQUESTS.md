# A3 contract requests (for A0, label `contract-change`)

Additive only; A3 currently defines these locally in `desk/research` and will switch to the contracts
package once A0 publishes them.

1. **Reason codes** used by research outputs: `SOURCE_UNAVAILABLE`, `NO_MATCH`, `UNKNOWN`, `INJECTION_SUSPECT`,
   `RESEARCH_LATE`, `NO_FEATURE_SUPPORT`, `NO_QUARTERLY_GUIDANCE`, `STALE_PRIOR_RELEASE`, `CONFLICTING_GUIDANCE`,
   `NO_ARCHIVED_RELEASE`. Veto codes: `SCHEDULE_REVISED` (VETO_SCHEDULE_REVISED at refresh), `TIMING_UNRESOLVED`,
   `INJECTION_SUSPECT`.
2. **AsOfView.documents(issuer, kinds)** kinds enum: `earnings_release`, `eight_k`, `eight_k_exhibit`,
   `advance_notice`, `monthly_sales_release`, `news`. A3 ships `ResearchAsOfView` (documents/resolved_events only).
3. **Research feature record** consumed by A4/A5 (`$LAKE_ROOT/research/features.parquet`): key
   `(event_id, policy)`; fields `G1: float|None`, `G1_status`, `G1_metric`, `veto_codes: list[str]`,
   `evidence_ids: list[str]`, `feature_hash`, `cutoff_utc`. Suggest a frozen dataclass `ResearchFeatures` in contracts.
4. **Event ids (2026-12-05)**: research outputs are keyed by the calendar's opaque `event_id` (now WF-0 style
   `f"{ISSUER}-{FY}Q{q}"`, e.g. `NXPI-2025Q3`). `features.parquet` also carries `legacy_event_id` (informational,
   excluded from `feature_hash`) when the calendar provides it. Re-runs drop rows of superseded legacy ids
   (calendar `legacy_event_id` column or `calendar/event_id_map.parquet`). Suggest `PlannedEvent` gain an optional
   trailing `legacy_event_id: str | None = None` (additive) so consumers can join pre-migration artifacts.
5. **Lake root env var**: A3 resolves the lake from `LAKE_ROOT`, then `DESK_LAKE_ROOT`, then `DESK_LAKE_DIR`
   (contracts/env.py). Suggest one canonical name in `desk.contracts.env` (`DESK_LAKE_DIR`) plus a
   `DESK_DATA_ROOT` constant for the raw-data root, so tests can be pointed away from local data uniformly.
6. **Dependencies**: A3 no longer uses pydantic (Claim is a validated frozen dataclass); `anthropic` is imported
   lazily only inside `desk.research.llm._call` (the `llm` extra).
