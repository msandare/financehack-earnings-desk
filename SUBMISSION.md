# Autonomous Earnings-Options Desk

**Team:** N00bs4EquitiesOPtions · Mike Sandare, Alex Olive · FinanceHack, December 5, 2026
**Repo:** https://github.com/msandare/financehack-earnings-desk · **Website:** https://msandare.github.io/financehack-earnings-desk/ · **Narrated overview video (2:59):** https://msandare.github.io/financehack-earnings-desk/assets/demo.mp4
**Official run:** `results/historical-test-20261205T175452Z/` · **Walkthrough video:** on the website (75 s) · **Screenshots:** `docs/screens/`

An experiment: can a rudimentary desk of AI agents, built in one day without deep options expertise, find trading
alpha in US equity earnings straddles? The desk trades on a deterministic, point-in-time historical replay and
reports each result as edge, no edge, or not enough evidence.

**Outcome:** the experiment did not find evidence of alpha; the null hypothesis was not rejected for any trading
hypothesis. The forecasting agents were modestly more accurate than a historical baseline on 40 events, but that did
not translate into trades. We treat this as a first iteration to improve (see "Next steps").

## What it does

1. **Plans** every earnings release of six issuers (COST, WMT, TGT, TXN, NXPI, ADI) from 2024 to November 2026,
   placing each decision session before the release whether the issuer reports before the open or after the close.
2. **Forecasts** the stock's reaction move as quantiles with LLM agents (Claude Opus 5.5 and Gemini 3.8 Flash) that
   see only evidence available at the cutoff, and scores them against a historical baseline with the weighted
   interval score (WIS).
3. **Prices** an at-the-money straddle with a price-only model (10% trimmed mean of past exit-bid ratios) and a
   challenger. The challenger compares the issuer's historical earnings moves with the option-implied move,
   adapting the difference sort of Milian (2023); the signal is related to the historical-minus-implied
   volatility sort of Goyal and Saretto (2009).
4. **Trades** five accounts per policy (cash, always-buy, price-only, challenger, research), USD 50,000 each, in two
   timing policies (run-up and through-release). It fills against later minute OPRA quotes, crosses the full
   spread, pays fees, and never fills at the midpoint.
5. **Accounts** for every pass and every cent in an append-only journal. Balances are a fold of the journal.
6. **Judges** itself with an ordered rubric frozen before the test block was opened: INCOMPLETE /
   INCONCLUSIVE (too few closed positions) / NO ECONOMICALLY MEANINGFUL EDGE / EFFECT ABOVE δ / POSITIVE EFFECT
   (diagnostic) / otherwise INCONCLUSIVE, applied in that order.

## Hypotheses we test

Each verdict comes from an ordered rubric frozen before the test block was opened. The rubric compares an 80%
event-cluster bootstrap interval with δ = 0.5 percentage points; there are no significance tests. The "null" is the
no-effect reading each hypothesis must beat.

| ID | Hypothesis (plain language) | Null (no effect) | How it is measured | Verdict |
|---|---|---|---|---|
| H1 | The machinery is trustworthy: the desk runs end to end, point-in-time, and reconciles every cent | At least one balance error, duplicate fill or look-ahead | Golden fixtures to the cent, ledger audit, invariants, independent recompute | **Holds** (0 / 0 / 0 / 0) |
| H2 | Run-up straddles make money: buy an at-the-money straddle 3 sessions before earnings, sell just before the release, after the full spread and fees | Economic ROI ≤ 0 (no edge above δ) | Always-buy run-up account vs cash | **NO ECONOMICALLY MEANINGFUL EDGE** |
| H3 | The history-vs-implied signal picks better trades: straddles held through the release are worth more at exit when past moves are large relative to the implied move | Challenger's incremental ROI over price-only ≤ 0 | Challenger minus price-only, through-release | **INCONCLUSIVE** (neither traded) |
| H4 | AI agents forecast the stock move better than a historical baseline | Agent WIS no better than baseline WIS | Paired weighted interval score, events after the models' cutoffs | **EVIDENCE** |
| H5 | AI forecasts are good enough to trade on (promotion from shadow to a funded input) | The agent adds nothing: no lower exit-value error, no better trade selection | Four promotion criteria (TDD 8.5), including 10+ prospective events | **NOT PROMOTED** |
| Research | Research-driven adjustments and vetoes improve ROI over the challenger, after their cost | Incremental ROI ≤ 0 | Research minus challenger, per policy | **INCONCLUSIVE** |
| H6 | A defined-risk short butterfly held through the release makes money | Economic ROI ≤ 0 | Shadow account | Not tested (deferred) |

