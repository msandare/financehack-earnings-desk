# Workstream A notes (input for SUBMISSION.md)

Written for Mike's SUBMISSION.md and site copy. Every number below was read from a file named next to it. Language
follows TDD 19.5: historical results are historical simulation, verdicts are rubric categories, and sample sizes are
stated. Official run: `historical-test-20261205T175452Z` (committed under `results/historical-test-20261205T175452Z/`).

## 1. What Workstream A built (A1–A6)

| Ticket | Module | What it does |
|---|---|---|
| A1 calendar | `desk/providers/events` | 202 events (6 issuers 2024–Nov 2026, 35-event Oct–Nov 2026 forecast cohort, 2 prospective). Release session from EDGAR 8-K item 2.02 acceptance plus Yahoo dates, AMC/BMO class, decision session S, exit session N and S−3 from `exchange-calendars`. Timing class is INFERRED (173) or UNCONFIRMED (29); no event is CONFIRMED (see 5). `calendar check` passes 22 boundary cases (16:00:00 exactly, 15:59:59, weekends, Thanksgiving, early closes, MLK, Good Friday, the DST week). |
| A2 market data and lake | `desk/lake` | Databento OPRA `definition` + `cbbo-1m` DBN files converted to Parquet partitions; `lake verify` checks 5,631 + 5 sha256 entries (all PASS in the official run). `QuoteFrameSource.leg_quote` applies the 6.4 carry-forward and the zero-bid rule. Exit legs are re-mapped by OCC symbol because OPRA instrument ids change daily. `python -m desk.lake gate-nxpi` traces one real event (NXPI-2025Q3) end to end: notice proxy, decision-time spot, definitions, 7.1 straddle selection at 15:45 ET, pre-release frames, exit frame after 10:00 ET on N, and the realized move. It printed GATE PASS today. |
| A3 research | `desk/research` | Cutoff-bound AsOf tools over 4,859 dated documents (4,276 Finnhub news items, 336 8-Ks, 124 8-K exhibits, 120 earnings releases, 3 monthly sales releases). 330 research jobs (event × policy) made 4,074 tool calls; **0 tool calls returned a document with `available_at` after the job's cutoff** (`tool_calls.parquet`, `max_available_at` vs `cutoff`). 167 claims carry a verbatim span and character offsets. Feature G1 was observed for 140 of 330 jobs (86 source unavailable, 54 unknown, 50 no match). |
| A4 models | `desk/models` | Trained only on released Train labels (strictly before 2026-01-22 20:45 UTC), then frozen. PRICE_ONLY uses a 10% trimmed mean of exit-bid ratios. CHALLENGER uses historical-to-implied move-ratio bins, with τ = 0.802 (through-release) and 0.762 (run-up). The PREMIUM_ONLY comparator and the RESEARCH G1 adjustment are also trained. Frozen bundle hashes: THROUGH `9c1754e8cca7f0262962cbd1e4f94cd8256b28300b328bef7b6f430aa796b3ca`, RUNUP `d6a3840a2c6c4fd4cbc574c4f1013fc353f780ab16c4cb30ebec2536e16b4de1` (from `desk_runs_official.log`, G3). |
| A5 policies | `desk/policy` | Contract selection (7.1), eligibility, V and L per arm, and a proposed quantity from `desk.contracts.money`. The governor in Workstream B re-sizes the order with real cash. Plans cover all five arms × both policies. |
| A6 forecasts | `desk/forecast` | A shared manifest of 40 Oct–Nov 2026 events (35 cohort + 5 execution events, all 40 with quotes, manifest sha256 `6c84a6f8…afef`). It produces the HIST_BASELINE quantile forecast, agent move forecasts from Claude Opus 5.5 and Gemini 3.8 Flash through AsOf tools, WIS scoring with an event-cluster bootstrap, shadow selection inputs, and sealed prospective forecasts. |

**Who decides at runtime.** In the official run, research extraction used the deterministic extractor
(`extractor = deterministic-v1`, `llm = null` on all 330 jobs, research cost USD 0). The LLM path
(`desk/research/llm.py`, default model `claude-opus-5-5`) exists but did not produce the claims used in the sealed
run. LLMs act at runtime only as **move forecasters** (A6). No LLM sets a size or a limit price in a funded account.

