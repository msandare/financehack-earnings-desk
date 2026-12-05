# SUBMISSION.md verification ledger

Checked against `SUBMISSION.md` at HEAD `5b2324f`, 2026-12-05, between 13:51 and 14:20 ET. Every row cites primary evidence: a committed file and key, a recomputation, a re-hash, a test or harness run, or a code line. No claim was accepted because another document asserts it. `docs/WORKSTREAM_A_NOTES.md` was treated as a secondary report, never as evidence. All desk commands ran with `DESK_RUNS_DIR=$(mktemp -d)`, and no git command that changes state was run.

`R/` = `results/historical-test-20261205T175452Z/`. `SC` = `R/scorecard.json`. `PD` = `R/public/public_decisions.csv`.

## Summary

| Class | Count |
|---|---|
| VERIFIED | 127 |
| WRONG | 6 |
| REPORTED-NOT-VERIFIABLE | 19 |
| **Total** | **152** |

Commands I ran myself, with their results:

- `uv run pytest -q tests/research/test_cutoff.py`: 9 passed, exit 0.
- `uv run lint-imports`: "Contracts: 5 kept, 0 broken", exit 0.
- `uv run python tests/acceptance/mutation/run_mutants.py --ids <the 8 CI ids>`: KILLED=8, "MUTATION GATE: PASS".
- `uv run python -m desk replay --fixtures all --mode fixture`: "4/4 fixtures PASS", each with 0 mismatches.
- `desk audit --run last --check balances,clock,dedup,invariants` (on fixture-gf3): PASS.
- `tests/adversarial/recompute.py --all $DESK_RUNS_DIR`: MATCH on all 4 fixtures.
- `uv run pytest -q` (full suite): exit 0, 601 tests, 571 passed and 30 skipped (counted from the progress marks), 0 failed.
- Re-hashed all 8 sealed prospective files with `shasum -a 256`.
- Recomputed `seal_sha256` with `desk.evaluation.seal.content_hash`: matches.
- Recomputed P&L and position counts from `PD` (110 rows).

## Ledger