## Results (historical simulation; INFERRED timing on all 11 releases per policy; sealed test block, July–November 2026)

- **Mechanics** (the official-run audit and recompute are as reported from the data machine; both reproduce on the
  fixtures in this repo):
  - 0 duplicate fills, 0¢ balance differences, 0 clock leaks, 0 invariant failures.
  - `desk audit` PASS; an independent recomputation from the fills alone matches (G5).
  - The golden fixtures (WF-0, GF-1..3) reproduce to the cent.
- **Funnel:**
  - Through-release: 11 releases; 9 had a standard expiry (2 NXPI events had none, NO_EXPIRY); all 9 were within
    the 8% spread limit, affordable and model-supported.
  - Run-up: 11 releases; 9 had a standard expiry; 5 remained after the spread filter.
- **The models said BUY on every eligible event but never got filled.** The ask stayed above their limit for the
  whole two-minute window, so price-only and challenger filled 0 packages in both policies. Had they bought at the
  t0 ask, the mean package return would have been −16.0% through release and −7.5% in the run-up. Not filling avoided
  those losses (a diagnostic, not a verdict).
- **Always-buy control:**
  - Through release: −USD 5,657.60 realized on 7 closed positions (1 of 7 positive), plus 1 open position
    (ADI-2026Q4, zero bid at exit).
  - Run-up: −USD 1,173.80 on 5 closed positions (0 of 5 positive).
- **Research arm:** +USD 2,575.20 (+5.15% economic ROI) from one fill (WMT-2027Q2). The verdict is INCONCLUSIVE
  (rubric rule 2: only 1 closed position). Removing the largest winner in the stress set takes it to 0.
- **Verdicts:**
  - H2 (run-up always-buy vs cash): **NO ECONOMICALLY MEANINGFUL EDGE**. −2.35 pp of equity; the 80% interval of the
    event-level diagnostic is −3.52 to −1.25 pp, entirely below δ = 0.5 pp (5 closed positions, 10 release-date
    clusters). This verdict uses the post-seal evaluator fix `29f1376` (ROI from the ending NAV; 8 intermediate marks
    were missing on days without lake quotes). At seal time the evaluator returned INCOMPLETE for H2.
  - Through-release always-buy vs cash: **INCOMPLETE** (ADI-2026Q4 is still open with a zero-bid leg, so economic ROI
    is unavailable).
  - H3 (challenger vs price-only): **INCONCLUSIVE**; neither arm closed a position.
  - H4 (agent vs baseline forecasts): **EVIDENCE on 4 sealed test events** (paired WIS −0.0045, 80% interval
    −0.0062 to −0.0028). The sealed agent series mixes models, so the 40-event per-model table below is the
    cleaner comparison.
  - H5: **NOT PROMOTED** (by construction on the hackathon day, TDD 8.5).
    Computed from data with `desk promotion check` (`results/forecast_cohort/promotion/`): criterion 1 is MET for
    both agents on the 40-event cohort. Criterion 4 is MET only in a **pseudo-prospective** reading (16 November
    events, all forecasts issued before release; the cutoff date was chosen after the 40-event results were seen,
    so this is exploratory, not prospective). Criteria 2 (exit-value error) and 3 (agent-selected trades) are not
    evaluable yet, so H5 stays NOT PROMOTED.