## 2. Data sources and caveats

| Source | Used for | Caveat |
|---|---|---|
| Databento OPRA.PILLAR `cbbo-1m` + `definition` (team-purchased, not a sponsor) | Every option quote, fill and exit. Covers 572 files for 6 issuers × 71 releases plus 140 cohort files | Licensed. Raw rows are never committed or exported. Public exports carry `rights_class = DERIVED_FROM_LICENSED_OPRA_NO_RAW_QUOTES`. Databento marks 2025-10-22 as degraded (affects TXN-2025Q3 exit and NXPI-2025Q3 S−3; flagged, not dropped). Definitions carry a placeholder multiplier, so 100 is inferred when the option root equals the ticker (`multiplier_source = occ_standard_root`); adjusted roots are excluded |
| SEC EDGAR 8-K (item 2.02 calendar, full filings + exhibits) | Release timing and research documents | Acceptance time is an upper bound on the release instant. NXPI files the next morning (about 06:00 ET), so EDGAR alone would misclassify it |
| Yahoo Finance | Earnings dates and daily closes (realized move m) | Times are unreliable and one date was wrong (COST "2024-06-06" is really 2024-05-30). Used only where it agrees with EDGAR (70 of 71) |
| Finnhub company news | Dated news for research and forecasts | Files contain post-release articles. Only articles published before the cutoff are admitted. The free plan covers one year, so WMT 2025-11-20 and ADI 2025-11-25 have no news |
| EarningsWatcher (CC BY 4.0, commit 18f4a1b) | Implied-versus-actual cross-check, cohort universe | `beat_implied` uses the peak move, so the desk recomputes it from `close_move_pct`. Attribution is required in exports |
| DoltHub daily EOD option chains | Backup and cross-check only | Tuesdays and Thursdays are missing in 2024. Never imputed, and never used for a fill |
| You.com Search API | Live news for the two prospective forecasts only | Off for historical events by design, because a search index would leak the future |

## 3. Sponsor services and LLMs, as actually used

| Service | Status in this submission | Evidence |
|---|---|---|
| **Google Gemini 3.8 Flash** (Interactions API, `POST /v1beta/interactions`) | Move-forecast agent on all 40 shared-manifest events (16 on the free tier, the remaining 24 after billing was enabled; same prompt and evidence as Claude) | `desk/forecast/gemini.py`; 40 rows with `model_id = gemini-3.8-flash` in `move_forecasts.parquet`, USD 0.59 in total. No Gemini prospective seal (see section 5) |
| **Claude Opus 5.5** | Move-forecast agent on all 40 events (USD 2.27, 40 calls, 0 errors) and on both prospective forecasts. Also the coding, review and QA agents that built the repository (Claude Code) | `forecast_run.json`; `desk/forecast/claude.py` |
| **You.com** | Live news for the prospective AVGO and COST forecasts. Each sealed record cites `web:` evidence ids and carries `YOUCOM_RESPONSE_SHA256=…@<timestamp>` flags | `desk/forecast/sealed/*AGENT_claude-opus-5-5.json`. The run card shows You.com inactive for the historical run, as designed |
| **MongoDB Atlas** | Built but **not active in the official run**. The repository contains a document store and journal adapter (`desk/state/mongo_store.py`) behind the same contract tests as SQLite, a point-in-time Vector Search evidence index (`evidence_index.py`; `$vectorSearch` pre-filter on `available_at_ns` plus a post-filter and a Python re-check), a change-stream follower, and a Q37/Q45/Q46 qualification runner (`python -m desk.state.mongo_check`) | `run.json`: `mongodb.enabled = false`, decision store `sqlite`. I did not see a live Atlas qualification result, so claim "adapter and qualification tests in the repository", not "ran on Atlas" |
| Archil, Coder, Monk, Cognee | Not used (all `enabled = false` in the run card) | `run.json` |

## 4. Move-forecast results

