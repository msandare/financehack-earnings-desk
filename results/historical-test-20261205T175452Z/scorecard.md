# Scorecard: historical-test-20261205T175452Z (HISTORICAL)

Seal: SEALED_OK

## Conclusion

Across 106 expected releases (11 run-up and 11 through-release opportunities), 0 had confirmed timing (inferred rows reported separately) and 68 had priced exits. The price-only account traded 0 packages (run-up) and 0 (through-release); the challenger traded 0 and 0. Economic ROI was 0% (run-up, price-only) and 0% (through-release, challenger), versus [unavailable: RUNUP:ALWAYS_BUY marks incomplete]% (run-up) and [unavailable: THROUGH:ALWAYS_BUY marks incomplete]% (through-release) for always-buy. The challenger's incremental ROI over price-only was 0 percentage points (80% interval 0 to 0): verdict INCONCLUSIVE. Agent move forecasts scored a mean WIS of 0.041231508485 versus 0.045300544535 for the historical baseline on 4 events: verdict EVIDENCE. The largest single event contributed [unavailable: no realized P&L in THROUGH:CHALLENGER]% of P&L. Results use OPRA consolidated minute quotes, full-spread fills, USD 0.70 per contract per side, and 10 release dates as independent clusters.

## Accounts

| Account | Rows | Buys | Closed | Open | Trading ROI % | Economic ROI % | Complete | Open cost basis ¢ |
|---|---|---|---|---|---|---|---|---|
| RUNUP:ALWAYS_BUY | 11 | 5 | 5 | 0 | [unavailable: incomplete] | [unavailable: incomplete] | False | 0 |
| RUNUP:CASH | 11 | 0 | 0 | 0 | 0 | 0 | True | 0 |
| RUNUP:CHALLENGER | 11 | 5 | 0 | 0 | 0 | 0 | True | 0 |
| RUNUP:PRICE_ONLY | 11 | 5 | 0 | 0 | 0 | 0 | True | 0 |
| RUNUP:RESEARCH | 11 | 5 | 0 | 0 | 0 | 0 | True | 0 |
| THROUGH:ALWAYS_BUY | 11 | 9 | 7 | 1 | [unavailable: incomplete] | [unavailable: incomplete] | False | 281140 |
| THROUGH:CASH | 11 | 0 | 0 | 0 | 0 | 0 | True | 0 |
| THROUGH:CHALLENGER | 11 | 9 | 0 | 0 | 0 | 0 | True | 0 |
| THROUGH:PRICE_ONLY | 11 | 9 | 0 | 0 | 0 | 0 | True | 0 |
| THROUGH:RESEARCH | 11 | 9 | 1 | 0 | 5.1504 | 5.1504 | True | 0 |

Accounts are never summed into one portfolio.

## Hypotheses

| ID | Comparison | Point (pp) | Diagnostic interval | Closed | Verdict |
|---|---|---|---|---|---|
| H2 | RUNUP:ALWAYS_BUY-CASH | [unavailable: n/a] | -3.52252 to -1.2536 | 5/0 | INCOMPLETE |
| H3 | THROUGH:CHALLENGER-PRICE_ONLY | 0 | 0 to 0 | 0/0 | INCONCLUSIVE |
| H4 | AGENT - HIST_BASELINE mean paired WIS (deployable) | -0.004069036 | -0.0066381869 to -0.0015829505 | None | EVIDENCE |
| H5 | promotion criteria 1-3 (8.5) | [unavailable: n/a] | [unavailable: n/a] to [unavailable: n/a] |  | NOT PROMOTED |
| Research diagnostic (RUNUP) | RUNUP:RESEARCH-CHALLENGER | 0 | 0 to 0 | 0/0 | INCONCLUSIVE |
| Research diagnostic (THROUGH) | THROUGH:RESEARCH-CHALLENGER | 5.1504 | 0 to 10.3008 | 1/0 | INCONCLUSIVE |

## Forecast scorecard

Scored events: 4

| Source | n | Mean WIS | Median abs err Q0.50 | Cov 50 | Cov 80 |
|---|---|---|---|---|---|
| HIST_BASELINE | 4 | 0.045300544535 | 0.0407067725 | 0.25 | 0.75 |
| AGENT_deployable | 4 | 0.041231508485 | 0.0382716525 | 0.25 | 0.5 |
| AGENT_when_answered | 4 | 0.041231508485 | 0.0382716525 | 0.25 | 0.5 |

Paired WIS difference (agent − baseline, deployable): -0.004069036 [-0.0066381869, -0.0015829505] → EVIDENCE

## Funnel

- RUNUP (primary, timing CONFIRMED+INFERRED): expected_releases 106 → schedule_recovered 11/106 → timing_confirmed 11/11 → session_supported 11/11 → definitions_standard 9/11 → matched_t0_frame 9/9 → spread_ok 5/9 → affordable 5/5 → model_supported 5/5
- THROUGH (primary, timing CONFIRMED+INFERRED): expected_releases 106 → schedule_recovered 11/106 → timing_confirmed 11/11 → session_supported 11/11 → definitions_standard 9/11 → matched_t0_frame 9/9 → spread_ok 9/9 → affordable 9/9 → model_supported 9/9

## Reliability

duplicate fills 0, balance differences 0¢, clock leaks 0, invariant failures 0