- **Move forecasts on the 40-event shared manifest** (Oct–Nov 2026, all after the models' stated cutoff; per-event
  forecasts and realized moves in `results/forecast_cohort/`, recomputed independently with the evaluator's own
  WIS and bootstrap code;
  event-cluster bootstrap, 80% interval):

  | Model | n | Mean WIS | Paired diff vs baseline | Reading |
  |---|---|---|---|---|
  | HIST_BASELINE | 40 | 0.0320 | — | — |
  | Claude Opus 5.5 | 40 | 0.0299 | −0.00214 [−0.00394, −0.00032] | evidence (upper bound < 0) |
  | Gemini 3.8 Flash | 40 | 0.0302 | −0.00176 [−0.00289, −0.00063] | evidence (upper bound < 0) |

  Claude vs Gemini on the same 40 events: −0.00038 [−0.00132, +0.00059], so no difference is detected. Both
  agents' 80% intervals are too narrow (68% and 72% coverage, against 80% for the baseline). 40 events from 25
  release dates is a small sample.
- **Sealed prospective forecasts** (issued Dec 5 before the events; scored after release, never pooled):

  | Event | Median move: baseline / Claude / Gemini | sha256 (baseline / Claude / Gemini) |
  |---|---|---|
  | Broadcom, Dec 9 | 8.4% / 7.5% / 8.7% | `31a0e87c…` / `5066fcbe…` / `1d41c568…` |
  | Costco, Dec 10 | 2.66% / 2.3% / 2.25% | `58dbcaf4…` / `7ca7a651…` / `82d14e6c…` |

  Full hashes are in `desk/forecast/sealed/HASHES.txt`. Gemini's web results were re-queried about 20 minutes
  after Claude's; this is flagged (`YOUCOM_REQUERIED`). The prompt hash was identical; the web results and the
  re-issued baseline record differed.

With 11 events per policy, most comparisons are INCONCLUSIVE or INCOMPLETE; the one decisive trading verdict (H2) is
negative, and the sealed H4 rests on 4 events. No claim of profitability is made.

## Controls on the results

- **Point-in-time:** every source carries the earliest instant it could have been seen. Cutoff tests
  (`tests/research/test_cutoff.py`, Q07) prove that a document available one second after the cutoff is invisible;
  the audit found 0 clock leaks.
- **Outcomes are walled off:** outcomes live in a separate store that only the evaluator process opens, with
  import-linter contracts enforced in CI. In the official run this is a software boundary; a MongoDB credential
  boundary is built and qualified (below).
- **Synthetic golden fixtures:** expected cash, fees and ROI are hand-computed literals written independently of the
  desk code (`fixtures/build_fixtures.py`), and the replay reproduces them to the cent.
- **Independent QA:** a separate QA agent wrote 19 adversarial scenarios that are in the repo. It reports a further
  hidden set (8 scenarios) kept outside the repo on an Archil disk; the Coder evaluator workspace scored it 8/8
  (`results/sponsor_coder_archil.txt`). Its contents cannot be inspected from the repo by design.
  Mutation tests must kill seeded bugs: midpoint fills, a future exit funding an earlier entry, a stale schedule,
  a zero-bid leg treated as sold, and money rounding.
- **Sealed before scoring:** test events sha256 `ab5b9540…4143845`, seal sha256 `0acfb58c…f97e1a`, code `4ec829d`,
  journal hash `3082a1c7d446…`. A second replay of the sealed test block from the same frozen inputs
  reproduced the identical journal hash (`results/historical-test-20261205T175452Z/reproducibility.txt`). Evaluator reporting fixes made
  after the seal changed no decision or journal entry; one of them changed the H2 verdict (see Results).

## Tools we built

- `desk` CLI (`python -m desk …`): calendar, lake, research, train, forecast, replay, audit, labels, evaluate,
  stress, export, UI and MongoDB commands.
- A deterministic replay engine: a chronological per-account event queue, a governor, an all-or-none broker,
  and a journal with fold and invariants.
- An evaluator: labels with their own availability instants, cluster-bootstrap diagnostics, the ordered verdict
  rubric, a stress set, and a public export with no raw quotes and no outcome store.
- Data tooling (Workstream A): an EDGAR and Yahoo release calendar, a Databento OPRA → Parquet lake with checksums
  and carry-forward, a cutoff-bound research index over 4,859 dated documents, model training on released labels
  only, and move-forecast agents.
