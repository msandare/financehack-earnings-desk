# A13 ambiguity log (TDD 17.1 step 3)

Each scenario was written in plain language, its expected values were computed by hand (arithmetic in
`build_scenarios.py` comments), and then each expectation was re-checked against the TDD text. Where the text
allows more than one reading, the reading the scenarios assume is stated here; owners should confirm or file a
`contract-change` issue. 30% of the catalog lives in the hidden oracle outside this repository and is not listed.

## Conventions the scenarios assume

| ID | TDD | Question | Reading used by the scenarios |
|---|---|---|---|
| AMB-01 | 10.5, 14.9 | OPEN_ACCOUNT timestamp | Compared on amount only. WF-0 uses midnight UTC of the earliest plan t0's UTC date; the TDD does not define it. |
| AMB-02 | 7.4, 10.5 | How an entry fill moves the reservation | WF-0 convention: ENTRY_FILL carries `reserved_delta = -(fill cost)`, a separate RELEASE carries `q M (L - A)`. When A = L no non-zero RELEASE exists; scenarios compare only rows with a non-zero cash or reserved delta. |
| AMB-03 | 10.4 | Length of the exit window ("up to five exchange minutes") | Frames 10:01-10:05 are certainly inside. Whether 10:06 is inside is unclear (`exit_retry_minutes: 5`); scenarios avoid that boundary (first late record at 10:20). Behaviour after the window (any later retry) is also unspecified. |
| AMB-04 | 11.3, 10.7 #5 | Primary reason of the CASH row for an ineligible opportunity | Either CASH_ACCOUNT or the eligibility reason is accepted. |
| AMB-05 | 7.4, 10.2, 5.2 | Does the governor trust `ArmDecision.proposed_quantity`? | It is an upper bound (TradeIntent.quantity doc): authorized q = min(proposed, size_quantity(L, F, T, C_pos, available cash)). Over-proposals (q = 1 at L = 52.00; q = 3 at L = 13.32) must be re-sized to 0 and 2. Public: Q23, Q31. |
| AMB-06 | 17.5 Q30 | "Test mandate C0 = 5,000" with the default 10% cap gives C_pos = 500 < 3,501.40 | The cap is raised with C0 (`position_cap_fraction: 1.0`, C_pos = 5,000); otherwise nothing in Q30 is affordable. |
| AMB-07 | 10.1, Q05 | A duplicated OpportunityPlan (two exit intents for one package) | Dedupe (identical deterministic intent ids) or reject the input with an exception; both are safe. Public: Q05b. |
| AMB-08 | 10.8 | Same-timestamp exit proceeds funding a decision | With standard instants an exit fill (first frame strictly after u) never coincides with a decision at 15:45, so the 10.8 priority rule is exercised with a synthetic u = 15:44 ET. Public: N01 (allowed), N01b (one minute later: not allowed). |
| AMB-09 | 6.4 rule 3, 10.4 | A LegQuote with `status = OK` but a crossed book (ask < bid) | The engine should re-validate admissibility (defense in depth) and not fill. **Finding: the current engine trusts the status and fills at the crossed ask** (N04b fails). If owners decide A2's status is authoritative, drop N04b and record that the engine relies on A2 for 6.4 rule 3. |
| AMB-10 | 10.2 | Do authorized-but-unfilled entry orders count toward "at most 4 concurrent positions"? | Yes, otherwise five same-t0 orders could all fill. The refused order is the last in 10.8 key order (event_id). Public: N06. |
| AMB-11 | 3.6, Q15, Q28 | Who applies VETO_SCHEDULE_REVISED | The engine/governor denies authorization when `plan.schedule_revised` is true even if the ArmDecisions say BUY (Q15 mutant "stale schedule passed to authorization"). |
| AMB-12 | 10.7 #5 | Rows for an account that has no ArmDecision in a plan | The engine writes one row per account per opportunity (observed); the reason of such rows is unspecified and not asserted. |
| AMB-13 | 7.6, 18.5 | `research_cost_usd` on DecisionRecord rows of non-RESEARCH accounts | Billed only to RESEARCH (WF-0 economic ROI). Recomputation (recompute.py) sums research cost over rows with `arm == RESEARCH` only, so either 0 or an informational copy on other rows is tolerated. |
| AMB-14 | 18.3 | Funnel stage membership from per-account reasons | "Schedule recovered" and "timing CONFIRMED/INFERRED" have no distinct reason codes (UNCONFIRMED is NO_ADVANCE_SCHEDULE); "affordable" = some non-CASH funded row is not UNAFFORDABLE; "model supported" = some forecasting arm is not INSUFFICIENT_SUPPORT. See `recompute.py STAGES`; A9 should pin the same definitions. |
| AMB-15 | 16.3 | scorecard.json schema is not in the contracts | recompute.py reads `accounts.<account_id>.{final_cash_cents, realized_pnl_cents, fees_cents, trading_roi_pct, economic_roi_pct}` and `funnel.<POLICY>.<stage>` (WF-0 key names). |
| AMB-16 | Q22 | "A required mark withheld": intermediate or final mark? | Final mark (exit window prints nothing): NAV incomplete, ROI unavailable. Intermediate missing marks are untested. Public: Q22a. |
| AMB-17 | 10.4 | Zero-bid leg: "it stays open" | Packages are sold whole (package bid size = min of leg bid sizes = 0), so nothing is sold; selling the other leg alone is not modeled. Public: Q34. |
| AMB-18 | 4.2, 10.4 | Timestamp of the expiry RELEASE | t0 + 120 s (the deadline frame), as in WF-0, regardless of record sparsity. |
| AMB-19 | 4.2, 10.4 | "No entries after 15:50 ET" | Only bites under the fill-delay stress variants (t0 is always 15:45); not exercised here. |