### 4a. 40-event shared manifest (Oct–Nov 2026, all after the stated model cutoffs)

Source: `desk_lake/forecast/model_comparison.md` (regenerated 13:15 ET from `move_forecasts.parquet`, 120 rows:
40 HIST_BASELINE, 40 `claude-opus-5-5`, 40 `gemini-3.8-flash`). Both agent models received the same frozen prompt and
the same pre-assembled, cutoff-filtered evidence (identical `prompt_hash` `sha256:13c9c30c…`), so the model is the only
difference. WIS is the weighted interval score (K = 2, 50% and 80% intervals plus the median); lower is better.

| Model | n | Mean WIS | Median AE (Q0.5) | 50% coverage | 80% coverage | Brier (p_exceed) |
|---|---|---|---|---|---|---|
| HIST_BASELINE | 40 | 0.0320 | 0.0440 | 0.47 | 0.80 | 0.240 (n = 39) |
| Claude Opus 5.5 | 40 | 0.0299 | 0.0398 | 0.38 | 0.68 | 0.210 (n = 39) |
| Gemini 3.8 Flash | 40 | 0.0302 | 0.0405 | 0.40 | 0.72 | 0.219 (n = 39) |

Paired WIS differences (a − b; negative means a is better). Event-cluster bootstrap by release date, 2,000 resamples,
seed 20261205, 80% interval:

| a | b | Events | Clusters | Mean difference | 80% interval | H4-style reading |
|---|---|---|---|---|---|---|
| Claude Opus 5.5 | HIST_BASELINE | 40 | 25 | −0.00214 | [−0.00394, −0.00032] | evidence (upper bound below 0) |
| Gemini 3.8 Flash | HIST_BASELINE | 40 | 25 | −0.00176 | [−0.00289, −0.00063] | evidence (upper bound below 0) |
| Claude Opus 5.5 | Gemini 3.8 Flash | 40 | 25 | −0.00038 | [−0.00132, +0.00059] | no difference detected (interval spans 0) |

How to read it:
- Both agents beat the baseline by about 6% of its WIS (0.0299 and 0.0302 against 0.0320), and the paired intervals
  are below zero for both. Claude and Gemini are indistinguishable from each other on these 40 events.
- Both agents are overconfident: their 80% intervals held the realized move on 68% (Claude) and 72% (Gemini) of
  events, against the nominal 80%; 50% intervals held it on 38% and 40%. The baseline held it on exactly 80% and 47%.
  The WIS gain comes from better medians (median AE 0.040 against 0.044), not from calibration.
- For scale, the option-implied move IM_f has a median absolute error of 0.0515 as a point forecast of the move
  (it is a different estimand: an expected absolute move, not a median).
- 40 events from 25 release dates is a small sample, and the two agent-vs-baseline comparisons share the same
  events and baseline, so they are not independent confirmations. "Evidence" here means only that the upper bound of
  the paired interval is below zero (TDD 18.8, H4 rule).
- Gemini's first 16 forecasts (earliest events, free tier) were replayed from cache unchanged; the other 24 ran
  after billing was enabled, with the same prompt and evidence. Spend: Claude USD 2.33, Gemini USD 0.59.

### 4b. Sealed scorecard H4 (official run, test-block events only)

From `results/.../scorecard.json`: **n = 4** events (ADI-2026Q4, TGT-2026Q3, TXN-2026Q3, WMT-2027Q3). The agent's
mean WIS is 0.04123 against 0.04530 for the baseline. The paired difference is −0.00407 with 80% interval
[−0.00664, −0.00158], verdict **EVIDENCE** under the H4 rule. Always quote it as "on 4 events".
Caveat: the scorecard's AGENT series mixes models. The TXN-2026Q3 row is Gemini (Q0.5 = 0.058) and the other three
are Claude, because the evaluator took one AGENT row per event after A6 began writing one row per model. The
per-model 40-event table in 4a is the cleaner comparison.

**H5: NOT PROMOTED** by construction on Saturday. Criterion 1 needs at least 30 answered events inside a sealed
run, and criterion 4 needs 10 prospective events. The scorecard reports no shadow selection accounts for this run.
`forecast_run.json` records gating counts (ALWAYS_BUY_SHARED 39, HIST_GATED 20, AGENT_GATED 27) but no ROI.