- A read-only replay inspector, the showcase site (`site/`) with an auto-generated walkthrough video, and QA
  tooling (adversarial scenarios, mutation harness, hidden oracle, G5 recompute).

## Tools and services used

| Tool | How it was used |
|---|---|
| Claude Opus 5.5 (Anthropic Messages API for forecasts; Claude Code for development) | Move-forecast agent on all 40 cohort events (USD 2.27) and both prospective forecasts (USD 0.11); also the coding, review and QA agents that built the repository |
| Google Gemini 3.8 Flash | Move-forecast agent on all 40 cohort events and both prospective forecasts (16 on the free tier, 24 after billing was enabled; as reported by Workstream A; same frozen prompt as Claude; per-event rows in `results/forecast_cohort/forecasts.csv`) |
| You.com Search API | Live news for the two prospective forecasts only (off for historical events by design, to avoid leaking the future) |
| MongoDB Atlas | **Built and qualified, not used in the official run (SQLite).** The qualification passed against a live Atlas cluster: journals identical to SQLite, decision user refused reading outcomes, viewer refused writing, Vector Search pre-filtered by availability time, change stream to a read-only viewer (`results/mongo_qualification.txt`) |
| Coder (hosted hackathon instance) | **Used:** isolated evaluator workspace on Ubuntu; the full suite and golden fixtures pass there, it holds no evaluator credentials (Q41), and it scored the hidden QA set 8/8 from Archil (`results/sponsor_coder_archil.txt`) |
| Archil | **Used:** disk `financehack-oracle` holds the hidden QA oracle outside the repo, sha256-manifested, and is read back into the Coder workspace for scoring (SDK object API; the container has no FUSE for a mount) |
| Databento OPRA (cbbo-1m, definitions) | Every option quote, fill and exit; raw rows never committed or exported |
| SEC EDGAR, Yahoo Finance, Finnhub, EarningsWatcher (CC BY 4.0) | Release timing, daily closes, dated news, implied-move cross-check |
| Python 3.12, uv, pandas, PyArrow, exchange-calendars, SQLite, import-linter, pytest, GitHub Actions, headless Chrome, ffmpeg | Core stack, CI, site and video |

## Limitations

1. **Timing is INFERRED for every event, and INFERRED was made primary.** INFERRED means four prior releases in the
   same session plus EDGAR/Yahoo agreement. No dated advance notices were collected, so the CONFIRMED-only funnel is
   empty. The TDD's frozen design made CONFIRMED primary; promoting INFERRED was a Human A decision on the event day,
   recorded in `config/hack.yaml`.
2. **The sample is small:** 11 test events per policy, and 0 closed positions in the compared model arms.
3. **The multiplier is inferred:** 100 when the option root equals the ticker. Adjusted contracts are excluded.
4. **Carry-forward of minute quotes is provisional** until a cbbo-1s comparison confirms it.
5. **Research ran deterministically** in the sealed run (no LLM-extracted claims), and research cost is USD 0.
6. **Model and prompt hashes are null in the test seal.** The frozen model bundle and forecast prompt hashes are
   recorded separately in `results/historical-test-20261205T175452Z/frozen_hashes.txt`.
7. **The no-tools leak-canary prompts are designed but not implemented.** Contamination is handled by evaluating
   only events after the models' stated cutoffs, plus the cutoff tests above.
8. **Exit legs are matched by OCC symbol,** because OPRA instrument ids change daily.

## Next steps (this is a first iteration)

- More data: extend history to 2013 so the test has hundreds of events instead of 11 per policy.
- Forward evidence: score the sealed Broadcom (Dec 9) and Costco (Dec 10) forecasts; run forward-shadow decisions.
- Broker paper trading (Alpaca or Tradier options paper) to compare simulated and real paper fills.
- Complete H5 criteria 2 and 3 (exit-value error with the agent feature; shadow selection accounts with quotes).
- Pricing: a term-structure estimate of the event move instead of the straddle-to-spot approximation.

## Run it

```
uv sync --all-extras
uv run pytest                                                # full suite
uv run python -m desk replay --fixtures all --mode fixture   # golden fixtures to the cent
scripts/sealed_run.sh                                        # full sealed run (needs the local data lake)
```