## Re-check of each public scenario against the TDD

| Scenario | TDD text checked | Result |
|---|---|---|
| Q02 | 7.4 (A0 not an eligibility check), 10.4 (no midpoint fills, deadline), 18.6 | agrees; mid 4.905 < L to catch a midpoint mutant |
| Q03 | 10.2, 10.7 #1, 10.8 cash rule | agrees |
| Q05 | 10.1, 10.4 exit `min(q_remaining, bid sizes)`, 10.7 #4 | agrees |
| Q05b | 10.1 deterministic ids | AMB-07 |
| Q06 | 7.2 MISSING_EXIT (never imputed), 6.4 rule 1 (no carry across sessions), 10.4 | agrees |
| Q22a, Q22b | 18.5 trading ROI completeness, 18.6, 10.5 | AMB-03, AMB-16 |
| Q23 | 10.2 examples, 7.4 q = 0 -> UNAFFORDABLE | AMB-05 |
| Q31 | 7.4 reservation and release | AMB-05 |
| Q32a | 4.2 / 10.4 deadline inclusive, sparse records | agrees |
| Q34 | 10.4 zero-bid leg, 11.3 ZERO_BID_LEG | AMB-17 |
| N01, N01b | 10.8 priorities 1 < 3 | AMB-08 |
| N02 | 10.4 partial exits, 10.5 P&L, 10.7 #2 | agrees (per-package cost basis is exact: 100 A + F) |
| N04b | 6.4 rule 3 | AMB-09 (current engine fails) |
| N05 | 3.3 UTC persistence, 4.2 u, DST end 2026-11-01 | agrees |
| N06 | 10.2 concurrency | AMB-10 |
| N07 | 10.4 all-or-none, ask sizes >= q | agrees |
| N10 | 4.2 / 7.2 first frame strictly after u | agrees |

## Test gap found while seeding mutants (not an ambiguity)

`size_quantity` with `ROUND_CEILING` on the cash/cap budget survives `tests/contracts` (every contract test has a
budget >= T or < one unit). `tests/acceptance/test_money_boundaries.py` pins it; A0 may want the same case in
`tests/contracts`.