### 4c. LLM knowledge-leak canary (TDD 9 item 4)

`python -m desk.forecast canary` (code `desk/forecast/canary.py`, output `results/forecast_cohort/canary.{md,json,csv}`)
asks each forecasting model, with no documents and no tools, what the stock did after a given earnings release.
The verdict rule was fixed before the calls: LEAK_SUSPECTED if the test-set direction hit rate has one-sided
binomial p < 0.05, or if there are 3 or more specific-recall hits (claims memory, direction correct, |guess -
realized| < 1.5pp). The 12-event pre-cutoff control (2024-01..2025-06, largest big-name moves) shows the canary
works. Claude recalled 12/12 control moves to within 1.5pp and Gemini 10/12. On the 40 test events both models
answered `unknown` every time, claimed memory 0/40 times and had 0 recall hits. Their best-guess |move| MAE was
worse than the issuer historical median (Claude 5.95pp, Gemini 6.57pp, median 4.57pp). Verdict: NO_LEAK_DETECTED
for both. A negative canary cannot prove absence of knowledge, and the cutoffs are vendor statements. Spend: Claude
USD 0.23, Gemini USD 0.05.

## 5. Prospective sealed forecasts (forecast-only, scored after release, never pooled)

`desk/forecast/sealed/HASHES.txt` is identical to `desk_lake/forecast/prospective/HASHES.txt`, and every file's
sha256 was re-checked. The files were committed in `5a1adb7` (agent seals, 17:57 UTC) and `73f3f24` (baseline re-seal,
17:08 UTC), both pushed to GitHub on Dec 5, 2026.

| Event | Release | Source | Q0.10 | Q0.50 | Q0.90 | sha256 |
|---|---|---|---|---|---|---|
| AVGO-2026Q4 | Wed Dec 9, 2026, after close | AGENT claude-opus-5-5 (You.com news) | 2.0% | 7.5% | 17.0% | `5066fcbe9134afe0b73ad3c7bfcf0089ecc54287874810e414b5539851ac0b71` |
| AVGO-2026Q4 | | HIST_BASELINE-v1 | 1.5% | 8.4% | 22.3% | `31a0e87ce335a4f9f84240e12ac647fcd059b634059d2392259a770c52d61950` |
| COST-2027Q1 | Thu Dec 10, 2026, after close | AGENT claude-opus-5-5 (You.com news + EDGAR) | 0.45% | 2.3% | 6.0% | `7ca7a6515bcfb9550e3e1b7c6c9d4dd95f29c3af33e09efa6c1391636045a867` |
| COST-2027Q1 | | HIST_BASELINE-v1 | 0.48% | 2.66% | 7.06% | `58dbcaf4e81b393eb3bbab55fe13ce60ab163737e6149dcc140d4b5ad88fa388` |

The quantiles are of the absolute reaction move m = |close(N)/close(S) − 1|. Agent records were issued at
2026-12-05 17:55:53 UTC and baselines at 16:47:15 UTC. The legacy baseline seals `AVGO-2026-12-09__HIST_BASELINE.json`
(`bbd9e5c5…`) and `COST-2026-12-10__HIST_BASELINE.json` (`1ea0b5c9…`) are the same forecasts under the earlier event
ids. The relabelled records point to them with `relabel_of`. Each forecast's horizon (99.7 h and 123.7 h for the
baselines) is recorded. Neither has an IM_f, because no live quotes were captured.

Gemini prospective seals (`*__AGENT_gemini-3.8-flash.json`, issued 2026-12-05 18:16:42 UTC):

| Event | Source | Q0.10 | Q0.50 | Q0.90 | sha256 |
|---|---|---|---|---|---|
| AVGO-2026Q4 | AGENT gemini-3.8-flash (You.com news, re-queried) | 1.8% | 8.7% | 21.5% | `1d41c568290eaabe4af26d5611ccc9b6359f94d29c9f80b3790e374cb1d14792` |
| COST-2027Q1 | AGENT gemini-3.8-flash (You.com news, re-queried) | 0.35% | 2.25% | 6.3% | `82d14e6c9ef509306fa479562d8b8a78ce80d4f1d08aa78d3717d419d6315dfc` |

