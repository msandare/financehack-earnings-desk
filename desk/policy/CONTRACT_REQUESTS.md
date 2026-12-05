# Contract requests from A4/A5 (for A0 / Workstream B)

Status after integration onto `desk.contracts` (A0): A5 now uses A0's `money` (L, H, ALWAYS_BUY L, q,
reservation, F_side), `canonical` (snapshot_id_for, intent_id, content_hash), `enums`, `types`
(`OpportunityPlan`, `ArmDecision`, `DecisionSnapshot`, `TradeIntent`, `Forecast`, `Unsupported`,
`account_id_for`), `config.load_config()` and `released.read_released_labels()`. Nothing is re-implemented.
WF-0: `build_provider(...).plans(fx.events)` reproduces the fixture's THROUGH plan field-for-field, including
`snapshot_id`, and all five ArmDecisions (tests/policy/test_wf0_provider.py).

Open requests (additive, optional):

1. **PrimaryReason gaps** (A5 currently maps them, see `desk/policy/reasons.py`):
   - `NON_POSITIVE_LIMIT` (7.4 "L <= 0 -> pass with a reason"); mapped to `PRICE_ABOVE_LIMIT` today.
   - `INVALID_FORECAST` (7.8 NaN/negative V) and `LABEL_NOT_AVAILABLE` (frozen artifact's label cutoff not before
     t0); both mapped to `INSUFFICIENT_SUPPORT` today.
2. **Skipped strikes**: `OpportunityPlan.skipped_strikes` is `tuple[str, ...]`; A5 writes `"<K>:<reason>[:<leg>]"`
   with reasons `MISSING_LEG`, `NO_QUOTE`, `BID_NOT_POSITIVE`, `ASK_BELOW_BID`, `SIZE_ZERO` (e.g. `"225:NO_QUOTE:C"`).
   Please confirm the format or add a `SkipReason` enum.
3. **WF-0 `ArmDecision.model_id`**: the fixture leaves it `None` while `snapshot.model_ids` carries the ids; A5 fills
   `model_id` on forecasting arms (same id as `snapshot.model_ids[arm]`). Please set it in the fixture or confirm
   consumers ignore it (A5's WF-0 test compares every other field exactly).
4. **Codec of `DecisionSnapshot.forecasts`**: `from_dict` leaves this untyped dict's values as strings ("8.5"); A5
   produces `Decimal` V (canonical JSON identical). Consumers should `Decimal(str(v))` it.
5. **Eligibility of priced-but-ineligible plans**: for `NO_ADVANCE_SCHEDULE` (UNCONFIRMED timing) and
   `EXCESS_SPREAD`, A5 still selects contracts and fills `legs/p0/s0/a0` (so A9 can label Train/Validation);
   `snapshot` is `None` for UNCONFIRMED timing; every arm is `PASS` with the eligibility reason (CASH:
   `CASH_ACCOUNT`). A9 should apply its own `label_max_spread` (0.25) filter on `s0`.
6. **Plan flags vs arm flags**: event-level flags (`SYNTHETIC`, `INFERRED_TIMING`, `OFF_SESSION`) go on
   `OpportunityPlan.flags`; arm-level ones (`ASK_ABOVE_LIMIT_AT_T0`, `NO_FEATURE_SUPPORT`, `RESEARCH_LATE`,
   `SOURCE_UNAVAILABLE`, `INJECTION_SUSPECT`) on `ArmDecision.flags`, sorted by value (matches WF-0).
7. **schedule_revised**: set when A3 research reports a `SCHEDULE_REVISED` veto; only the RESEARCH arm passes
   with `VETO_SCHEDULE_REVISED`. Tell us if the governor should veto every arm instead.
8. **A2 SpotQuote** (for A2, not A0): `desk.lake.api.spot_at` still builds the pre-A0 `SpotQuote(source=...)`;
   A5's lake port rebuilds an A0 `SpotQuote(issuer, ..., feed="parity_cbbo1m")` from `parity_spot` until fixed.
9. **Labels env flag**: A4 falls back to `PROVISIONAL_A4` labels only with `DESK_ALLOW_PROVISIONAL_LABELS=1`
   (not in `desk.contracts.env`; add it there if B wants the name registered).
