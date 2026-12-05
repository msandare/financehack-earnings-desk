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