Caveat: the Gemini and Claude prospective forecasts did **not** see identical web evidence. The Claude seals' You.com
response bodies were not persisted (only query, retrieval time and response sha256), so for Gemini the same two
queries per event were re-sent about 21 minutes later (18:16 vs 17:55 UTC). Each Gemini record carries
`YOUCOM_REQUERIED`, its own `YOUCOM_RESPONSE_SHA256=…@<time>` flags and the Claude retrievals as
`YOUCOM_PRIOR_RESPONSE_SHA256=…@<time>`; the response hashes differ. The full parsed results of the re-query are now
stored with the forecast cache (`youcom.py` persists them). All other evidence (EDGAR, news, prices, past moves,
baseline) is the same cutoff-filtered bundle and prompt (`prompt_hash` identical).

## 6. Official-run numbers Workstream A can vouch for (from the sealed scorecard)

These numbers cover 11 test-block releases (S from 2026-07-22 to 2026-11-23, 6 issuers, 10 release-date clusters),
all with INFERRED timing.
- Funnel, through-release: 11 → 9 with a standard definition and expiry (2 NXPI events have NO_EXPIRY) → 9 within
  the spread limit, affordable and model-supported. Run-up: 11 → 9 → **5** after the spread filter (4 EXCESS_SPREAD).
- PRICE_ONLY, CHALLENGER and RESEARCH decided BUY on all 9 through-release (and 5 run-up) eligible events. The ask
  stayed above the limit L in every frame of the two-minute entry window on all of them except one RESEARCH order
  (WMT-2027Q2), so PRICE_ONLY and CHALLENGER filled **0** packages in both policies.
- Pass quality (diagnostic): had those 9 through-release BUYs been filled at the t0 ask, the mean counterfactual
  package return to the exit bid would have been −16.0%. For the 5 run-up BUYs it would have been −7.5%.
- ALWAYS_BUY control: through-release realized −USD 5,657.60 on 7 closed positions, 1 of 7 positive, plus 1 open
  (ADI-2026Q4: `EXIT_UNRESOLVED | ZERO_BID_LEG`, cost basis USD 2,811.40). Run-up realized −USD 1,173.80 on 5
  closed, 0 of 5 positive.
- Verdicts: **H2 NO ECONOMICALLY MEANINGFUL EDGE (after the A9 ending-NAV fix; earlier INCOMPLETE)** (a required mark is missing; event-level diagnostic −3.52 to −1.25 pp, n = 11 events,
  10 clusters). **H3 INCONCLUSIVE** (0 closed positions in either arm). Secondary exit-value MAE: challenger USD 5.92
  per share vs price-only USD 5.63 (n = 18). The PREMIUM_ONLY comparator was unavailable, so the history signal is not
  credited. **H4 EVIDENCE on 4 events. H5 NOT PROMOTED.** Research diagnostics are INCONCLUSIVE in both policies.
- RESEARCH through-release made +USD 2,575.20 (+5.15% economic ROI) from **one** fill (WMT-2027Q2, 6 packages).
  The stress set removes it: with the largest winner removed it is 0, and with spreads widened 25% or 50% there are
  0 closed positions. INCONCLUSIVE (1 closed position).
- Reliability: 0 duplicate fills, 0 ¢ balance difference, 0 clock leaks, 0 invariant failures. `desk audit` PASS.
  G5 independent recompute MATCH. Fixtures WF-0 and GF-1..3 PASS with 0 mismatches.
- Seal SEALED_OK: test events sha256 `ab5b9540a49399a27472ceec082dca951177a10ff11209570d6bfdaef4143845`, seal
  sha256 `0acfb58cf0fff913c9f7a45c278823b5d519e7a6aea000cd4b169b0f2ff97e1a`, code `4ec829d`, config `fe3c68f2…defa`,
  data manifest `dd9ee0d8…2bd0`. Journal hash `3082a1c7d446`. The run had 22 opportunities, 110 decision rows and
  28 fills.