| ID | Claim (short quote) | Class | Evidence |
|---|---|---|---|
| C1 | "Mike Sandare, Alex Olive" | VERIFIED | `git shortlog -sne HEAD`: Alexandre Olive (69 commits), Mike Sandare (34). The team name has no repo source and is not checked. |
| C2 | "FinanceHack, December 5, 2026" | VERIFIED | Date only: `R/manifest_seal.json` sealed_at `2026-12-05T17:54:52Z`, and the commits are dated 2026-12-05. |
| C3 | Repo URL | VERIFIED | `git remote -v` shows origin `https://github.com/msandare/financehack-earnings-desk.git`, and `curl` returns HTTP 200. |
| C4 | Website URL | VERIFIED | `curl https://msandare.github.io/financehack-earnings-desk/` returns HTTP 200. |
| C5 | Official run `results/historical-test-20261205T175452Z/` | VERIFIED | The directory is tracked (git ls-files), and `R/run.json` has run_id `historical-test-20261205T175452Z`. |
| C6 | "Walkthrough video ... (75 s)" | VERIFIED | `ffprobe site/dist/assets/walkthrough.mp4` gives a duration of `75.000000`. This is the local build; I did not inspect the deployed page's embed. |
| C7 | "Screenshots: `docs/screens/`" | VERIFIED | 7 tracked PNGs (architecture, bet, hero, honesty, mobile-hero, results, timeline-step7). |
| C8 | "deterministic, point-in-time historical replay" | VERIFIED | `R/run.json` has mode `HISTORICAL`. The fixture replay is deterministic (4/4 PASS, 0 mismatches). Point-in-time: see C110-C111. |
| C9 | reports "edge, no edge, or not enough evidence" | VERIFIED | The verdict set in TDD 18.8 (`docs/TDD-v2.1-rev3.md:1445-1458`) is applied in `SC.hypotheses[*].verdict`. |
| C10 | "six issuers (COST, WMT, TGT, TXN, NXPI, ADI)" | VERIFIED | `config/hack.yaml` line 2: `universe: [COST, WMT, TGT, TXN, NXPI, ADI]`. |
| C11 | "from 2024 to November 2026" | VERIFIED | `config/hack.yaml` `calendar.releases_from: 2024-01-01`, `releases_to: 2026-11-30`. |
| C12 | decision session placed before the release, BMO or AMC | VERIFIED | `config/hack.yaml` `inferred_timing {amc_call_at_or_after: "16:30", bmo_call_at_or_before: "10:00"}` and `timing.through {entry: "15:45", exit_next_session: "10:00"}`. `SC.funnel.*.primary` session_supported is 11/11 in both policies. |
| C13 | LLM agents "Claude Opus 5.5 and Gemini 3.8 Flash" | VERIFIED | `desk/forecast/sealed/*__AGENT_claude-opus-5-5.json` has model_id `claude-opus-5-5`, and `*__AGENT_gemini-3.8-flash.json` has `gemini-3.8-flash`. The flags include `MODEL_RETURNED=...`. |
| C14 | "see only evidence available at the cutoff" | VERIFIED (mechanism) | `tests/research/test_cutoff.py` passes (9 tests), and every sealed record has `contamination: NONE`. Scope: the tests cover the research/AsOf retrieval paths. The 40-event evidence bundles are not committed, so they cannot be re-checked. |
| C15 | scored against a historical baseline with WIS | VERIFIED | `SC.forecast.HIST_BASELINE.mean_wis` and `SC.forecast.paired_deployable`. Scoring code is in `desk/forecast/scoring.py`. |
| C16 | price-only = "10% trimmed mean of past exit-bid ratios" | VERIFIED | `config/hack.yaml` `models.trim_fraction: 0.10`. TDD `:546` gives the trimmed mean rationale. |
| C17 | challenger "following Milian (2023) and Goyal and Saretto (2009)" | **WRONG** (wording) | The TDD records that the ratio must be "described as an adaptation of Milian's difference sort" (`docs/TDD-v2.1-rev3.md:47`, `:109`). It is only "related to" Goyal and Saretto (`:586`). The years are correct: JRFM 16(5) is from 2023, and JFE 94(2) from 2009. |
| C18 | five accounts per policy (cash, always-buy, price-only, challenger, research) | VERIFIED | `SC.accounts` has 10 keys: {RUNUP, THROUGH} × {CASH, ALWAYS_BUY, PRICE_ONLY, CHALLENGER, RESEARCH}. |
| C19 | "USD 50,000 each" | VERIFIED | `SC.accounts[*].c0_cents = 5000000`, and `config/hack.yaml` `starting_equity_usd: 50000`. |
| C20 | two timing policies (run-up, through-release) | VERIFIED | `SC.funnel` keys are `RUNUP` and `THROUGH`. |
| C21 | "fills against later minute OPRA quotes" | VERIFIED | `config/hack.yaml` `order_validity_s: 120  # frames ending in (t0, t0 + 120 s]`, plus `providers.databento quotes_schema: cbbo-1m`. |
| C22 | "crosses the full spread, pays fees, and never fills at the midpoint" | VERIFIED | Mutant M01-midpoint-fill is KILLED in the harness run. `config/hack.yaml` sets `fee_per_contract_side_usd: 0.70`. `SC.conclusion` reads "full-spread fills, USD 0.70 per contract per side". |
| C23 | "append-only journal. Balances are a fold of the journal" | VERIFIED | `desk/contracts/env.py:24` ("Journal is a separate append-only table"). `desk audit ... balances` PASS on the fixtures. `desk/state/mongo_check.py:211` checks "Q04 fold identical after restart". |
| C24 | rubric "frozen before the test block was opened" | VERIFIED | The TDD's last commit is `648bd5d` (2026-12-05T16:46Z), before sealed_at 17:54:52Z. `git diff --stat 4ec829d HEAD -- config docs/TDD-v2.1-rev3.md` shows no change. `config/hack.yaml` holds `delta_pp: 0.50` and the bootstrap settings. |
| C25 | "ordered rubric ...: EFFECT ABOVE δ / POSITIVE EFFECT / NO ... EDGE / INCONCLUSIVE / INCOMPLETE" | **WRONG** (order) | The rule order in TDD 18.8 (`:1449-1458`) is: 1 INCOMPLETE, 2 INCONCLUSIVE, 3 NO ECONOMICALLY MEANINGFUL EDGE, 4 EFFECT ABOVE δ, 5 POSITIVE EFFECT (diagnostic), 6 INCONCLUSIVE. The verdict set is right; the order shown is not the rubric order. |
| C26 | "historical simulation" | VERIFIED | `SC.evidence_level` = "Forecast and trading evaluation (historical simulation)". |
| C27 | "INFERRED timing on all 11 releases per policy" | VERIFIED | `SC.funnel.{RUNUP,THROUGH}.confirmed_only.counts.timing_confirmed = 0` of `expected_releases = 11`. `SC.conclusion`: "0 had confirmed and 11 had inferred timing". |
| C28 | "sealed test block, July–November 2026" | VERIFIED | `config/hack.yaml` `test: [2026-07-01, 2026-11-30]`. `R/manifest_seal.json` has partition `test` and event_count 11. `SC.seal.status = SEALED_OK`. |
| C29 | "0 duplicate fills, 0¢ balance differences, 0 clock leaks, 0 invariant failures" | VERIFIED | `SC.reliability`: duplicate_fills 0, balance_difference_cents 0, clock_leaks 0, invariant_failures 0. |
| C30 | "`desk audit` PASS" (official run) | REPORTED-NOT-VERIFIABLE | No audit output and no journal for the official run are committed under `R/`. I reproduced the audit only on fixtures (`audit fixture-gf3 ...: PASS`). |
| C31 | "independent recomputation from the fills alone matches (G5)" (official run) | REPORTED-NOT-VERIFIABLE | `git grep G5 results/` finds nothing, and the fills/journal are not committed. G5 reproduced only on fixtures (`recompute.py --all`: MATCH × 4). |
| C32 | "golden fixtures (WF-0, GF-1..3) reproduce to the cent" | VERIFIED | `desk replay --fixtures all --mode fixture`: "PASS WF-0 ... GF-3 (0 mismatches)", "4/4 fixtures PASS". |
| C33 | Through: "11 releases; 9 had a standard expiry (2 NXPI events ... NO_EXPIRY)" | VERIFIED | `SC.funnel.THROUGH.primary.counts`: expected 11, definitions_standard 9. `SC.funnel.THROUGH.eligibility_reasons = {NO_EXPIRY: 2}`. In `PD`, the NO_EXPIRY rows are NXPI-2026Q2 and NXPI-2026Q3. |
| C34 | "all 9 were within the 8% spread limit, affordable and model-supported" | VERIFIED | THROUGH counts: spread_ok 9, affordable 9, model_supported 9. `config/hack.yaml` `funded_max_spread: 0.08`. |
| C35 | Run-up: "11 releases; 9 had a standard expiry; 5 remained after the spread filter" | VERIFIED | RUNUP counts: 11 → definitions_standard 9 → spread_ok 5. `eligibility_reasons {EXCESS_SPREAD: 4, NO_EXPIRY: 2}`. The EXCESS_SPREAD events in `PD` are ADI-2026Q3/Q4 and TXN-2026Q2/Q3. |
| C36 | "The models said BUY on every eligible event" | VERIFIED | `SC.funnel.*.primary.accounts`: PRICE_ONLY and CHALLENGER have buy = eligible (5/5 run-up, 9/9 through). |
| C37 | "ask stayed above their limit for the whole two-minute window" | VERIFIED | In `PD`, every PRICE_ONLY and CHALLENGER BUY row has primary_reason `LIMIT_EXPIRED` (5 run-up, 9 through). The window is `order_validity_s: 120`. |
| C38 | "price-only and challenger filled 0 packages in both policies" | VERIFIED | `SC.accounts.{RUNUP,THROUGH}:{PRICE_ONLY,CHALLENGER}.filled = 0`. |
| C39 | t0-ask counterfactual "−16.0% through release and −7.5% in the run-up" | VERIFIED | `SC.accounts.THROUGH:PRICE_ONLY.pass_quality.buys_mean_cf_r_pkg = -0.1604911848` (n 9) and `RUNUP:... = -0.074775048` (n 5). The basis is "counterfactual r_pkg at A0 with the label B_exit (7.2)". |
| C40 | "Not filling avoided those losses (a diagnostic, not a verdict)" | VERIFIED | Follows from C38 and C39 (mean counterfactual < 0, realized 0). It is labeled as a diagnostic. |
| C41 | Always-buy through: "−USD 5,657.60 realized on 7 closed positions" | VERIFIED | Recomputed from `PD`: the sum of THROUGH:ALWAYS_BUY realized_pnl_cents is −565760, with 7 FILLED_CLOSED rows. `SC...THROUGH:ALWAYS_BUY.realized_pnl_cents = -565760`, closed 7. |
| C42 | "(1 of 7 positive)" | VERIFIED | `PD`: only WMT-2027Q2 is positive (+257520). `per_package.hit_rate = 0.1428571429`. |
| C43 | "plus 1 open position (ADI-2026Q4, zero bid at exit)" | VERIFIED | `PD`: ADI-2026Q4 is `FILLED_OPEN` with flags `EXIT_UNRESOLVED\|ZERO_BID_LEG` and nav_complete false. `SC...open = 1`. Not stated in the claim: 1 of the 9 BUYs did not fill (`LIMIT_EXPIRED`). |
| C44 | Run-up: "−USD 1,173.80 on 5 closed positions" | VERIFIED | `PD` sum is −117380, with 5 FILLED_CLOSED rows. `SC...RUNUP:ALWAYS_BUY.realized_pnl_cents = -117380`. |
| C45 | "(0 of 5 positive)" | VERIFIED | All 5 `PD` values are negative, and `hit_rate = 0`. |
| C46 | Research "+USD 2,575.20 (+5.15% economic ROI)" | VERIFIED | `PD` THROUGH:RESEARCH has one row, +257520¢. Recomputed 257520 / 5,000,000 = 5.1504%, which matches `economic_roi_pct = 5.1504`. |
| C47 | "from one fill (WMT-2027Q2)" | VERIFIED | Through-release only: `THROUGH:RESEARCH.filled = 1`. `RUNUP:RESEARCH.filled = 0`; the claim does not say which policy. |
| C48 | "INCONCLUSIVE (rubric rule 2: only 1 closed position)" | VERIFIED | `SC.hypotheses["Research diagnostic (THROUGH)"]`: rule 2, "fewer than 5 closed positions (1, 0)". |
| C49 | "Removing the largest winner ... takes it to 0" | VERIFIED | `SC.stress.variants[name=largest_winner_removed:WMT-2027Q2].points_pp["THROUGH:RESEARCH-CHALLENGER"] = "0"`. |
| C50 | H2 "NO ECONOMICALLY MEANINGFUL EDGE" | VERIFIED | `SC.hypotheses[H2].verdict`, rule 3. |
| C51 | "−2.35 pp of equity" | VERIFIED | `point = -2.3476`, which rounds to −2.35. |
| C52 | "80% interval ... −3.52 to −1.25 pp" | VERIFIED | `diagnostic.lo = -3.52252`, `hi = -1.2536`, `interval = 0.8`. |
| C53 | "entirely below δ = 0.5 pp" | VERIFIED | `rule_reason`: "diagnostic upper bound -1.2536000000 < delta 0.5". `config/hack.yaml` `delta_pp: 0.50`. |
| C54 | "(5 closed positions, 10 release-date clusters)" | VERIFIED | `closed = "5/0"`, `diagnostic.clusters = 10`, events 11. |
| C55 | "uses the post-seal evaluator fix `29f1376` (ROI from the ending NAV ...)" | VERIFIED | `git log -1 29f1376`: "A9 reporting fixes after the sealed run ... ROI from ending NAV (intermediate missing marks counted separately)". |
| C56 | "8 intermediate marks were missing on days without lake quotes" | VERIFIED (count) | `SC.accounts.RUNUP:ALWAYS_BUY.intermediate_marks_missing = 8`. The cause ("days without lake quotes") is not recorded in `R/`. |
| C57 | "At seal time the evaluator returned INCOMPLETE for H2" | VERIFIED | `git show 1479bc0:R/scorecard.json`: H2 INCOMPLETE, "a required mark is missing in a compared arm"; RUNUP:ALWAYS_BUY economic_roi_pct is None. |
| C58 | Through-release always-buy vs cash "INCOMPLETE" (ADI-2026Q4 open, ROI unavailable) | VERIFIED | `SC.comparisons["THROUGH:ALWAYS_BUY-CASH"]`: rule 1, `arm_economic_roi_pct: null`, `complete: false`. `incomplete_reasons` cites the open position without a bid. |
| C59 | H3 "INCONCLUSIVE; neither arm closed a position" | VERIFIED | `SC.hypotheses[H3]`: closed "0/0", rule 2. |
| C60 | H4 "EVIDENCE on 4 sealed test events (paired WIS −0.0045, 80% interval −0.0062 to −0.0028)" | VERIFIED | `SC.forecast.paired_deployable`: n 4, mean_diff −0.004524036, lo −0.0062031869, hi −0.0028367411, verdict EVIDENCE. The TDD 18.8 H4 rule (upper bound < 0) is met. |
| C61 | "The sealed agent series mixes models" | REPORTED-NOT-VERIFIABLE | `SC.forecast` has no model_id breakdown, only `counts.AGENT.issued = 80` (against 40 for HIST_BASELINE) and cost_usd 2.837054. The per-model rows of the sealed series are not committed. |
| C62 | H5 "NOT PROMOTED (by construction on the event day)" | **WRONG** (wording) | `SC.hypotheses[H5].note`: "NOT PROMOTED by construction on Saturday (8.5)". Criterion 4 is "cannot be met on Saturday". The reason is the hackathon day, not an earnings event day. |
| C63 | "40-event shared manifest (Oct–Nov 2026" | VERIFIED | `config/hack.yaml` `shared_manifest.window: [2026-10-01, 2026-11-30]`. `SC.forecast.counts.HIST_BASELINE.issued = 40`. |
| C64 | "all after the models' stated cutoff" | VERIFIED | `desk/forecast/config.py:22` `MODEL_TRAINING_CUTOFF = date(2026, 6, 30)` and `desk/forecast/claude.py:35` set a cutoff before the window start of 2026-10-01. `SC.forecast.counts.AGENT.contamination_possible = 0`. Gemini uses the same single cutoff constant; no separate Gemini cutoff is recorded. |
| C65 | "event-cluster bootstrap, 80% interval" (40-event table) | REPORTED-NOT-VERIFIABLE | The method is configured (`config/hack.yaml` `bootstrap {resamples: 2000, cluster: release_date, interval: 0.80}`). The 40-event run's output is not committed. Its only source is `docs/WORKSTREAM_A_NOTES.md` §4a. |
| C66 | HIST_BASELINE n 40, mean WIS 0.0320 | REPORTED-NOT-VERIFIABLE | `move_forecasts.parquet` and the model comparison output (`desk_lake/forecast/model_comparison.md`) are not committed. The only source is NOTES:56. |
| C67 | Claude 0.0299, −0.00214 [−0.00394, −0.00032] | REPORTED-NOT-VERIFIABLE | Same missing files. Only NOTES:57, 65. |
| C68 | Gemini 0.0302, −0.00176 [−0.00289, −0.00063] | REPORTED-NOT-VERIFIABLE | Same missing files. Only NOTES:58, 66. |
| C69 | Claude vs Gemini −0.00038 [−0.00132, +0.00059] | REPORTED-NOT-VERIFIABLE | Same missing files. Only NOTES:67. |
| C70 | "68% and 72% coverage, against 80% for the baseline" | REPORTED-NOT-VERIFIABLE | Same missing files. Only NOTES:56-58, 72-73. |
| C71 | "40 events from 25 release dates" | REPORTED-NOT-VERIFIABLE | The manifest with release dates is not committed. Only NOTES:65-67, 77. |
| C72 | prospective forecasts "issued Dec 5 before the events" | VERIFIED | issued_at: baseline `2026-12-05T16:47:15Z`, Claude `17:55:53Z`, Gemini `18:16:42Z`. Commits `5a1adb7` (17:57Z) and `403d20d` (18:17Z) are before Dec 9 and Dec 10. |
| C73 | "scored after release, never pooled" | REPORTED-NOT-VERIFIABLE | This is a future commitment: the events (Dec 9 and Dec 10) have not happened, and no scoring output exists. |
| C74 | "Broadcom, Dec 9", "Costco, Dec 10" | VERIFIED | The legacy ids in `HASHES.txt` are `AVGO-2026-12-09` and `COST-2026-12-10`, and the baseline flags include `LEGACY_EVENT_ID=AVGO-2026-12-09`. |
| C75 | Broadcom medians "8.4% / 7.5% / 8.7%" | VERIFIED | `quantiles.0.50`: AVGO-2026Q4 baseline 0.08405745, Claude 0.075, Gemini 0.087. |
| C76 | Costco medians "2.66% / 2.3% / 2.25%" | VERIFIED | `quantiles.0.50`: COST-2027Q1 baseline 0.02658247, Claude 0.023, Gemini 0.0225. |
| C77 | Broadcom sha256 `31a0e87c…/5066fcbe…/1d41c568…` | VERIFIED | `shasum -a 256`: AVGO-2026Q4__HIST_BASELINE.json 31a0e87ce335…, AVGO-2026Q4__AGENT_claude-opus-5-5.json 5066fcbe9134…, AVGO-2026Q4__AGENT_gemini-3.8-flash.json 1d41c5682909…. |
| C78 | Costco sha256 `58dbcaf4…/7ca7a651…/82d14e6c…` | VERIFIED | `shasum -a 256`: COST-2027Q1__HIST_BASELINE.json 58dbcaf4e81b…, COST-2027Q1__AGENT_claude-opus-5-5.json 7ca7a6515bcf…, COST-2027Q1__AGENT_gemini-3.8-flash.json 82d14e6c9ef5…. |
| C79 | "Full hashes are in `desk/forecast/sealed/HASHES.txt`" | VERIFIED | All 6 full hashes are present, and each matches the re-hash. |
| C80 | Gemini web results "re-queried about 20 minutes after Claude's" | VERIFIED | Gemini AVGO flags: `YOUCOM_RESPONSE_SHA256=...@2026-12-05T18:16:43.248738`, and the prior (Claude) response at `17:55:54.522945`, a gap of 20 min 49 s. |
| C81 | "flagged (`YOUCOM_REQUERIED`)" | VERIFIED | `AVGO-2026Q4__AGENT_gemini-3.8-flash.json` flags contain `YOUCOM_REQUERIED` and `YOUCOM_PRIOR_RESPONSE_SHA256=...`. |
| C82 | "The prompt hash was identical" | VERIFIED | Both models record `prompt_hash sha256:13c9c30c…`. Recomputed from code: `desk.forecast.gemini.PROMPT_HASH == desk.forecast.claude.PROMPT_HASH == sha256:13c9c30ce152…`. `claude.py:29` imports the Gemini prompt hash and builder. |
| C83 | "the web results and the re-issued baseline record differed" | VERIFIED | Web hashes: Claude a2931a0a…/0b274c0b…, Gemini 82315259…/0a2cfb7b…. Baseline evidence ids: Claude `baseline:mf-c97012f8…`, Gemini `baseline:mf-c328aee3…`. Neither equals the sealed baseline shown in the table (`forecast_id mf-af6c1bf8…`). |
| C84 | "With 11 events per policy, INCONCLUSIVE and INCOMPLETE are the honest outcomes." | **WRONG** (inconsistent) | The same document reports H2 = NO ECONOMICALLY MEANINGFUL EDGE (`SC.hypotheses[H2]`) and H4 = EVIDENCE (`SC.hypotheses[H4]`). Not all outcomes are INCONCLUSIVE or INCOMPLETE. |
| C85 | "No claim of profitability is made." | VERIFIED | `SUBMISSION.md` uses "profitab" only in this sentence, which complies with TDD 19.5 rule 1 (`:1545`). |
| C86 | "every source carries the earliest instant it could have been seen" | VERIFIED (mechanism) | `available_at` is the cutoff key in `tests/research/test_cutoff.py:76`. Labels carry availability instants (`desk/evaluation/labels.py`). |
| C87 | "Cutoff tests (`tests/research/test_cutoff.py`, Q07) prove that a document available one second after the cutoff is invisible" | VERIFIED | `test_cutoff.py:1`: "Q07: a document available one second after the cutoff is rejected by every retrieval path". `:12`: `FUTURE = (CUTOFF + pd.Timedelta(seconds=1))`. Run: 9 passed. |
| C88 | "the audit found 0 clock leaks" | VERIFIED | `SC.reliability.clock_leaks = 0`. |
| C89 | outcomes "in a separate store that only the evaluator process opens" | VERIFIED (import level) | `.importlinter` contract (a), "only desk.evaluation imports the outcome store": KEPT. This is a static import contract, not a runtime process check. |
| C90 | "import-linter contracts enforced in CI" | VERIFIED | `.github/workflows/ci.yml:63-64` `run: uv run lint-imports --no-cache` (on push to main and on pull_request). The local run kept 5 of 5 contracts. |
| C91 | "In the official run this is a software boundary" | VERIFIED | `R/run.json` `adapters.decision_store.impl = "sqlite"`, and `sponsors.mongodb.active = false`. |
| C92 | "a MongoDB credential boundary is built and qualified" | VERIFIED | `results/mongo_qualification.txt` reads "RESULT: PASS" (Q37-AUTHZ, Q46-INSERT). |
| C93 | fixture "expected cash, fees and ROI are hand-computed literals written independently of the desk code" | VERIFIED (literals) | `fixtures/build_fixtures.py:3`: "every EXPECTED value below is a hand-computed literal ... never produced by implementation code". The expected blocks are literals (`:154`, `:254`, `:272`, `:290`). The inputs are built with `desk.contracts` dataclasses (`:18-27`). That expected values are "hand-computed" rests on the docstring. |
| C94 | "the replay reproduces them to the cent" | VERIFIED | See C32. |
| C95 | "19 adversarial scenarios that are in the repo" | VERIFIED (count) | `ls tests/adversarial/scenarios \| wc -l` gives 19. That they were authored by a separate QA agent is not checkable from the repo. |
| C96 | "a further hidden set kept outside the repo" | REPORTED-NOT-VERIFIABLE | Self-disclosed as uninspectable: the set is outside the repo. |
| C97 | mutation: midpoint fills | VERIFIED | `mutants.yaml` M01-midpoint-fill is in the CI id list (`ci.yml:108-111`). Harness result: KILLED. |
| C98 | mutation: "a future exit funding an earlier entry" | VERIFIED | M05-future-exit-funds-entry: KILLED by `tests/adversarial/test_scenarios.py::test_scenario[n01b]`. |
| C99 | mutation: "a stale schedule" | VERIFIED | M06-stale-schedule-authorized: KILLED by `test_q28_schedule_revised_no_orders`. |
| C100 | mutation: "a zero-bid leg treated as sold" | VERIFIED | M07-zero-size-exit-leg-sold: KILLED. |
| C101 | mutation: "money rounding" | VERIFIED | Four M00 money mutants (target ceiling, budget ceiling, fee one leg, limit ceiling): all KILLED, "MUTATION GATE: PASS". Not part of the claim: M02, M03 and M04 are `TODO` placeholders and not in CI (`ci.yml:106-107`). |
| C102 | "test events sha256 `ab5b9540…4143845`" | VERIFIED | `R/manifest_seal.json` `events_sha256 = ab5b9540…fdaef4143845`. It is covered by the recomputed seal hash (C103). The event objects are not committed, so this hash cannot be recomputed independently. |
| C103 | "seal sha256 `0acfb58c…f97e1a`" | VERIFIED | `content_hash({k: v for k, v in seal if k not in (sealed_at, seal_sha256)})` returns `0acfb58cf0ff…2ff97e1a`, which equals the stored `seal_sha256` (True). |
| C104 | "code `4ec829d`" | VERIFIED | `R/manifest_seal.json hashes.code` and `R/run.json git_sha` are both `4ec829dad6d4…`. |
| C105 | "journal hash `3082a1c7d446` (from the run log ...)" | REPORTED-NOT-VERIFIABLE | `git grep 3082a1c7d446` finds nothing. The run log (`/local/home/oliaalex/desk_runs_official.log`) is not committed. The document already discloses this. |
| C106 | "Evaluator reporting fixes made after the seal changed no decision or journal entry" | VERIFIED (decisions) | `git diff --stat 1479bc0 HEAD -- results/` does not list `public_decisions.csv`, `public_missingness.csv`, `run.json` or `manifest_seal.json`. The journal itself is not committed. |
| C107 | "one of them changed the H2 verdict" | VERIFIED | INCOMPLETE at `1479bc0` (C57); NO ECONOMICALLY MEANINGFUL EDGE at HEAD. |
| C108 | `desk` CLI commands: calendar, lake, research, train, forecast, replay, audit, labels, evaluate, stress, export, UI, MongoDB | VERIFIED | `python -m desk --help` lists all 13, plus doctor, models and manifest. |
| C109 | replay engine: event queue, governor, all-or-none broker, journal with fold and invariants | VERIFIED | `desk/execution/{engine,governor,broker}.py`. The audit checks `invariants` (PASS). |
| C110 | evaluator: labels with availability instants, cluster bootstrap, ordered rubric, stress set | VERIFIED | `SC.hypotheses[*].diagnostic` (2000 resamples, seed 20261205, clusters). `R/stress.json` has 13 RUN variants. `SC.labels`. |
| C111 | "public export with no raw quotes and no outcome store" | VERIFIED | Every `PD` row has `rights_class = DERIVED_FROM_LICENSED_OPRA_NO_RAW_QUOTES`. `desk export --help`: "--public: no raw quotes, no outcome store". |
| C112 | "an EDGAR and Yahoo release calendar" | VERIFIED | The `desk calendar` command exists, and `desk/forecast/data.py` and `tools.py` reference EDGAR and Yahoo. |
| C113 | "Databento OPRA → Parquet lake with checksums and carry-forward" | VERIFIED | `desk/lake/convert.py`, `desk/lake/carryforward.py`, `desk/lake/MANIFEST_extra.sha256`, `data/MANIFEST.sha256`. |
| C114 | "research index over 4,859 dated documents" | REPORTED-NOT-VERIFIABLE | The only source is `docs/WORKSTREAM_A_NOTES.md:13`. The research store and `tool_calls.parquet` are not committed. |
| C115 | "model training on released labels only" | REPORTED-NOT-VERIFIABLE | The only evidence is `R/frozen_hashes.txt` (`refused_not_before_cutoff=0 refused_partition=0`), which says it was copied from `desk_runs_official.log`, an uncommitted log. |
| C116 | "move-forecast agents" | VERIFIED | `desk/forecast/{agent,claude,gemini}.py` and 4 sealed AGENT records. |
| C117 | inspector, showcase site with auto-generated video, adversarial scenarios, mutation harness, G5 recompute | VERIFIED | `ui/inspector.py`, `site/build_site.py`, `site/dist/assets/walkthrough.mp4`, `tests/adversarial/`, `run_mutants.py`, `recompute.py` (ran: MATCH). The "hidden oracle" is covered by C96. |
| C118 | "Claude (Opus 5.5 via Claude Code)" as the move-forecast agent | **WRONG** | The forecasts call the Anthropic Messages API directly: `desk/forecast/claude.py:1` ("Claude provider over plain HTTPS (Messages API via urllib"), `:32` `CLAUDE_URL = "https://api.anthropic.com/v1/messages"`, `:84` `x-api-key: ANTHROPIC_API_KEY`. Claude Code applies only to the development agents. |
| C119 | Claude "all 40 cohort events (USD 2.27)" | REPORTED-NOT-VERIFIABLE | `forecast_run.json` is not committed (only NOTES:40). The only committed agent cost is the sealed-run aggregate, `SC.forecast.counts.AGENT.cost_usd = 2.837054` for 80 AGENT forecasts, which is not split per model. |
| C120 | Claude "both prospective forecasts (USD 0.11)" | VERIFIED | Sealed `cost_usd`: 0.044208 + 0.067096 = 0.111304. |
| C121 | Claude Code as "the coding, review and QA agents that built the repository" | REPORTED-NOT-VERIFIABLE | No committed record (such as agent logs) to inspect. |
| C122 | Gemini "on all 40 cohort events" | REPORTED-NOT-VERIFIABLE | `move_forecasts.parquet` is not committed. `R/frozen_hashes.txt` "gemini-3.8-flash ... rows=40" is a copy from the uncommitted run log. |
| C123 | Gemini "both prospective forecasts" | VERIFIED | `AVGO-2026Q4__AGENT_gemini-3.8-flash.json` and `COST-2027Q1__AGENT_gemini-3.8-flash.json`, both status OK. |
| C124 | "16 on the free tier, 24 after billing was enabled" | REPORTED-NOT-VERIFIABLE | Only NOTES:39, 80. No committed run records or billing evidence. |
| C125 | "same frozen prompt and evidence as Claude" | **WRONG** (as written for this row) | The prompt is the same (C82). For the prospective forecasts in this row, the evidence differed: You.com results were re-queried and the baseline record was re-issued (C83, and SUBMISSION.md's own lines 78-80). For the 40 cohort events, same evidence is only reported (NOTES:50-51). |
| C126 | You.com "for the two prospective forecasts only (off for historical events by design)" | VERIFIED | `R/run.json` `sponsors.youcom.enabled_historical = false`. The sealed AGENT records carry `YOUCOM_RESPONSE_SHA256` flags. |
| C127 | MongoDB "not used in the official run (SQLite)" | VERIFIED | `R/run.json` decision_store `sqlite`, and mongodb `active: false, enabled: false`. |
| C128 | "qualification passed against a live Atlas cluster" | VERIFIED | `results/mongo_qualification.txt`: 3 PINGs PASS, refusals are AtlasError, "RESULT: PASS". |
| C129 | "journals identical to SQLite" | VERIFIED | Q37-REPLAY PASS (`WF-0=95879c8b9ed0 ...`). `desk/state/mongo_check.py:11-12` compares memory, SQLite and Mongo journal hashes, stored events and folded states. This is the fixture journals, not the official-run journal. |
| C130 | "decision user refused reading outcomes" | VERIFIED | Q37-AUTHZ PASS: "not allowed to do action [find] on [desk_outcome.labels]". `mongo_check.py:14` ("desk_decision_rw reading desk_outcome.labels is refused"), `:370-373`. |
| C131 | "viewer refused writing" | VERIFIED | Q46-INSERT PASS: "[insert] on [desk_public...]" refused. `mongo_check.py:15`. |
| C132 | "Vector Search pre-filtered by availability time" | VERIFIED | Q45 PASS: "earlier chunk only; unfiltered search saw 2; mutant check: index evidence_vs lacks filter field 'available_at_ns'". |
| C133 | "change stream to a read-only viewer" | VERIFIED | Q46-STREAM PASS: "3 journal events streamed to the viewer". `mongo_check.py:16` defines it as a P1, WARN-only check. |
| C134 | Databento "cbbo-1m, definitions ... every option quote, fill and exit" | VERIFIED | `config/hack.yaml` `databento {dataset: OPRA.PILLAR, quotes_schema: cbbo-1m, defs_schema: definition}`. |
| C135 | "raw rows never committed or exported" | VERIFIED | `git ls-files` finds 0 tracked `.parquet`/`.dbn`/`.zst` files. The export is DERIVED_FROM_LICENSED_OPRA_NO_RAW_QUOTES. |
| C136 | SEC EDGAR, Yahoo, Finnhub, EarningsWatcher (CC BY 4.0) | VERIFIED | `desk/forecast/data.py:9` ("EarningsWatcher ... (CC BY 4.0)"). Finnhub appears in `desk/research/config.py` and `desk/forecast/tools.py`; EDGAR and Yahoo in `desk/forecast/data.py` and `tools.py`. |
| C137 | Python 3.12, uv, pandas, PyArrow, exchange-calendars, SQLite, import-linter, pytest, GitHub Actions, headless Chrome, ffmpeg | VERIFIED (core) | `pyproject.toml:5` `requires-python = ">=3.12,<3.14"`, `:9-11` pandas/pyarrow/exchange-calendars, `:20` pytest/import-linter. `.github/workflows/ci.yml`. The mp4 exists. Chrome and ffmpeg use in the site build was not traced. |
| C138 | "Timing is INFERRED for every event" | VERIFIED | See C27. |
| C139 | "four prior releases in the same session plus EDGAR/Yahoo agreement" | VERIFIED (rule) | `config/hack.yaml` `inferred_timing.min_prior_same_class: 4`. The EDGAR/Yahoo agreement step was not traced in code. |
| C140 | "CONFIRMED-only funnel is empty" | VERIFIED | `SC.funnel.*.confirmed_only.counts`: all stages after `schedule_recovered` are 0. |
| C141 | "INFERRED is the primary analysis" | VERIFIED | `config/hack.yaml` `evaluation.primary_timing_classes: [CONFIRMED, INFERRED]`; `SC.primary_timing_classes` is the same. This conflicts with the frozen TDD 18.9 ("Add INFERRED rows (the primary analysis excludes them)", `:1471`) and the 18.10 template. The `timing_add_inferred` stress variant was not run. See the edits below. |
| C142 | "11 test events per policy, and 0 closed positions in the compared model arms" | VERIFIED | event_count 11. H3: closed "0/0". |
| C143 | "multiplier ... 100 when the option root equals the ticker. Adjusted contracts are excluded" | VERIFIED | `desk/lake/convert.py:11` ("multiplier=100 with multiplier_source='occ_standard_root' ONLY when the OCC root equals the underlying"), `:90`. |
| C144 | "Carry-forward ... provisional until a cbbo-1s comparison" | VERIFIED | `desk/lake/carryforward.py:3-4` and `:97`: "cbbo-1s comparison (plan 6.4): NOT RUN". |
| C145 | "Research ran deterministically ... research cost is USD 0" | VERIFIED | `SC.research.{RUNUP,THROUGH}.research_cost_usd = "0"`; `R/run.json provider_costs_usd = {}`. |
| C146 | "Model and prompt hashes are null in the test seal" | VERIFIED | `R/manifest_seal.json hashes.model = null`, `hashes.prompt = null`. |
| C147 | frozen bundle and prompt hashes "recorded separately in ... frozen_hashes.txt" | VERIFIED | The file exists and lists bundle hashes `d6a3840a…` and `9c1754e8…` and prompt hash `13c9c30c…`. That prompt hash matches the recomputation in C82. Its header says it was copied from the run log. |
| C148 | "no-tools leak-canary prompts are designed but not implemented" | VERIFIED | `git grep -n canary -- desk tests` finds nothing. It appears only in TDD `:260`. |
| C149 | "Exit legs are matched by OCC symbol, because OPRA instrument ids change daily" | VERIFIED | `desk/lake/api.py:10` and `:88-90`: `instrument_for_symbol(ticker, raw_symbol, day)` ("ids are per-day"). `desk/lake/gate.py:4-5`. |
| C150 | `uv run pytest` (full suite) | VERIFIED | Ran with a temporary DESK_RUNS_DIR: exit 0, 571 passed, 30 skipped, 0 failed. CI runs the suite as two jobs (`ci.yml:40`, `:52`). |
| C151 | `uv run python -m desk replay --fixtures all --mode fixture` ("to the cent") | VERIFIED | Ran: 4/4 PASS, 0 mismatches. |
| C152 | `scripts/sealed_run.sh` "(needs the local data lake)" | VERIFIED (exists) | Tracked (`git ls-files`). Not run, because the lake is not committed. |

## Recommended edits

### WRONG items (exact replacement text)

- **C17** (line 18-19). Replace "following Milian (2023) and Goyal and Saretto (2009)" with:
  "adapting the difference sort of Milian (2023); the signal is related to the history-minus-implied volatility sort of Goyal and Saretto (2009)."
- **C25** (line 24-25). Replace the verdict list with:
  "an ordered rubric frozen before the test block was opened (first matching rule decides): INCOMPLETE / INCONCLUSIVE / NO ECONOMICALLY MEANINGFUL EDGE / EFFECT ABOVE δ / POSITIVE EFFECT (diagnostic) / otherwise INCONCLUSIVE."
- **C62** (line 58). Replace "(by construction on the event day)" with "(by construction on the hackathon day, Saturday: TDD 8.5)".
- **C84** (line 82). Replace the sentence with:
  "With 11 events per policy, most comparisons are INCONCLUSIVE or INCOMPLETE; the one decisive trading verdict (H2) is negative, and H4 rests on 4 events. No claim of profitability is made."
- **C118** (tools table, Claude row). Replace "Claude (Opus 5.5 via Claude Code)" with "Claude Opus 5.5 (Anthropic Messages API for the forecasts; Claude Code for development)".
- **C125** (tools table, Gemini row). Replace "same frozen prompt and evidence as Claude" with:
  "same frozen prompt as Claude (identical prompt hash); on the 40 cohort events the same cutoff-filtered evidence, as reported by Workstream A; on the prospective forecasts the You.com results and baseline record were re-issued (see above)."

### REPORTED-NOT-VERIFIABLE items (minimal wording changes)

- **C30, C31** (line 31). Change it to: "`desk audit` PASS and an independent recomputation from the fills (G5) match on the official run (reported from the run log; the journal is not committed); both reproduce on the committed fixtures."
- **C61** (line 56). Add: "(per Workstream A; the committed scorecard does not split the AGENT series by model)".
- **C65-C71** (lines 59-70, the 40-event table and the text below it). Add a caption: "Reported by Workstream A from `move_forecasts.parquet` / `desk_lake/forecast/model_comparison.md`; these files are not committed."
- **C73** (line 71). Change "scored after release, never pooled" to "to be scored after release and never pooled".
- **C96** (line 95). No change needed; it is already disclosed as uninspectable.
- **C105** (line 99). No change needed; it is already disclosed as "from the run log; it is not in the committed results".
- **C114** (line 111). Change it to "a cutoff-bound research index over 4,859 dated documents (reported by Workstream A; the index is not committed)".
- **C115** (line 111-112). Change it to "model training on released labels only (per the train-stage log lines in `frozen_hashes.txt`)".
- **C119, C122, C124** (tools table). Append to both LLM rows: "(costs and counts reported by Workstream A from `forecast_run.json` / `move_forecasts.parquet`, not committed)".
- **C121** (tools table, Claude row). Change it to "also used (via Claude Code) as the coding, review and QA agents".

### Optional disclosure (not counted as WRONG)

- **C141**: the frozen TDD 18.9 says the primary analysis excludes INFERRED rows, while the sealed config makes INFERRED primary. Suggested addition to limitation 1: "This departs from TDD 18.9, which planned INFERRED rows as a stress variant; the sealed config (`evaluation.primary_timing_classes`) made them primary because no CONFIRMED rows existed."
- **C47**: add "(through-release)" after "one fill (WMT-2027Q2)".

## Addendum (integrator, 14:12 ET): items re-verified after this ledger was written

| Ledger IDs | Now | Evidence |
|---|---|---|
| C65–C71, C122 | VERIFIED | `results/forecast_cohort/forecasts.csv` (120 rows: baseline, Claude, Gemini × 40 events) + `realized_moves.csv`, committed by Workstream A. Recomputed independently with `desk.evaluation.wis.wis` and `desk.evaluation.bootstrap.cluster_bootstrap_ci` (2,000 resamples, seed 20261205, 80%, clusters = release dates): mean WIS 0.0320 / 0.0299 / 0.0302; median AE 0.0440 / 0.0398 / 0.0405; coverage 50% 0.47 / 0.38 / 0.40, 80% 0.80 / 0.68 / 0.72; paired Claude−baseline −0.00214 [−0.00394, −0.00032], Gemini−baseline −0.00176 [−0.00289, −0.00063], Claude−Gemini −0.00038 [−0.00132, +0.00059]; n = 40, 25 clusters. Exact match with the submission. |
| C105 | VERIFIED (reproduced) | `results/historical-test-20261205T175452Z/reproducibility.txt`: a second replay of the sealed test block reproduced journal `3082a1c7d446ebe2db6a693a1fb1b92249e6d63e8118c4e90b9ac8ef0217e4b0` (run on the data machine by Workstream A). |
| C96 | VERIFIED (process) | `results/sponsor_coder_archil.txt`: hidden oracle (17 files) on Archil disk `financehack-oracle`, downloaded with 0 sha256 mismatches and scored 8/8 in the Coder workspace. Scenario contents remain outside the repo by design. |
| C124 | Still REPORTED | The free-tier / billed split (16 / 24) is not recorded per row; the submission now attributes it to Workstream A. |
| All 6 WRONG items | FIXED | Replacement text applied to SUBMISSION.md (Milian adaptation wording, rubric order, H5 day, verdict summary, Claude API vs Claude Code, Gemini "same prompt" only). |