## 7. Limitations to state

1. **Timing is INFERRED for every event.** No dated advance notices were collected. INFERRED (four prior releases
   in the same session plus EDGAR/Yahoo agreement) is the primary analysis, and the CONFIRMED-only funnel is empty.
2. **The sample is small.** There are 11 test events per policy, 0 closed positions for the compared model arms, 4
   events in the sealed H4, and 40 (25 clusters) in the forecast cohort. INCONCLUSIVE and INCOMPLETE are the honest
   outcomes.
3. **Carry-forward is provisional.** `lake carryforward-check` passes its internal checks, but the adapter status
   stays PROVISIONAL until a cbbo-1s symbol-day confirms carried-forward values.
4. **The multiplier is inferred** (100 when the option root equals the ticker). Adjusted contracts are excluded.
5. **The Gemini free-tier quota** left Gemini forecasts on only 16 of 40 events.
6. **The sealed scorecard's H4 AGENT series mixes Gemini (1 event) and Claude (3 events)** (see 4b).
7. **Model and prompt hashes are null in the test seal** (`manifest_seal.json`: `"model": null, "prompt": null`),
   and `model_artifact_ids` is empty in the run card. The frozen bundle hashes exist only in the run log (section 1,
   A4).
8. **Research ran deterministically** (no LLM claims in the sealed run). The claim-accuracy table is unavailable
   (`extraction_eval.csv` absent), and research cost is recorded as USD 0.
9. **Leak canaries (TDD 4.4 no-tools canary prompts) are designed but not implemented.** Contamination is handled by
   the model cutoff rule (all forecast rows flagged `contamination = NONE`, every event after June 2026). The
   point-in-time evidence is the AsOf cutoff tests (`tests/research/test_cutoff.py`, Q07), the 0 post-cutoff tool
   results above, and the audit's 0 clock leaks.
10. **The isolation is a software boundary**: a separate outcome SQLite file, `DESK_OUTCOME_DB` set only in
    evaluator steps, and import-linter contracts (a)–(e). It is not an access-control guarantee. The MongoDB
    credential boundary is built but was not active.

## 8. Things I noticed that Workstream B may want to fix or word around

- The scorecard funnel's first stage prints `expected_releases 106`, but the test block has 11 releases (the G5
  recompute prints 11). The conclusion sentence "Across 106 expected releases … 0 had confirmed timing … 68 had
  priced exits" is therefore confusing. Quote 11.
- The site's funnel caption says "primary (confirmed timing)" (`site/build_site.py`, `results_from_scorecard`), but
  the primary analysis is CONFIRMED + INFERRED and every row is INFERRED.
- `site/content.yaml` lists "Alpaca, daily bars" under tools. DATA.md says there is no Alpaca key, and daily closes
  come from Yahoo. The same file has no Gemini entry and lists You.com as "designed", although You.com was used for
  the prospective seals.
- The root `SUBMISSION.md` draft says "27 adversarial scenarios, 30% hidden". `tests/adversarial/scenarios/` holds
  19 files, which is consistent with 8 hidden, but the hidden part cannot be checked from the repository.
- Running `python -m desk replay --fixtures all` with `DESK_RUNS_DIR` pointed at the official runs directory
  rewrites its `LAST` pointer (it happened to me once today; I restored `LAST` to the test run). Use a scratch
  `DESK_RUNS_DIR` for demos.
- The official run's inspector shows "not available" for *Forecast intervals*, the per-event move forecasts and the
  *Sealed hashes* card (`move_forecasts.parquet` is not in the run directory; `run.json` has empty `sealed_hashes`).
  It also prints realized fill and exit prices per event, which are OPRA-derived, so check TDD 6.6 before
  publishing screenshots of it.
- `labels build --partition test` rewrote `released_labels.jsonl` to 0 bytes at 17:58 UTC. Training had already
  finished, so the run is unaffected. Commit `4da1f6d` ("release_labels merges … instead of overwriting") appears to
  address this.
