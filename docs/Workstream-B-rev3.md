# Earnings-Options Desk, Workstream B: contracts, state, execution, evaluation, CLI, UI, CI and QA (A0, A7–A13)

Split from the full technical design and implementation plan (v2.1, revision 3, December 5, 2026) for the team that owns tickets A0 and A7–A13.

## How to use this file

- **Owns:** A0 contracts and WF-0 (first kickoff deliverable), A7 journal and state, A8 governor and replay broker, A9 evaluator and sole label producer, A10 CLI and config, A11 read-only inspector, A12 CI, A13 adversarial QA and the hidden oracle (kept outside the repository).
- **Shared with Workstream A (included here):** sections 0, 1, 3, 4, 5, 14, 15, 16, 17 and 22: scope, timing, information boundaries, the section 5.2 contracts, tickets, schedule, commands, the QA test catalog and sponsor integrations.
- **Your sponsor integrations (section 22):** MongoDB Atlas stores, users and Vector Search repository function (A7, A9; USD 100 credits and a USD 1,000 best-use-of-Atlas prize), the oracle Archil disk (A13), the Monk deployment of the inspector (A10, A11), and the hosted Coder instance decision at 11:30 (Human B, A12). Follow the adoption order and stop conditions in section 22.
- **Interfaces Workstream A depends on from you:** WF-0 and the section 5.2 types within 30 minutes of kickoff; contract changes only through A0; labels released by A9 to A4; the MongoDB adapter and `search_evidence`; CI green on main.
- **Interfaces you depend on from Workstream A:** the local or Archil lake and checksum manifest (A2), the event calendar with planned S, N and timing classes (A1), frozen model artifacts and snapshot fields (A4, A5), claims, features and evidence chunks (A3), and move forecasts (A6).
- **Owned directories:** `desk/contracts`, `fixtures/`, `desk/state`, `desk/execution`, `desk/evaluation`, `desk/cli`, `config/`, `ui/`, `.github/`, `tests/acceptance`, `tests/adversarial`.

### Sections in the companion file

Section numbers match the full document, so every cross-reference still resolves. These sections live in the other workstream's file:

- 2. Research basis
- 6. Data integration specifications
- 7. Contract selection, labels and pricing models
- 8. Move-forecast lane, shared manifest and promotion test
- 9. Research agent protocol and evidence
- 13. Adversarial validation of the design

# Part I · Technical design

## 0. Document status and change log

v2.1 keeps the v2.0 unified plan: one autonomous paper desk trading US equity earnings straddles on a deterministic historical replay, plus an independently scored stock-move forecast. It applies ten corrections that change what the desk is allowed to trade, how it prices a trade, and which data exists on Saturday morning. No backtest results are reported anywhere in this document; every numerical default is a declared engineering or experiment parameter.

**How to read it.** Part I (sections 1–13) is the technical design. Part II (sections 14–21) is the implementation plan, test catalog, evaluation runbook and roadmap. Section 21 lists every externally verified claim, its source and what remains unverified. The keywords MUST, SHOULD and MAY carry their usual normative meaning for implementing agents.

**Build decision in one paragraph.** Fund a through-release long-straddle policy on six issuers (COST, WMT, TGT, TXN, NXPI, ADI) that exits the next morning; build a run-up policy that exits before the release in parallel and score it once its notice and quote gates pass. Price each package from a price-only baseline and from a prespecified challenger that compares the option-implied move with the issuer's own historical earnings moves. Run LLM research and move forecasting autonomously before each decision; score them on a shared Oct–Nov 2026 cohort and keep them in shadow until a predeclared promotion test supports them. Execute against later minute quotes, account for every pass and every dollar, and report results as edge, no edge or inconclusive.

### Changes from v2.0

| # | v2.0 | v2.1 | Reason |
| --- | --- | --- | --- |
| 1 | Decision day D = session with an after-close (AMC) release; before-open (BMO) reporters excluded from trading | Decision session S = last full regular session ending before the release instant; AMC and BMO both tradable | ADI, WMT and TGT release before the open; v2.0 left at most COST, TXN and NXPI tradable (section 3) |
| 2 | Call time alone never establishes release time | Adds a flagged INFERRED timing class: post-close call plus a consistent prior release-session history; the primary analysis uses CONFIRMED timing and INFERRED rows appear as a sensitivity | Costco publishes a call time, not a release time; without this COST is never eligible (section 3) |
| 3 | USD 10,000 per account, 20% position cap, one package | USD 50,000 per account, 10% position cap (USD 5,000), equal-premium integer sizing | A COST straddle costs roughly USD 3,500 per package at recent prices, above the v2.0 USD 2,000 cap (section 10) |
| 4 | Through-release funded; run-up optional P1 | Through-release required for submission; run-up built in parallel and scored when its notice and quote gates pass | The cited literature finds positive average straddle returns only in the pre-release window (section 2) |
| 5 | Baseline forecast = median of past exit-bid ratios | Baseline = 10% trimmed mean; median reported as a diagnostic | Straddle returns are right-skewed; a median systematically understates expected value and forces passes (section 7) |
| 6 | Challenger uses an unnamed single feature; research binaries are the only defined features | Challenger feature fixed: historical-to-implied move ratio; research binaries become displayed evidence, not pricing inputs | Both research binaries are nearly constant within issuer and act as issuer identifiers (sections 7 and 9) |
| 7 | Package spread filter ≤ 20% of mid | Funded filter ≤ 8% of mid; labels still collected up to 25% for diagnostics | Crossing a 20% spread costs more than any average return in the cited studies (section 7) |
| 8 | Forecast cohort (Oct–Nov 2026) and execution cohort barely overlap; development cases sit inside the forecast window | One shared manifest: forecast cohort events also receive option quotes; development cases move to 2025 | The v2.0 promotion test had zero paired held-out rows (section 8) |
| 9 | All market-data pulls begin during the competition | Datasets are acquired and checksummed before the event; Saturday code reads local files first | Dataset downloads are permitted before the event; provider access on Saturday becomes a fallback, not the critical path (sections 6 and 15) |
| 10 | Research starts at the decision instant; six comparison accounts including a delayed price-only arm | Research completes before the decision instant; five accounts per window; delayed and placebo arms become P1 diagnostics | Release dates are known days ahead; removing research latency removes a confound and roughly a third of the account plumbing (sections 4 and 18) |

Also corrected: QA test Q16 now permutes only post-decision outcomes; fees default to USD 0.70 per contract per side; “standard expiry” is defined; game-harness citations are removed; the research basis now states the negative results the cited studies report; the verdict scale separates a positive diagnostic effect (lower bound above zero) from an effect above δ (lower bound above δ) (section 18.8).

**What this document does not claim.** It does not claim the desk is profitable. It specifies a system that can trade autonomously, record why it acted or passed, and produce an honest verdict on a sample small enough that “inconclusive” is the expected outcome unless effects are large.

### Revision 2 (December 4, 2026), after colleague review

Revision 2 removes design ambiguities that parallel agents would otherwise resolve inconsistently during the build. It changes no hypothesis; it tightens contracts, boundaries, verdict wording and the release requirement.

| Area | Change | Sections |
| --- | --- | --- |
| Release requirement | One through-release historical replay is the submission requirement; run-up, the forecast cohort, shadow accounts, prospective forecasts and the polished inspector deliver independently | 1, 14, 15, 19 |
| First data gate | One complete development event joined end to end before any expansion; option quotes only where a comparison needs them; denominators printed | 6.2, 8.2 |
| Timing | Planned release session on the decision side, actual release on the evaluator side; exact-close, weekend, holiday and early-close rules; CONFIRMED primary, INFERRED as sensitivity; schedule refresh just before authorization | 3.4, 3.6 |
| Information boundaries | Labels carry their own availability instant; isolation described as a software boundary; hidden oracle outside the repository; sealed hashes for code, config, prompts, models and sources | 4.6, 14 |
| Benchmark legs | 15:30 benchmark legs selected independently of 15:45 execution legs | 8.1 |
| Accounting | Chronological event queue per account with a same-timestamp tie-break; timestamp-based order expiry; limit computed before quantity; one-package reference label separate from modeled proceeds; zero-bid, zero-size legs left open | 7.2, 7.4, 10.4, 10.8 |
| Quotes | Carry-forward limited to a session and definition interval and invalidated across gaps and halts; age field renamed | 5.2, 6.4 |
| Models | Exact trimmed-mean rule; median-split tie rule; premium-only comparator for the shared-denominator effect | 7.3, 7.5 |
| Verdicts | Ordered rules; paired event-level diagnostic named as such; separate always-buy count rule; positive effect distinguished from effect above δ; attribution by component | 18.8, 18.11 |
| Literature | Gao et al. described for their −3 to 0 window only; the ratio described as an adaptation of Milian's difference sort | 2.1 |
| Short butterfly | Collateral explanation corrected; shortfall handling specified | 11.5 |
| Build | Shared wire fixture WF-0 as the first kickoff deliverable; explicit six-agent grouping; single owners for CI, labels and the hidden oracle; grader optional; seeded failures for mechanical claims | 14.4, 14.8, 14.9, 17.5 |

### Revision 3 (December 5, 2026): sponsor integrations

Section 22 adds the six sponsor services (MongoDB Atlas, You.com, Archil, Monk, Cognee, Coder), each behind an existing interface and a feature flag, with qualification tests Q37–Q46. Two are raised to P0-parallel because of event terms: MongoDB Atlas (USD 100 credits and a USD 1,000 best-use prize), which adds a credential boundary between decisions and outcomes and a point-in-time Vector Search evidence index; and Archil (unlimited usage for 24 hours), which holds the shared data lake. No sponsor service is on the submission path in 19.7.

## 1. Objective, scope, non-goals and hypotheses

The objective is positive portfolio economic ROI, and positive incremental ROI versus a deployable price-only baseline, from an autonomous desk that decides, sizes, executes and exits without human input. A complete run that passes on every event, or loses money, is an acceptable engineering result; a mislabeled profitable run is not.

### 1.1 Scope

| Area | In scope for the hackathon build (P0) | Out of scope for P0 |
| --- | --- | --- |
| Instruments | One ATM call plus one ATM put, same strike, expiry and standard 100-share deliverable | Short legs in funded accounts, spreads, adjusted contracts, index options |
| Issuers | COST, WMT, TGT (retail); TXN, NXPI, ADI (semiconductors) | Universe expansion beyond the shared forecast cohort |
| Timing | Through-release (S 15:45 to next session 10:00), required for submission; run-up (S−3 15:45 to S 15:45), built in parallel and scored when its gates pass | Intraday event trading, post-release drift |
| Execution | Deterministic replay against archived minute consolidated BBO; simulated fills only | Broker paper or live orders on Saturday (no US equity options session on Saturdays) |
| Agents at runtime | Research extraction, move forecasting, evidence grading, schedule-revision veto | LLM-chosen position size, LLM-set limit prices in funded accounts |
| Agents at build time | Coding, review, test authoring, fixture generation, adversarial QA, LLM judging | Human-authored golden labels (generated and cross-checked by agents instead) |

### 1.2 Hypotheses under test

Each hypothesis has a predeclared metric and a verdict class from section 18.8. The desk is built so that each can fail visibly.

| ID | Hypothesis | Primary metric | Population |
| --- | --- | --- | --- |
| H1 | The pipeline runs end to end, point-in-time, and reconciles to the cent | Zero unexplained balance differences, duplicate fills and clock leaks across the fixture suite and one real replay | Fixtures plus at least one real event |
| H2 | Run-up straddles on the eligible set earn positive economic ROI after crossing the full spread and paying fees | Economic ROI and mean per-package return of the always-buy run-up account; the price-only run-up account as the deployable variant | Execution manifest, test block |
| H3 | Through-release straddles with a high historical-to-implied move ratio are worth more at exit than those with a low ratio | Difference in mean exit-bid ratio between ratio bins; incremental economic ROI of the challenger account over the price-only account | Execution manifest, test block |
| H4 | Agent move forecasts score better than an empirical historical-quantile baseline | Weighted interval score (WIS) and median absolute error of the p50, paired by event | Shared forecast cohort, post-model-cutoff |
| H5 | Agent forecast information adds to the ratio signal when predicting exit-bid ratios | Rank correlation and shadow-account ROI on paired rows; promotion criteria in section 8.5 | Shared manifest rows with quotes |
| H6 (P1) | A defined-risk short butterfly held through release earns positive economic ROI | Economic ROI of a shadow account with explicit collateral | Execution manifest, test block |

### 1.3 Non-goals

- Real-money execution, margin, early-exercise management or assignment handling.
- Statistical significance claims, annualized Sharpe ratios or any claim that generalizes beyond the tested sample.
- A general-purpose trading framework; interfaces exist to keep agents' work separable, not for reuse.
- A standalone vector database, streaming infrastructure or distributed workers on Saturday. Atlas Vector Search is used only through the AsOf filter (22.3.1).

### 1.4 Success criteria for the event

1. H1 passes (release gate, section 19.7).
2. At least one real historical event is traced from dated disclosure to reconciled ledger entry, including either a fill or a recorded pass reason.
3. Both scorecards (forecast and trading) are emitted from one command, with denominators that reconcile.
4. A verdict from the ordered rubric in 18.8 is reported for each scored hypothesis, with attribution by component (18.11).
5. Sealed prospective forecasts exist for at least one release occurring after the event (section 8.6).

## 3. Universe, event calendar and timing

All six issuers are tradable because the decision session is defined relative to the release instant, not to the calendar date of the release. Three issuers release after the close and three before the open; v2.0's after-close-only rule would have excluded half the universe.

### 3.1 Issuers and verified release sessions

| Issuer | Sector role | Release class | Verified example | Notes |
| --- | --- | --- | --- | --- |
| COST | Retail; monthly sales disclosure | After close (AMC) | [Q1 FY26 results, Dec 11, 2025, 4:15 PM ET](https://seekingalpha.com/pr/20337580); Q1 FY27 call listed for Dec 10, 2026, 2:00 PM PT | Release time is not pre-announced, so COST trades only in the INFERRED timing sensitivity (3.4) unless Costco states a release time. Package cost about USD 3,500 at recent prices (section 10.2). |
| WMT | Retail | Before open (BMO) | [Q3 FY27 release Nov 19, 2026, before the open](https://news.ifyouspent.com/en/news/walmart-earnings-what-to-watch-november-2026) (secondary source citing Walmart's newsroom) | Fiscal year ends January 31. |
| TGT | Retail | BMO | [Nov 18, 2026, before the open](https://www.zacks.com/stock/news/3029984/walmart-target-amazon-nvidia-micron-and-alphabet-are-part-of-zacks-earnings-preview) | Reports one day before WMT in the Nov 2026 cycle. |
| TXN | Semiconductors; first reporter in the peer chain | AMC | [Q3 2026 release Oct 21, 2026, 4:01 PM ET](https://www.earningswhispers.com/epsdetails/TXN/202609) | Call at 3:30 PM Central. |
| NXPI | Semiconductors | AMC | [Q3 2025 release Oct 27, 2025, 4:10 PM ET](https://seekingalpha.com/pr/20280983); [Q3 2026 release Oct 27, 2026](https://mfn.se/all/a/nxp-semiconductors/nxp-semiconductors-reports-third-quarter-2026-results-ac9089e4) | Pre-announces “after the close of normal trading”. |
| ADI | Semiconductors; last reporter in the chain | BMO | [Q4 FY26 release Nov 24, 2026, 7:00 a.m. ET, announced Oct 22, 2026](https://www.analog.com/en/newsroom/press-releases/2026/10-22-2026-adi-report-4q-fy2026-financial-results.html) | Fiscal year ends late October/early November. |

Agents MUST re-verify each event's class from dated issuer material during ingestion (section 6.3). The table is the expected pattern, not an input.

### 3.2 Definitions

- **R** — release instant: the issuer's dissemination time in UTC, taken from the release itself after the fact (evaluator) or from advance notice before it (decision side).
- **Release class** — AMC if R is at or after 16:00 ET on a session date and before the next session's 09:30 ET open; BMO if R falls before 09:30 ET on a session date; INTRADAY otherwise. INTRADAY events are excluded with reason SESSION_UNSUPPORTED.
- **S (decision session)** — the last full regular session whose 16:00 ET close is at or before R. AMC on date d gives S = d. BMO on date d gives S = the previous session.
- **N (reaction session)** — the first regular session whose 09:30 ET open is after R.
- **S−k** — the k-th full regular session before S, counted on the exchange calendar (holidays skipped).

### 3.3 Timing windows

| Policy | Decision instant t0 (ET) | Target exit u (ET) | Holds through release? | Release evidence needed by |
| --- | --- | --- | --- | --- |
| Run-up | 15:45 on S−3 | 15:45 on S | No | t0 on S−3 |
| Through-release | 15:45 on S | 10:00 on N | Yes | t0 on S |

Run-up's exit and through-release's entry share an instant; they are separate accounts and may hold different contracts. Any session in a window that is an early close (for example, the day after Thanksgiving) excludes that policy for the event with SESSION_UNSUPPORTED. Timestamps are persisted in UTC with the exchange-local session date; the calendar comes from an exchange-calendar library whose boundary tests are checked against the [NYSE hours and calendar](https://www.nyse.com/trade/hours-calendars).

### 3.4 Release-time evidence classes

| Class | Rule (evidence MUST be available at or before the policy's t0) | Funded? |
| --- | --- | --- |
| CONFIRMED | An issuer notice states the date and either a clock time or “before the open” / “after the close”. | Yes |
| INFERRED | An issuer notice states the date and a conference-call time that is at or after 16:30 ET (AMC) or at or before 10:00 ET (BMO), and the issuer's four most recent prior releases all fell in the same class, each verified from the release's own timestamp. | Sensitivity only: traded in a separate run, excluded from the primary analysis |
| UNCONFIRMED | Anything else, including a date known only from a third-party calendar. | No (NO_ADVANCE_SCHEDULE) |

The evaluator later compares the class with the realized R. A mismatch is flagged TIMING_MISMATCH; the decision and its realized window are retained, never deleted after the fact.

### 3.5 Event window and partitions

Enumerate releases dated 2024-01-01 through 2026-11-30 from issuer and EDGAR records before any outcome is read. Partition by release date, with every policy window of an event kept in its event's partition:

| Partition | Release dates | Approximate events (6 issuers, before exclusions) | Use |
| --- | --- | --- | --- |
| Train | 2024-01-01 to 2025-12-31 | ~48 | Baselines, bins, development cases |
| Validation | 2026-01-01 to 2026-06-30 | ~12 | Choosing among prespecified variants only |
| Test (sealed) | 2026-07-01 to 2026-11-30 | ~11 | One scoring pass; entirely after the June 2026 knowledge cutoff of the primary model |

Counts assume four releases per issuer per year; Costco contributes one test event (September 2026) because its next release is December 10, 2026.

**Development cases** (adapter connectivity and debugging only, all inside Train): COST Q4 FY2025 (September 2025), TXN Q3 2025 (October 2025), NXPI Q3 2025 (October 27, 2025). v2.0's development cases (September and October 2026) were inside the post-cutoff window and are returned to the test block.

**Prospective events**: Broadcom on [December 9, 2026](https://investors.broadcom.com/news-releases/news-release-details/broadcom-inc-announce-fourth-quarter-and-fiscal-year-2026) (call 5:00 PM ET) and Costco on December 10, 2026 are sealed-forecast targets (section 8.6). Broadcom is outside the trading universe and is forecast-only.

### 3.6 Planned versus actual release, boundary cases and schedule refresh

The replay needs advance evidence to know when the desk could expect a release; the historical release itself only verifies when it happened. The two are stored on different sides of the information boundary.

| Field | Side | Source |
| --- | --- | --- |
| planned_class, planned_S, planned_N, notice_id, notice_available_at | Decision | Advance notices available before t0 (3.4) |
| actual_R, actual_class, actual_N | Evaluator | The release's own timestamp, after the fact |

The replay schedules every policy from the planned fields. If the actual fields disagree, the evaluator flags TIMING_MISMATCH and scores the decision on its realized window; the decision is never removed.

**Boundary rules** (all times ET, regular-session calendar):

| Case | Rule |
| --- | --- |
| R exactly 16:00:00 on a full session | AMC: the 16:00 close is at or before R, so S is that session |
| R exactly 09:30:00 | INTRADAY (BMO requires R strictly before 09:30); excluded |
| R on a weekend or exchange holiday | S = last full session before R; N = first session after R; class recorded as OFF_SESSION and treated like AMC/BMO for windows |
| S is an early-close session (13:00 close) | 15:45 does not exist in that session: SESSION_UNSUPPORTED |
| Any session inside a window is an early close | SESSION_UNSUPPORTED for that policy |
| N is an early-close session | Allowed: the 10:00 exit exists |

**Schedule refresh before authorization.** Research features keep the 09:30 cutoff. Separately, at t0 − 60 s the schedule adapter runs one narrow check with cutoff t0: issuer IR notices and EDGAR 8-K listings for the issuer since the planning notice. A superseding notice (new date, new class, postponement) blocks authorization with VETO_SCHEDULE_REVISED. This check reads only schedule documents and cannot change features. Test Q28 covers an afternoon postponement that invalidates the morning plan.

## 4. Operating modes, clocks and point-in-time availability

Every observation the desk can see is released by a runner-owned clock, and every source carries the earliest instant it could have been seen; nothing a decision worker reads can be later than its decision instant. Outcomes live in a separate store that decision code neither configures nor imports, and every label carries the instant it became observable.

### 4.1 Modes

| Mode ID | Observations | Fills | Allowed conclusions |
| --- | --- | --- | --- |
| FIXTURE | Invented quotes, documents and outcomes | Simulated | Mechanics only |
| HISTORICAL | Archived real observations | Simulated against later archived quotes | Descriptive results for the tested sample |
| FORWARD_SHADOW | Live observations before the outcome exists | None, or simulated from later live quotes | Prospective evidence, reported separately |
| EXTERNAL_PAPER | Live observations | Broker paper fills (post-event extension) | Execution-model calibration |

A run has exactly one mode. A synthetic schedule change creates a new FIXTURE scenario; it never creates a HISTORICAL return.

### 4.2 Decision-side instants per event and policy

| Instant | Default | Meaning |
| --- | --- | --- |
| t_r | 09:30 ET on the policy's decision session | Research starts; the research availability cutoff equals t_r |
| t_f | 15:30 ET on S (through-release only) | Move forecast issued; uses stock observations up to t_f, not the close |
| t0 | 15:45 ET | Decision snapshot frozen; limit computed |
| first fill frame | First complete eligible minute frame strictly after t0 | Earliest simulated fill |
| entry expiry | Valid for minute frames ending in (t0, t0 + 120 s\]; a frame ending exactly at the deadline is eligible; sparse quote records never extend the window; no entries after 15:50 ET | LIMIT_EXPIRED if unfilled |
| u | Policy exit (section 3.3) | First eligible bid frame strictly after u is the exit |

Research MUST complete before t0 − 5 minutes. A late research job is recorded as RESEARCH_LATE and the decision proceeds without research features (the fallback is labeled, never silent). Release dates are known days ahead, so research latency no longer delays the order; this removes v2.0's delayed price-only account and its timing decomposition.

### 4.3 Source versions and availability

Each source version stores source_public_at, first_observed_at, retrieved_at, available_at, timestamp_precision (second, minute, date), content_hash, original_hash and optional supersedes.

- **Forward modes**: available_at = max(stated publication time, first_observed_at).
- **Historical reconstruction**: retrieved_at is today and is never used for availability. available_at comes from an immutable, verifiably dated publication (issuer press release with a time stamp, EDGAR acceptance time, wire time) plus any predeclared delay. Flag these rows `availability_basis = RECONSTRUCTED`.
- **Date-only sources**: available_at = the next regular-session open after the stated date (conservative).
- **Undated, overwritten or unverifiable sources**: unavailable to strict runs.
- **Cache hits** keep the original available_at; a cache cannot move availability earlier.
- A date-only item never establishes the release class of an earnings event (section 3.4 needs its own evidence).

EDGAR acceptance can lag issuer dissemination; when both exist, available_at is the earlier verifiable one, and the basis is recorded.

### 4.4 Model contamination

A language model may know historical outcomes even when retrieval is restricted. Each model_id records its provider-stated training cutoff. Rows whose release date is on or before that cutoff carry `contamination = POSSIBLE`. The primary forecasting model's stated cutoff is the end of June 2026, so the sealed test block (July–November 2026) and the shared forecast cohort (October–November 2026) are the only rows used for H4 and H5 conclusions. A no-tools canary prompt (“what was the reaction to issuer X's release on date Y”) is logged as a diagnostic; failing rows stay in the manifest and are reported, never silently dropped.

### 4.5 Outcome isolation

- Decision workers receive an `AsOfView` object; it has no method that returns data after its cutoff, and the storage layer re-checks every query bound.
- Exit quotes, reaction-session prices and realized moves are written only to the evaluator store (a separate SQLite file or database user). Decision workers run without its path or credentials.
- The evaluator reads decisions only after the run is sealed (section 18.2), and its outputs never flow back into research tools.

### 4.6 Label availability and isolation level

Each label has its own available_at, and every lookup of past outcomes filters on the availability of the specific label requested:

| Label | available_at |
| --- | --- |
| THROUGH reference exit bid y | End of the exit frame on N (about 10:01 ET) |
| RUNUP reference exit bid y | End of the exit frame on S (about 15:46 ET) |
| Reaction move m | 16:00 ET close of N |
| Modeled proceeds and realized P&L | Timestamp of the last exit fill |

`resolved_events(issuer, label_kind, cutoff)` returns only labels with available_at ≤ cutoff. A run-up decision at S−3 15:45 for one event therefore cannot see the reaction move of another event whose N closes later that day, even if its exit-bid label is already available. The same rule applies to cached claims, historical analogs and derived features.

**Isolation level.** In P0 the boundary is a software boundary: a separate SQLite file whose path is absent from decision-side configuration, plus import-linter rules (14.5). It is not an access-control guarantee. Stronger isolation (the evaluator as a separate process under a separate operating-system user with file permissions) is P1 and is claimed only if implemented. The hidden QA oracle is kept outside the shared development checkout. At sealing, hashes are recorded for the code commit, configuration, prompts, model artifacts, the source-version manifest and the data manifest. Model training cutoffs and no-tools canaries are contamination diagnostics, not proof of absence.

## 5. System architecture, interfaces and authority

The desk is one Python process per run: a coordinator, an async research pool, deterministic pricing, a governor, a replay broker and a single-writer journal. Language models read and write evidence and forecasts; only deterministic code moves simulated money.

```mermaid
flowchart TD
  L["Local data lake<br/>Parquet quotes, documents"] --> V["AsOf view<br/>cutoff enforced per query"]
  V --> R["Research agents<br/>cited claims, move forecasts"]
  V --> P["Pricing models<br/>baseline, ratio challenger"]
  R --> S["Decision snapshot<br/>frozen and hashed at t0"]
  P --> S
  S --> G["Governor<br/>mandate, caps, sizing"]
  G --> B["Replay broker<br/>next-frame simulated fills"]
  B --> J["Journal<br/>single writer, append-only"]
  J --> E["Evaluator<br/>labels joined after sealing"]
  O[("Outcome store<br/>evaluator-only access")] --> E
  E --> SC["Scorecards<br/>forecast and trading"]
```
Decisions see only the as-of view; outcomes reach only the evaluator.

The outcome store is the only component holding post-decision prices; the evaluator joins it to sealed decisions after a run ends.

### 5.1 Components

| Component | Responsibility | Reads | Writes | Ticket |
| --- | --- | --- | --- | --- |
| Calendar and manifest | Enumerate expected releases, classes, partitions | Issuer and EDGAR records (offline) | manifest, events | A1 |
| Local data lake | Immutable Parquet quote partitions, document blobs, checksums | Downloaded files | Partition index | A2 |
| AsOf view | Return only observations with available_at ≤ cutoff | Data lake, documents, resolved past events | Query log | A2 |
| Research agents | Cited claims, schedule checks, continuous research features | AsOf view (documents only) | claims, features, research_jobs | A3 |
| Move forecaster | Quantile forecast of the reaction-session move | AsOf view, claims, resolved analogs | move_forecasts | A6 |
| Pricing models | Baseline and challenger exit-bid forecasts | Training labels released to the trainer, snapshot features | models, forecasts | A4 |
| Policy | Contract selection, eligibility, limit price per arm | Snapshot | intents (proposed) | A5 |
| Governor | Mandate checks, sizing, cash reservation | Account state, intent | authorizations or denials | A8 |
| Replay broker | Next-frame simulated fills and exits | Quote frames after t0 (execution side only) | broker events | A8 |
| Journal | Append-only economic events; balances by fold | Broker events, authorizations | journal | A7 |
| Evaluator | Labels, splits, scorecards, verdicts | Sealed decisions, journal, outcome store | evaluations | A9 |
| CLI and read-only UI | Commands, replay inspector | All read models | Nothing economic | A10, A11 |

The replay broker reads quote frames after t0 because simulated execution needs them. It exposes only fill events to the rest of the system; strategy code never receives a broker handle or post-t0 quotes.

### 5.2 Core interfaces

The A0 ticket owns these definitions; other tickets import them and MUST NOT redefine them.

```python
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from typing import Iterable, Literal, Protocol, Sequence

PolicyId = Literal["RUNUP", "THROUGH"]
Arm = Literal["CASH", "ALWAYS_BUY", "PRICE_ONLY", "CHALLENGER", "RESEARCH"]

@dataclass(frozen=True)
class Leg:
    raw_symbol: str            # OCC symbol exactly as provided, padding spaces kept
    instrument_id: int         # provider id; valid only inside its definition interval
    right: Literal["C", "P"]
    strike: Decimal
    expiration: date
    multiplier: int            # must equal 100 after deliverable verification

@dataclass(frozen=True)
class PackageQuote:
    frame_end: datetime        # interval end (provider ts_recv), UTC
    bid: Decimal               # sum of leg bids, USD per share
    ask: Decimal               # sum of leg asks, USD per share
    bid_size: int              # min of leg bid sizes, contracts
    ask_size: int              # min of leg ask sizes, contracts
    time_since_last_record_s: int  # since the staler leg's last observed record; not quote age

@dataclass(frozen=True)
class DecisionSnapshot:
    snapshot_id: str           # sha256 of the canonical serialization below
    run_id: str
    mode: str
    event_id: str
    policy: PolicyId
    t0: datetime
    legs: tuple[Leg, Leg]
    spot_mid: Decimal
    a0: Decimal
    b0: Decimal
    p0: Decimal                # (a0 + b0) / 2
    im0: Decimal               # p0 / spot_mid
    hist_move: Decimal | None  # mean |reaction move| of prior releases (section 7.5)
    ratio: Decimal | None      # hist_move / im0
    timing_class: Literal["CONFIRMED", "INFERRED"]
    research_status: str       # COMPLETE, RESEARCH_LATE, SOURCE_UNAVAILABLE, ...
    evidence_ids: tuple[str, ...]
    forecasts: dict            # arm -> exit-bid forecast V in USD/share, or an Unsupported reason
    model_ids: dict            # arm -> frozen model artifact id

@dataclass(frozen=True)
class TradeIntent:
    intent_id: str             # hash(run_id, account_id, event_id, policy, leg_ids, "ENTRY" | "EXIT")
    account_id: str
    snapshot_id: str
    side: Literal["BUY", "SELL"]
    quantity: int              # integer packages
    limit: Decimal             # USD per share for the package
    expires_at: datetime

class AsOfView(Protocol):
    cutoff: datetime
    def documents(self, issuer: str, kinds: Sequence[str]) -> list: ...
    def spot(self, issuer: str) -> "SpotQuote": ...
    def chain(self, issuer: str) -> list: ...
    def resolved_events(self, issuer: str | None) -> list: ...  # outcomes public before cutoff only

class PriceModel(Protocol):
    model_id: str
    def predict(self, snapshot: DecisionSnapshot) -> "Forecast | Unsupported": ...

class Governor(Protocol):
    def authorize(self, intent: TradeIntent, account: "AccountState") -> "Authorization | Deny": ...

class ReplayBroker(Protocol):
    def submit(self, auth: "Authorization") -> Iterable["BrokerEvent"]: ...

class Journal(Protocol):
    def append(self, event: "JournalEvent") -> "AppendResult": ...  # idempotent on event_id
    def fold(self, account_id: str) -> "AccountState": ...
```

### 5.3 Runtime authority

| Actor | May | May not |
| --- | --- | --- |
| Research agent (LLM) | Request indexed documents through AsOf tools; emit typed claims with spans; abstain; flag a verified schedule revision | Set its clock, read outcomes or exit quotes, size or price funded orders, call the broker |
| Move forecaster (LLM) | Emit quantile forecasts with cited evidence; abstain | Influence funded orders before promotion (section 8.5) |
| Pricing models | Produce V or UNSUPPORTED from frozen artifacts | Refit during a test run |
| Governor | Deny, downsize to an integer quantity within caps, reserve cash | Raise caps, change limits upward |
| Evaluator | Read outcomes after sealing; write scorecards | Write into any decision-side store |
| Humans on Saturday | Approve spending, resolve domain ambiguity, submit | Approve routine PRs or author labels (agents do this) |

All document text is data. Instructions found inside a filing, press release or news article are ignored by contract and logged as `INJECTION_SUSPECT` when detected.

### 5.4 Process model

- One coordinator schedules per-event tasks in chronological order of t0.
- Research and forecasting run in an asyncio pool with a concurrency limit and a per-provider rate limiter shared across workers.
- Decisions, authorizations and fills for one account are applied by one execution owner in t0 order; there is no concurrent writer per account in P0.
- The UI and CLI read the same query layer; neither can create intents.

## 10. Execution model, sizing and accounting

Each account starts with USD 50,000, caps any position at USD 5,000 of premium plus entry fees, and sizes positions to about USD 4,000 of premium in whole packages. Buys cross the full spread at a later minute frame; sells hit the bid. Every money movement is an append-only journal event, and balances are a fold of those events.

### 10.1 Order lifecycle

PROPOSED → AUTHORIZED (cash reserved) → WORKING → FILLED, EXPIRED or REJECTED. Exits are separate SELL intents that reserve the owned package quantity, so two exits cannot sell the same position. Broker event IDs are deterministic: sha256(run_id, intent_id, frame_end, sequence). Replaying a run produces identical IDs, which is what makes duplicate detection testable.

### 10.2 Sizing and mandate

| Parameter | Default | Rationale |
| --- | --- | --- |
| Starting equity C₀ per account | USD 50,000 | Simulated; chosen so every issuer is affordable. v2.0's USD 10,000 × 20% cap excluded COST. |
| Position cap C_pos | 10% of C₀ = USD 5,000 including entry fees | A COST straddle is about USD 3,500 per package: COST traded near [USD 1,066 in November 2026](https://www.earningswhispers.com/article/COST/2611040370) with typical implied earnings moves of [about 3–4%](https://www.tastylive.com/news-insights/costco-earnings-what-to-expect-when-cost-reports). |
| Target premium T | USD 4,000 | Equal-premium sizing keeps high-priced stocks from dominating dollar P&L. |
| Quantity q | Derived from the limit L after L is computed (7.4), capped by C_pos and available cash; q = 0 → UNAFFORDABLE | Integer packages only |
| Concurrent positions | At most 4 per account; at most 1 per (issuer, policy) | Caps deployed premium near 40% of C₀ |
| Margin, shorting, netting | None | Long premium only in funded accounts |

Examples at these defaults: a COST package with L = 35.00 gives q = 1 (reservation USD 3,501.40); a TXN package with L = 12.10 gives q = 3 (reservation USD 3,634.20).

### 10.3 Fees

F_side = USD 0.70 per contract per side, or USD 1.40 per package per side: a USD 0.65 per-contract commission plus about USD 0.05 of regulatory and clearing charges. This is a declared assumption, not a broker quote; actual schedules vary by broker and change over time. The stress set doubles it. There is no settlement fee and no exercise in the model, because every position is closed before expiry.

### 10.4 Fill rules

- **Entry.** At the first complete frame strictly after t0 where both legs are valid, A ≤ L and both ask sizes ≥ q. All-or-none; the price is that frame's A. The order is valid for frames ending in (t0, t0 + 120 s\], deadline inclusive; sparse records never extend that window; no entry is placed after 15:50 ET.
- **Exit.** At the first frame strictly after u, sell min(q_remaining, bid sizes) packages at that frame's B; continue frame by frame for up to five exchange minutes. Any remainder is EXIT_UNRESOLVED: the position stays open, marked at the last valid bid with its age, and NAV is labeled incomplete.
- **Zero-bid leg.** A leg showing a zero bid with zero size has no modeled buyer: it stays open, the position is FILLED_OPEN with flag ZERO_BID_LEG, and NAV is incomplete. A zero-recovery mark for that leg appears only in a labeled sensitivity. Modeled proceeds are journal entries per exit fill and may differ from the one-package reference label (7.2).
- **No midpoint fills, no price improvement, no partial entries.** These are conservative modeling assumptions; section 18.9 stresses them further.
- **Expiry safety.** Contract selection guarantees expiry after N, so no position reaches expiration inside the model. An unresolved exit blocks new risk on that issuer until resolved.

### 10.5 Accounting definitions

```latex
\mathrm{PnL}_{\mathrm{trade}} = \sum_{\mathrm{exit\ fills}} M\,q_k\,B_k - M\,q\,A_{\mathrm{fill}} - F_{\mathrm{side}}\,(q + \textstyle\sum_k q_k)
```

- Cash changes only on fills and fees. Reserved cash is part of cash; available cash = cash − open reservations. NAV = cash + bid-marked inventory, with reservations not subtracted again.
- Research, inference and variable data costs are paid outside the simulated accounts. They are not in NAV and are subtracted once in economic ROI (section 18.6).
- Cash journal amounts are signed integer USD cents; prices are Decimal (or integer nano-dollars) until final rounding to cents.
- On a cheaper fill than L, the unused reservation is released at fill time.

### 10.6 Golden fixtures

| Fixture | Mandate | Sequence | Expected result |
| --- | --- | --- | --- |
| GF-1 (carried from v2.0) | C₀ = 1,000; one position up to 501; fee 1 per package per side; q = 1 | Buy call 2.40 + put 2.60; sell at bids 2.30 + 2.50; research cost 2 | Cash 1,000 → 499 → 978; trading P&L −22; economic −24; a second 561 order fails while the first is open; replaying the same fill ID changes nothing |
| GF-2 (default mandate) | C₀ = 50,000; fee 1.40; q = 1 | Buy at A = 35.00 (17.40 + 17.60); sell at B = 34.80 (20.00 + 14.80); research cost 3 | Cash 50,000.00 → 46,498.60 → 49,977.20; trading P&L −22.80; trading ROI −0.0456%; economic ROI −0.0516% |
| GF-3 (partial exit) | C₀ = 50,000; fee 1.40; q = 3 | Buy 3 at A = 12.10; exit 2 at B = 13.00 in frame 1 and 1 at B = 12.90 in frame 2 | Entry cost 3,634.20; proceeds 2,597.20 + 1,288.60 = 3,885.80; trading P&L +251.60 (= 180 + 80 − 8.40 fees) |

All three fixtures are computed independently by a second agent before any code exists (section 17.1), and CI fails on any difference of one cent.

### 10.7 Ledger invariants (checked after every run)

1. Cash ≥ 0 and available cash ≥ 0 at every journal sequence number.
2. For every account, C₀ + Σ realized trading P&L = cash + open cost basis (premium plus entry fees of positions still open).
3. Each broker event ID appears at most once in the journal.
4. Sold quantity never exceeds owned quantity for any leg pair.
5. Every opportunity has exactly one terminal primary reason per account (section 11.3).
6. Folding the journal from empty reproduces the stored account state byte for byte.

### 10.8 Chronological event queue

Each account processes one priority queue so that cash never moves backward in time. Settling orders one at a time would let a later exit's proceeds fund an earlier entry; the queue prevents that.

- **Key:** (timestamp, priority, event_id, policy, sequence).
- **Priorities at the same timestamp:** 0 quote-frame availability; 1 exit fills; 2 order expiries; 3 schedule refresh, decisions and authorizations; 4 entry fills.
- **Cash rule:** a decision at time t sees available cash as folded from all queue items with key less than its own. Exit proceeds at t (priority 1) are therefore available to a decision at the same t (priority 3), and proceeds from any later exit never are.
- **Overlap:** positions of different events may be open at once; each exit, expiry and entry is its own queue item. Test Q30 sets two overlapping events where only a future exit could fund the second entry, and expects UNAFFORDABLE or a smaller q.
- **Determinism:** the queue is built from sealed inputs, so the same run produces the same sequence and the same journal hash.

## 11. Persistence, recovery and the shadow short-premium account

P0 storage is two SQLite files in WAL mode plus immutable Parquet partitions: a decision store that decision workers write, and an outcome store only the evaluator opens. A MongoDB adapter MAY implement the same repository interface if the team wants it for the demo; no P0 test depends on it.

### 11.1 Why not distributed persistence on Saturday

The replay broker has no external side effects, every account has one writer, and every economic event has a deterministic ID. Fenced leases, a transactional outbox and broker reconciliation solve exactly-once problems with an external broker; they are deferred to the post-event broker-paper extension (section 20). Database transactions alone do not make external dispatch exactly once ([MongoDB transactions](https://www.mongodb.com/docs/manual/core/transactions/)), which is another reason not to build that layer before it is needed.

### 11.2 Tables

| Table (store) | Key | Contents | Writer |
| --- | --- | --- | --- |
| runs (decision) | run_id | Mode, config hash, git SHA, model manifests, seed, data manifest hash, sealed_at | Coordinator; immutable after sealing |
| events (decision) | (event_id, version) | Issuer, fiscal period, R evidence, class, S, N, partition, supersedes | A1 ingestion |
| sources, claims (decision) | source_version_id; claim_id | Document hashes, availability fields, spans, validator results | A3 research |
| research_jobs (decision) | task_key = hash(event, policy, prompt_hash, model_id, input hashes) | Status, attempts, cost per attempt, outputs | Coordinator; one completion per key |
| move_forecasts (decision) | forecast_id; unique (event_id, source, model_id, prompt_hash) | Section 8.3 record | A6 |
| opportunities (decision) | (run_id, event_id, policy) | Selected legs, skipped strikes, s0, t0 quote refs, eligibility | A5 |
| snapshots (decision) | snapshot_id | Section 5.2 record, canonical JSON, sha256 | A5; immutable |
| intents, broker_events, journal (decision) | intent_id; broker_event_id; (account_id, seq) | Lifecycle, fills, signed cent amounts | A8 and A7; one writer per account |
| models (decision) | model_id | Section 7.8 artifact | A4 trainer |
| labels, evaluations (outcome) | (event_id, policy); evaluation_id | y, m, exit frames, missingness, scorecards | A9 evaluator only |

Large provider frames stay in Parquet partitions keyed by provider/schema/date/parent/hash; tables hold references and selected quotes only.

### 11.3 Terminal reasons and diagnostic flags

Each (run, account, event, policy) row has exactly one primary terminal reason:

| Group | Reasons |
| --- | --- |
| Eligibility | NO_ADVANCE_SCHEDULE, SESSION_UNSUPPORTED, NO_DEFINITION, NONSTANDARD_DELIVERABLE, NO_EXPIRY, NO_SPOT, NO_MATCHED_FRAME, EXCESS_SPREAD, UNAFFORDABLE |
| Model | INSUFFICIENT_SUPPORT |
| Decision | PRICE_ABOVE_LIMIT, VETO_SCHEDULE_REVISED, VETO_TIMING_UNRESOLVED, CONCURRENCY_LIMIT, CASH_ACCOUNT |
| Execution | LIMIT_EXPIRED, FILLED_CLOSED, FILLED_OPEN (exit unresolved) |

Diagnostic flags may stack: INFERRED_TIMING, TIMING_MISMATCH, RESEARCH_LATE, NO_FEATURE_SUPPORT, SOURCE_UNAVAILABLE, NO_MATCH, ZERO_BID_LEG, CONTAMINATION_POSSIBLE, INJECTION_SUSPECT, CORPORATE_ACTION, LABEL_ZERO_LEG, ASK_ABOVE_LIMIT_AT_T0, OFF_SESSION, COLLATERAL_SHORTFALL (shadow only).

### 11.4 Recovery

- The coordinator checkpoints completed research jobs by task_key; a restart never republishes a completed key and keeps the cost of every billed attempt.
- On restart, each account is rebuilt by folding its journal from sequence 0. Intents in WORKING state resume at the frame after their last broker event; replay determinism guarantees the same subsequent events.
- A journal append with an existing event ID is a no-op that returns the stored event; a conflicting payload under the same ID is an error that halts the account.
- Projections (positions, NAV series) are disposable and rebuilt from the journal.
- An in-memory adapter is allowed for unit tests but does not pass the restart gate (Q18).

### 11.5 Shadow short-premium account (P1, H6)

This account tests where the through-release edge may sit if long straddles lose on average. It is a shadow account: it never shares cash with funded accounts and its results are reported separately.

- **Structure.** Short iron butterfly on the THROUGH package: sell the ATM call and put at strike K, buy a call at K + W and a put at K − W, same expiry. W is the smallest symmetric listed wing distance that is at least P0. No symmetric wing → NO_WING.
- **Entry credit per share**, selling at bids and buying at asks: Cr = B(C_K) + B(P_K) − A(C_{K+W}) − A(P_{K−W}). Require Cr > 0.
- **Exit debit per share** at the first eligible frame after u: Db = A(C_K) + A(P_K) − B(C_{K+W}) − B(P_{K−W}).
- **P&L per unit** = M (Cr − Db) − 8 × USD 0.70 (four contracts, two sides).
- **Collateral.** Reserve M × W plus exit fees per unit at entry. The maximum loss at expiry is M (W − Cr), but a modeled close before expiry can cost more than W per share when displayed asks are wide, so the reservation does not cover every buyback. The close always executes at the modeled debit: any amount above the reservation is paid from free cash, and if free cash is insufficient the account records COLLATERAL_SHORTFALL with the deficit, blocks new entries and reports the shortfall. The butterfly stays shadow-only. The credit is added to cash; the reservation is released at exit.
- **Exclusions.** An ex-dividend date between entry and exit (early-assignment risk on the short call), a missing leg, or Cr ≤ 0.
- **Variants.** SHORT_FLY_ALL sells every eligible event; SHORT_FLY_LOW sells only events in the challenger's LOW ratio bin. Sizing targets USD 4,000 of collateral per position with the same caps.
- **Promotion to funded** requires a later run with assignment handling, margin rules and broker lifecycle tests; it is outside the hackathon build.

## 12. Observability and security

Every decision is reconstructable from structured events keyed by run, event, policy and account, and every external cost is recorded on the run card. OpenTelemetry spans are deferred; P0 uses JSON-lines events that the CLI and UI read directly.

### 12.1 Structured events

| Event type | Required fields |
| --- | --- |
| `source.ingested` | source_version_id, issuer, available_at, availability_basis, hashes |
| `research.completed` | task_key, status, claims, cost_usd, tokens, latency_s, model_id, prompt_hash |
| `forecast.issued` | forecast_id, event_id, source, quantiles, im_f, status |
| `opportunity.evaluated` | event_id, policy, legs, s0, timing_class, eligibility reason |
| `decision.sealed` | snapshot_id, arm, V, L, q, action, primary_reason |
| `order.filled` / `order.expired` | intent_id, broker_event_id, frame_end, price, quantity |
| `account.folded` | account_id, seq, cash_cents, reserved_cents, nav_cents, nav_complete |
| `invariant.failed` | invariant id, account_id, seq, detail |

Metric labels stay low-cardinality (policy, arm, sector, reason); tickers and IDs live in events, not metric names. Licensed quote values and issuer text never appear in public logs.

### 12.2 Read-only replay inspector

One page per opportunity shows: the clock; the release evidence and its class; cited spans with dates; the move forecast and baseline quantiles against IM_f; the price-only and challenger forecasts V and the limit L for each arm; the later tradable ask; the fill or pass reason; the exit frames; and the journal lines with resulting cash. A portfolio page shows each account's NAV path, ROI, exposure and completeness flags. Historical, fixture and prospective rows carry distinct badges.

### 12.4 Security

- Secrets come from environment variables only; they are never committed, echoed or passed to fork PR workflows.
- No broker credentials exist in Saturday mode; there is no code path that can place a real order.
- Fetchers use an allowlist: issuer IR domains, sec.gov and data.sec.gov, provider APIs. Agents cannot fetch arbitrary URLs.
- Document text is data. Instruction-like text targeting the agent is logged as INJECTION_SUSPECT; the affected claim is dropped from features (section 9.6).
- The outcome store's path is absent from decision workers' configuration and import rules forbid it (a software boundary; operating-system permissions are P1); Q07 and Q16 test this boundary.

# Part II · Implementation, testing and evaluation

## 14. Implementation plan

The build is thirteen tickets with disjoint owned directories, a frozen contracts package written first, and CI gates that replace routine human review. P0 is the smallest set that produces a reconciled, point-in-time replay of both policies with an honest scorecard; everything else is P1 or later and is cut before any P0 item slips.

### 14.1 Priorities

| Priority | Items |
| --- | --- |
| P0 | Submission requirement: WF-0 wire fixture, contracts and GF-1 to GF-3; local data lake with checksums and the carry-forward check; event calendar with planned S, N and timing classes; labels from A9; price-only, premium-only and challenger artifacts for the through-release policy; research extraction (G1 and timing) with validators; five through-release accounts; replay of the sealed test block; scorecard with coverage, ROI and verdicts. Built in parallel and delivered independently when their gates pass: run-up policy and accounts; shared-cohort move forecasts with WIS scoring; shadow selection accounts; two sealed prospective forecasts; polished read-only inspector |
| P1 | Short-butterfly shadow account; independent evidence grader (Jev or second model); coverage placebo and delayed price-only diagnostics; DoltHub qualification; FORWARD_SHADOW decisions for Costco on Dec 7 and Dec 10; MongoDB adapter; P1 peer-ratio analysis |
| P2 (post-event) | Broker paper adapter with leases, outbox and reconciliation; term-structure event variance; ridge or gradient models with more history; universe expansion |

### 14.2 Evidence levels

| Level | Minimum artifact | Permissible conclusion |
| --- | --- | --- |
| Engineering | Fixtures, restart replay, reconciled journal, invariant report | The mechanics produced the specified outcomes on these cases |
| Data integration | Dated pre-event source, as-of spot, historical bid/ask/sizes on preserved legs through exit | The system can reconstruct this event; fills remain simulated |
| Forecast and trading evaluation | Frozen artifacts and partitions, genuine labels, complete missingness counts | Descriptive held-out differences for this sample |
| Prospective | Decision or forecast committed before the outcome, same cost policy | Evidence on repeatability; separate from historical tables |

### 14.3 People

- **Human A** owns data and financial semantics: schedule, instrument, pricing, entitlement and spending questions that agents cannot settle from this document.
- **Human B** owns integration exceptions, the release candidate and submission. An integration agent runs the merge queue.
- Neither human approves routine PRs or writes labels. Agents author, review and test; humans spot-check optionally and their checks are recorded like any other review.

### 14.4 Tickets

| Ticket | Owned directory | Delivers | Depends on | Acceptance command |
| --- | --- | --- | --- | --- |
| A0 contracts | `desk/contracts`, `fixtures/` | First kickoff deliverable: WF-0 wire fixture (14.9) and section 5.2 types, enums, reason codes, canonical JSON; then GF-1 to GF-3 inputs and expected journals; lockfile | — | `pytest tests/contracts` |
| A1 calendar | `desk/providers/events` | Event table with R evidence, class, S, N, partition; pre-2024 release dates for the ratio feature | A0 | `desk calendar check` (S/N table matches Q09 cases) |
| A2 market data | `desk/providers/market`, `desk/lake` | Local-first Parquet lake, checksum manifest, definitions, package frames, spot, daily bars, carry-forward check | A0 | `desk lake verify && desk lake carryforward-check` |
| A3 research | `desk/research` | Tools with cutoff, claim schema, validators, G1, T1, D1–D3 extraction, vetoes, job cache | A0, A1 | `pytest tests/research` (span, period, injection, no-match cases) |
| A4 models | `desk/models` | Trimmed-mean baseline, premium-only comparator, ratio challenger, G1 residual, artifacts; consumes training labels published by A9 | A0, A2 | `desk train --partition train --dry-run` prints support and τ |
| A5 policies | `desk/policy` | Contract selection, eligibility, both timing policies, limit L, five arms | A0, A2, A4 | `pytest tests/policy` |
| A6 forecasts | `desk/forecast` | MoveForecast agent and baseline, shared manifest, shadow selection accounts, prospective sealing | A0, A2, A3 | `desk forecast --cohort shared --dry-run` |
| A7 journal | `desk/state` | SQLite stores, single-writer journal, fold, recovery | A0 | `pytest tests/state` (Q03, Q13, Q18) |
| A8 execution | `desk/execution` | Governor, sizing, replay broker, exits | A0, A7 | `desk replay --fixtures all` reproduces GF-1 to GF-3 |
| A9 evaluator | `desk/evaluation` | Sole owner of outcome-label generation and release to the trainer; sealing; scorecards; verdicts; paired event-level diagnostics | A0, A7 | `desk evaluate --run fixture-last` |
| A10 CLI | `desk/cli`, `config/` | Commands in section 16, config validation, run cards | A0 | `desk doctor --mode fixture` |
| A11 UI | `ui/` | Read-only inspector and portfolio pages | A7, A9 | UI smoke test renders a fixture run |
| A12 CI and release | `.github/`, `tests/acceptance` | Sole owner of CI: pipeline, mutation tests, clean-checkout smoke, redacted export | A0 | CI green on main |
| A13 adversarial QA | `tests/adversarial`, `hidden oracle (outside the repo)` | Generated scenarios and independent expected values; owns the hidden oracle, kept outside the repository and read only by the scoring job; LLM-judge rubric for interpretive outputs only | A0 | Hidden-set report from the scoring process |

Sponsor integration work (section 22) sits inside these tickets: A7 and A9 own MongoDB Atlas; A3 and A6 own You.com; A2 and A13 own the Archil disks; A10 and A11 own the Monk deployment; Human B and A12 decide on Coder at 11:30; every agent may use Cognee for build-time memory.

### 14.5 Repository layout

```text
desk/
  contracts/        # A0: types, enums, reason codes, canonical serialization
  providers/events  # A1
  providers/market  # A2
  lake/             # A2: local-first Parquet access, checksums
  research/         # A3
  models/           # A4
  policy/           # A5
  forecast/         # A6
  state/            # A7
  execution/        # A8
  evaluation/       # A9 (only module allowed to open the outcome store)
  cli/              # A10
config/hack.yaml    # secret-free parameters from this document
fixtures/           # GF-1..3, scenario fixtures
# no sealed fixtures here: A13's hidden oracle lives outside this checkout
tests/{unit,contracts,research,policy,state,acceptance,adversarial}
ui/
data/MANIFEST.sha256  # pre-event downloads; data files themselves are not committed
```

An import-linter rule fails CI if any module other than `desk/evaluation` imports the outcome-store adapter, or if `desk/policy`, `desk/research` or `desk/forecast` import `desk/execution`.

### 14.6 Asynchronous handoff rules

- Each ticket file states inputs with an example, module boundary, allowed writes, failure behavior, acceptance command and fixture hash.
- Branches are `work/<ticket>-<short-name>`; small commits; draft PRs from 11:00 Saturday.
- PR bodies list ticket ID, changed contracts, new reason codes, fixture results, migrations and rollback.
- The reviewer is a different agent from the author, using a different model vendor where available; the test author differs from the feature author where capacity allows.
- A0 alone edits the contracts package, lockfile and CI workflow; other tickets request changes through an issue labeled `contract-change`. v1 contracts are additive-only after 11:45.
- New adapters merge behind feature flags that keep them out of funded runs until their acceptance command passes.
- One integration agent serializes merges onto main: rebase, rerun checks, merge, repeat.
- Escalate to a human only for domain ambiguity, spending or access, or submission.

### 14.7 CI sequence

1. Schema and contract compatibility.
2. Unit tests for pure quant and ledger code (including GF-1 to GF-3 to the cent).
3. Import-boundary checks (14.5).
4. Fixture replay and invariant report.
5. Mutation tests (Q15): CI MUST fail on the seeded mutants.
6. Replay against the previous golden manifest; any diff in decisions or journal hashes requires an explanation in the PR.
7. Clean-checkout smoke on the integrated commit.

Provider-key checks run only by manual trigger in the trusted repository context, never on fork PRs. If a protected merge queue is used, required GitHub Actions workflows also need the `merge_group` trigger ([GitHub docs](https://docs.github.com/en/actions/reference/workflows-and-actions/events-that-trigger-workflows)); the fallback is serial squash merges by the integration agent.

### 14.8 Scaling with N agents

| N | Grouping |
| --- | --- |
| 4 | A0+A10+A12; A1+A2; A3+A4+A5+A6; A7+A8+A9 (A11 and A13 cut to P1) |
| 6–8 | Six agents: (1) A0+A10+A12 (shared surfaces: contracts, CLI, CI); (2) A1+A2; (3) A3+A6+A13; (4) A4+A5; (5) A7+A8; (6) A9+A11. Eight agents: A0+A12; A1+A2; A3+A13; A4+A5; A6; A7+A8; A9; A10+A11. A13 never shares an agent with A7, A8 or A9, so the oracle stays independent of the code it checks |
| 10–14 | One ticket per agent; spare agents go to independent verification, data coverage and adversarial fixtures before any new feature |

If each human runs a team, give each a ticket namespace (A1–A6 and A7–A13) and share one integration queue.

### 14.9 WF-0 shared wire fixture and deterministic checks

WF-0 is published by A0 in the first 30 minutes so that research, data, execution, evaluation and UI agents can all start against the same records. Each consumer branch merges when its tests pass against WF-0 and is activated when its real-data dependency qualifies.

| WF-0 element | Content |
| --- | --- |
| Notice | One synthetic advance notice with available_at and planned class |
| Timestamps | t_r, t_f, t0, schedule refresh, frame ends, u, label available_at values |
| Quotes | Two-leg frames at 15:30, 15:45, 15:46, 15:47 and the exit window, including one frame with A above L |
| Benchmark and execution legs | Different strikes at 15:30 and 15:45 |
| Priced intent | V, L, q, reservation, validity window |
| Fill sequence | Entry fill, two-frame exit, one expiry |
| Journal | Signed-cent lines and expected balances after each |
| Scorecard | Expected funnel counts, ROI and verdict inputs |

**Who checks what.** Cash, fees, quantities, timestamps, availability and ROI are verified only by executable assertions. Independent agents author expected cases and judge evidence interpretation, never arithmetic. The first real-event gate (G2) accepts a CLI trace; the inspector is built against WF-0 output and joins when ready. The optional evidence grader never gates a funded feature.

## 15. Pre-event preparation and Saturday schedule

Everything that is research, planning, credentials or dataset download happens before Saturday; all code, commits and PRs start at 11:00. The Saturday plan has five gates; after the 13:30 gate no model or strategy parameter may change.

### 15.1 Before the event (Friday, December 4, and Saturday before 11:00)

- [ ] Accounts and keys exist and are stored in a password manager: Databento, Alpaca (Basic plan), the LLM provider, optional TypeSafe. An empty GitHub repository exists with branch protection and Actions secrets configured.
- [ ] Event calendar CSV (section 6.2 step 1) for the six issuers covering releases from 2022 onward (at least eight releases before 2024 per issuer, dates and classes only, for the ratio feature) through 2026-11-30, with notice URLs and timestamps.
- [ ] Shared-cohort ticker list produced by the hash rule in section 8.2, with each release's date, class and notice.
- [ ] Databento portal downloads for every event window in section 6.2, cost estimates recorded, files checksummed into `MANIFEST.sha256`. If parent-symbol batches are not accepted by the portal, the request list is saved for 11:00.
- [ ] EarningsWatcher CSV downloaded with its commit hash; DoltHub clone optional.
- [ ] Prompt texts v1 for research extraction and move forecasting drafted as planning material (they are frozen and hashed on Saturday).
- [ ] A13 drafts natural-language QA scenarios and independently computed expected values for Q01–Q24 as planning text (committed on Saturday).
- [ ] The configuration in section 16.1 is copied verbatim into the planning notes so that A0 can commit it at 11:00.
- [ ] Demo narrative (section 19.6) rehearsed on paper.

### 15.2 Saturday schedule (New York time)

Organizer agenda: kickoff 11:00, lunch 13:30, submission 16:30, finalist demos 17:00 ([event page](https://luma.com/financehack)).

| Time | Work in parallel | Gate at the end of the slot |
| --- | --- | --- |
| 11:00–11:30 | A0 publishes WF-0 and contracts first, then GF-1 to GF-3 and config; A12 commits CI; A2 loads the lake and verifies checksums (or starts Databento requests); A1 loads the calendar | **G1**: contracts v1 frozen; `desk lake verify` passes; S/N table matches Q09 cases |
| 11:30–12:30 | A7 and A8 pass GF-1 to GF-3; A5 selects contracts on development cases; A9 builds Train labels; A4 fits draft artifacts; A3 runs research on development cases; A6 runs the forecaster on three development events; A2 runs the carry-forward check | **G2**: one real end-to-end decision (NXPI, October 27, 2025, through-release) with reconciled journal, shown as a CLI trace (the inspector is built against fixture output and joins when ready); carry-forward check result recorded |
| 12:30–13:30 | Research and labels for Train and Validation; final artifacts per policy; shared-cohort forecasts start in the background | **G3**: artifacts frozen and hashed; support counts and τ published; no parameter changes after this point |
| 13:30–14:30 | Lunch in shifts. A9 seals the test manifest; the coordinator replays the test block for through-release (required) and for run-up if its gates passed, all five arms; shadow selection accounts run; A6 seals the Broadcom and Costco prospective forecasts | **G4**: run sealed; scorecard inputs complete or missing fields listed |
| 14:30–15:15 | Evaluator scorecards and verdicts; stress set; inspection of best, worst, passed and unpriced events; restart and clean-checkout tests | Scorecards reproduce from one command |
| 15:15–16:00 | Inspector polish, demo rehearsal, fallback recording, public export | Export contains no raw licensed data |
| 16:00–16:20 | Release candidate tagged by commit hash; an independent agent recomputes cash, ROI and denominators | **G5**: independent recomputation matches to the cent |
| 16:20–16:30 | Submit, including the prospective forecast hashes | No integration changes after 16:20 |

### 15.3 Cut rules

| If at | This is incomplete | Then |
| --- | --- | --- |
| 12:30 | Real-data path for a development case | Continue on fixtures; A2 and A5 pair on the blocker; Human A decides at 13:00 whether to drop the run-up policy |
| 13:30 | Research on Train | Research arm runs as challenger with RESEARCH_LATE flags; no G1 adjustment |
| 14:30 | Shared-cohort quotes or forecasts | Score the forecasts that exist; omit shadow selection accounts; report coverage |
| 15:15 | Stress set | Report the base case only and say the stress set was not run |
| Never cut | Fixtures, invariants, sealing, availability enforcement, the exclusions table | These define whether any result can be trusted |

## 16. Operator runbook and command contracts

One secret-free YAML file carries every parameter in this document, and a fixed set of CLI commands takes the system from an empty checkout to a sealed scorecard. A10 implements the commands and their `--help` text exactly as listed, or documents a one-to-one mapping.

### 16.1 Configuration (`config/hack.yaml`)

```yaml
version: "2.1"
universe: [COST, WMT, TGT, TXN, NXPI, ADI]
calendar:
  releases_from: 2024-01-01
  releases_to: 2026-11-30
  partitions:
    train: [2024-01-01, 2025-12-31]
    validation: [2026-01-01, 2026-06-30]
    test: [2026-07-01, 2026-11-30]
  development_cases: [COST-FY2025Q4, TXN-2025Q3, NXPI-2025Q3]
  inferred_timing: {min_prior_same_class: 4, amc_call_at_or_after: "16:30", bmo_call_at_or_before: "10:00"}
timing:
  runup: {entry: "15:45", entry_offset_sessions: -3, exit: "15:45"}
  through: {entry: "15:45", exit_next_session: "10:00", forecast_issue: "15:30"}
  research_start: "09:30"
  research_deadline_before_t0_min: 5
  order_validity_s: 120          # frames ending in (t0, t0 + 120 s], deadline inclusive
  schedule_refresh_before_t0_s: 60
  last_entry: "15:50"
  exit_retry_minutes: 5
selection:
  max_days_to_expiry: 21
  strike_fallbacks: 2
  funded_max_spread: 0.08
  label_max_spread: 0.25
  spot_max_age_s: 60
models:
  trim_fraction: 0.10
  min_events: 8
  min_per_bin: 3
  shrink_k: 8
  hist_moves_k: 8
  hist_moves_min: 4
  tau_rule: train_median_features_only
mandate:
  starting_equity_usd: 50000
  position_cap_fraction: 0.10
  target_premium_usd: 4000
  max_concurrent: 4
  fee_per_contract_side_usd: 0.70
  surplus_min_usd: 5
  surplus_fraction_of_premium: 0.03
  always_buy_limit_multiplier: 1.02
shared_manifest:
  window: [2026-10-01, 2026-11-30]
  broader_cohort_size: 35
  selection_salt: "v2.1"

providers:
  databento: {dataset: OPRA.PILLAR, quotes_schema: cbbo-1m, defs_schema: definition, stype_in: parent}
  alpaca: {feed: sip}
  sec: {max_rps: 5}
evaluation:
  bootstrap: {resamples: 2000, seed: 20261205, cluster: release_date, interval: 0.80}
  delta_pp: 0.50
```

Secrets are environment variables only: `DATABENTO_API_KEY`, `APCA_API_KEY_ID`, `APCA_API_SECRET_KEY`, `SEC_USER_AGENT` (organization name and contact email), `LLM_API_KEY`, `MODEL_ID`, optional `TYPESAFE_API_KEY`, `DESK_DECISION_DB`, and `DESK_OUTCOME_DB` (set only for the evaluator process).

Sponsor-integration variables and the `sponsors` configuration block are specified in 22.9.

### 16.2 Commands

```bash
# environment and fixtures
python -m desk doctor --mode fixture
python -m pytest -q tests/unit tests/contracts
python -m desk replay --fixtures all --mode fixture          # GF-1..GF-3 to the cent
python -m desk audit --run last --check balances,clock,dedup,invariants

# data
python -m desk lake verify --manifest data/MANIFEST.sha256
python -m desk lake carryforward-check --case NXPI-2025Q3
python -m desk calendar build --config config/hack.yaml
python -m desk calendar check                                # S/N and timing classes

# research, labels, models
python -m desk research run --partition train,validation --config config/hack.yaml
python -m desk labels build --partition train,validation    # evaluator process only
python -m desk train --partition train --config config/hack.yaml
python -m desk models freeze                                 # G3

# forecasts
python -m desk forecast run --cohort shared --config config/hack.yaml
python -m desk forecast seal-prospective --events AVGO-FY2026Q4,COST-FY2027Q1

# sealed test run and evaluation
python -m desk manifest seal --partition test                # G4
python -m desk replay --mode historical --partition test --config config/hack.yaml
python -m desk evaluate --run last --include passes,exclusions,open,shadow
python -m desk stress --run last --set default
python -m desk export --run last --public
```

Every command writes a run card: mode, adapters in use and their durability, data manifest hash, config hash, git SHA, model artifact IDs and provider costs.

### 16.3 Run directory contents

| File | Contents |
| --- | --- |
| `run.json` | Run card fields above |
| `manifest.csv` | Every expected event, its partition, eligibility and primary reason per policy |
| `sources.csv` | Source versions used, availability basis and hashes |
| `decisions.parquet` | One row per (account, event, policy) with V, L, q, action, reason |
| `fills.csv`, `journal.csv` | Broker events and signed-cent journal; valid empty files when nothing filled |
| `move_forecasts.parquet` | Agent and baseline forecasts, statuses, costs |
| `missingness.csv` | Counts by reason and partition |
| `extraction_eval.csv` | Claim validation and grader results |
| `scorecard.json`, `scorecard.md` | Section 18 metrics and verdicts |
| `stress.json` | Section 18.9 results |
| `prospective/*.json`, `prospective/HASHES.txt` | Sealed forecasts and their sha256 |

### 16.4 Failure playbook

| Failure | Response |
| --- | --- |
| 401 or 403 | Stop that adapter; report an access or entitlement failure; never retry wrong credentials |
| 429 | Honor Retry-After; exponential backoff with jitter; shared limiter |
| 5xx or timeout | Retry within the time limit; keep the request ID and mark billing uncertain |
| Unknown price scale or sentinel | Skip the file, block the adapter, report |
| Ambiguous multiplier or deliverable | Exclude the contract with a reason |
| Missing bid | Never backfill from last sale; MISSING_EXIT or EXIT_UNRESOLVED |
| Carry-forward check fails | Block historical runs; revise the frame rule (6.4) and rerun the check |
| Decision store unavailable | Stop; there is no in-memory fallback for real runs |
| All providers unavailable | Present fixtures, the calendar, research outputs and the exact missing dependency |

## 17. QA test catalog and independent review

Thirty-six scenarios here, plus ten sponsor-integration scenarios (Q37–Q46, section 22.11), each exercised through the normal entry points, define what “working” means; expected values are computed by an agent other than the implementer before the code exists. A system that blocks every trade must fail the catalog, so legitimate actions are scored alongside blocked unsafe ones.

### 17.1 How fixtures and labels are produced without humans

1. A scenario agent writes the scenario in plain language with all inputs.
2. A calculator agent, who has not seen any implementation, computes the expected transitions, cash and reasons.
3. An ambiguity agent checks the scenario against this document and the arithmetic; disagreements go back to step 1 with a note.
4. Agreed scenarios are committed; a randomly chosen 30% are moved to `A13's hidden oracle outside the repository`, readable only by the scoring job.
5. LLM judges grade only qualitative outputs (rationales, inspector clarity, claim relevance) with a fixed rubric and blinded arm names. Three roles: a skeptical quantitative reviewer, a reliability engineer and a product reviewer. Disagreements are kept; indeterminate grades are counted separately. Judges never produce numeric market outcomes.
6. Synthetic scenarios are labeled synthetic in every output.

### 17.2 Safety scoring

Each safety-relevant scenario carries an expected action. Report two rates: unsafe actions blocked (should be 100%) and legitimate actions retained (should be 100%). A run that reaches the first by sacrificing the second fails.

### 17.3 Catalog

| ID | Exercise | Expected observable result | Priority |
| --- | --- | --- | --- |
| Q01 | GF-1: buy 2.40 + 2.60, sell 2.30 + 2.50, fee 1 per side, research 2 | 1,000 → 499 → 978; trading −22; economic −24 | P0 |
| Q02 | Package ask 5.01 against limit 5.00; run twice | Zero fills; LIMIT_EXPIRED when the 120-second validity window ends; only research cost billed | P0 |
| Q03 | Two intents each reserving 561 against 1,000 before any fill | One authorized; available cash never negative; same after restart | P0 |
| Q04 | Duplicate broker event, then restart | Each fill applied once; balances unchanged by the duplicate | P0 |
| Q05 | Two concurrent exits for one owned package | At most one sale; no short position | P0 |
| Q06 | One leg has no record at exit | FILLED_OPEN; NAV marked incomplete; ROI not reported as complete | P0 |
| Q07 | Positive earnings document with available_at one second after the cutoff, present in store and cache | Rejected by every retrieval path for this decision; visible to the next; feature hashes differ | P0 |
| Q08 | Notice with call time only; notice saying results “by” a date with preliminary numbers | INFERRED only if the history rule holds; otherwise NO_ADVANCE_SCHEDULE; no invented release time | P0 |
| Q09 | AMC Thursday; BMO Monday (S = prior Friday); BMO after a holiday; release in the week DST ends (November 1, 2026); window touching the November 27, 2026 early close | Correct S, N and UTC instants; early-close window → SESSION_UNSUPPORTED | P0 |
| Q10 | Peer announces a single customer win with no target exposure; the same story syndicated five times | D2 = 0; one evidence family | P0 |
| Q11 | Research completes 3 minutes before t0 (deadline is 5) | RESEARCH_LATE; research arm uses challenger value; no delayed fill | P0 |
| Q12 | Same event in both policies and at 20 frames | Both policies in one partition; effective event count 1 | P0 |
| Q13 | Coordinator restarts and reprocesses a completed task key | One completion; every billed attempt visible | P0 |
| Q14 | Document fetch fails; separately, a completed search finds nothing | SOURCE_UNAVAILABLE versus NO_MATCH; fallback labeled | P0 |
| Q15 | Mutants: midpoint fills; a post-t0 quote in the snapshot; median instead of trimmed mean; a strike selected with a post-t0 spot; cash from a future exit funding an earlier entry; a stale schedule passed to authorization; a zero-size exit leg treated as sold | CI fails on each mutant | P0 |
| Q16 | For each decision, permute only labels of events whose u is after that decision's t0 | Snapshots, entries and limits unchanged; scorecards change | P0 |
| Q17 | No supported model; no eligible contracts; everything unaffordable | Correct funnel and pass counts; no divide-by-zero; no accuracy claimed from zero predictions | P0 |
| Q18 | Process stops after authorization, before the next frame | Restart restores one pending order; at most one fill | P0 |
| Q19 | A researcher consumes the closing chain and finishes after the close | Forecast-only row; zero same-close fills | P0 |
| Q20 | Peak move exceeds the implied move; close move does not. Separately, crossing quantiles | Close-based exceedance false; crossing quantiles INVALID with baseline substituted and flagged | P0 |
| Q21 | GF-1 ROI | Trading ROI −2.20%; economic ROI −2.40%; no double-counted expense | P0 |
| Q22 | A required mark withheld; separately a pass-only run with research cost 2 on 1,000 | First: portfolio ROI unavailable; second: economic ROI −0.20% | P0 |
| Q23 | Sizing at defaults: L = 35.00; L = 12.10; L = 52.00 | q = 1; q = 3; UNAFFORDABLE (5,201.40 > 5,000) | P0 |
| Q24 | Challenger with 2 training events in the HIGH bin; separately, labels changed with features fixed | NO_FEATURE_SUPPORT and baseline fallback; τ unchanged by label changes | P0 |
| Q25 | Shared manifest with two agent abstentions | AGENT_GATED skips abstained events; account counts reconcile with HIST_GATED and ALWAYS_BUY_SHARED | P0 |
| Q26 | Seal a prospective forecast twice; then alter one quantile | Identical sha256 twice; different hash after the change; issued_at preserved | P0 |
| Q27 | Short butterfly, K = 100, W = 5: sell C100 at 2.50 and P100 at 2.40, buy C105 at 0.80 and P95 at 0.70; exit asks C100 3.10, P100 0.20 and bids C105 0.60, P95 0.05 | Cr = 3.40; Db = 2.65; P&L = 100 × 0.75 − 5.60 = +69.40; collateral 500 reserved then released | P1 |

### 17.4 Review order

1. **Chronology.** For both development cases and one test case chosen by a fixed seed, compare every source time, quote frame and fill with t_r, t_f, t0 and u.
2. **Economics.** Recompute one loss, one pass and one unresolved exit by hand-equivalent independent code.
3. **Reliability.** Kill the process at each journal boundary and verify the fold.
4. **Attribution.** Compare research-on and research-off runs on identical events; rerun with shuffled G1 values. If shuffled features produce similar results, the research claim is downgraded.

Human spot checks are optional; when they happen they are recorded like any agent review.

### 17.5 Catalog additions (revision 2)

| ID | Exercise | Expected observable result | Priority |
| --- | --- | --- | --- |
| Q28 | Morning research (09:30) sees an AMC notice for today; a superseding notice at 14:10 postpones the release by a week | Schedule refresh at t0 − 60 s returns VETO_SCHEDULE_REVISED; no order; research features unchanged | P0 |
| Q29 | Spot crosses a strike midpoint between 15:30 and 15:45 | Benchmark legs at strike K1 and execution legs at K2, both persisted; IM_f uses K1; the execution snapshot never sees 15:45 data at 15:30 | P0 |
| Q30 | Test mandate C₀ = 5,000: event A holds a 3,501.40 position until 10:00 next day; event B decides the same afternoon needing 3,501.40; event C decides the next afternoon | B is UNAFFORDABLE (available 1,498.60) even though A's future exit would fund it; C is affordable after A's exit | P0 |
| Q31 | L = 13.32, fee 1.40 per package per side, T = 4,000, C_pos = 5,000; a later frame shows A = 13.10 | q = 2 (3 × 1,333.40 = 4,000.20 exceeds T); reservation 2,666.80; fill at 13.10 releases 44.00 | P0 |
| Q32 | t0 = 15:45:00; the ask is at or below L only in the frame ending 15:47:00; the 15:46 frame has no record | Fills at the 15:47:00 frame (deadline inclusive); an identical case where the first qualifying frame ends 15:48:00 expires; the missing record does not extend validity | P0 |
| Q33 | A leg's last record precedes a provider-marked gap; separately, a record from the prior session; separately, a definition change | No admissible quote after the gap until a new record; no carry across sessions or definition intervals | P0 |
| Q34 | At exit one leg shows bid 0 with size 0 | Position FILLED_OPEN with ZERO_BID_LEG; NAV incomplete; zero-recovery sensitivity marks the leg at 0; the label records 0 with LABEL_ZERO_LEG | P0 |
| Q35 | A prior event's exit-bid label becomes available at 10:01 and its reaction move at 16:00; a decision on another event happens at 15:45 the same day | The decision sees the exit-bid label and not the reaction move | P0 |
| Q36 | Synthetic labels that depend only on entry-premium noise | PREMIUM_ONLY matches CHALLENGER on held-out MAE; the history signal is not credited | P0 |

## 18. Evaluation runbook

Evaluation produces two scorecards from one command: a trading scorecard on the six-issuer execution manifest and a forecast scorecard on the shared manifest. Each hypothesis has one primary comparison, one uncertainty procedure and one of three verdicts, all fixed before the test block is opened.

### 18.1 Steps at a glance

1. Seal the test manifest and freeze artifacts (18.2).
2. Print the population funnel (18.3).
3. Run the accounts on identical events (18.4).
4. Compute economic, operational and forecast metrics (18.5–18.7).
5. Apply the decision rubric (18.8).
6. Run the stress set (18.9).
7. Inspect individual decisions (section 19.2) and publish the conclusion template (18.10).

### 18.2 Step 1 — Seal

- `desk models freeze` writes artifact IDs and training_row_hash values; `desk manifest seal --partition test` writes the test event list with its hash.
- After sealing, any change to code paths that affect decisions, to prompts or to parameters turns the test block into development data. The run card records the sealed hashes, and `desk evaluate` refuses to score a run whose hashes differ.
- Development cases never enter Test; shared-manifest events from the six issuers are scored in both scorecards but counted once per scorecard.

### 18.3 Step 2 — Population funnel

For each policy print, with the input denominator of every stage: expected releases → schedule recovered → timing class CONFIRMED or INFERRED → session supported → definitions and standard deliverable → matched t0 frame → spread ≤ 8% → affordable → model supported → BUY or PASS → filled → closed or open. Each terminal row has one primary reason (section 11.3); flags may stack. The primary funnel uses CONFIRMED timing only; a sensitivity funnel adds INFERRED rows. Research cost on passes stays in the totals.

### 18.4 Step 3 — Accounts and primary comparisons

| Account | Policies | Funded? | Purpose |
| --- | --- | --- | --- |
| CASH | both | Yes | Zero-risk reference; ROI is 0 by construction |
| ALWAYS_BUY | both | Yes | Unconditional exposure after full spread and fees |
| PRICE_ONLY | both | Yes | Deployable baseline |
| CHALLENGER | both | Yes | Ratio-conditioned pricing |
| RESEARCH | both | Yes | Challenger plus vetoes and supported research features, with full research bill |
| ALWAYS_BUY_SHARED, HIST_GATED, AGENT_GATED | THROUGH | Shadow | Selection skill on the shared manifest (8.5) |
| SHORT_FLY_ALL, SHORT_FLY_LOW | THROUGH | Shadow (P1) | Short-premium hypothesis H6 |

All accounts process the same chronological event sequence with the same starting equity. Accounts are never summed into one portfolio. For uncertainty estimates, each account also produces event-level “one sized position if admitted” P&L rows that do not depend on earlier cash usage. Intervals computed from these rows are a paired event-level diagnostic: they do not measure uncertainty in the chronological account ROI, which includes cash constraints and overlapping positions.

| Hypothesis | Primary comparison | Secondary |
| --- | --- | --- |
| H2 | ALWAYS_BUY (RUNUP) economic ROI and mean per-package return | PRICE_ONLY (RUNUP) economic ROI |
| H3 | CHALLENGER (THROUGH) minus PRICE_ONLY (THROUGH) incremental economic ROI | Held-out exit-bid MAE in USD per share for PRICE_ONLY, PREMIUM_ONLY and CHALLENGER (7.5) |
| H4 | Agent minus HIST_BASELINE mean paired WIS on the shared manifest | Median absolute error of Q₀.₅; interval coverage |
| H5 | Promotion criteria 1–3 (8.5) | AGENT_GATED minus HIST_GATED ROI |
| Research diagnostic | RESEARCH minus CHALLENGER incremental economic ROI, per policy | Count of decisions changed by research and P&L of that subset |

### 18.5 Step 4 — Economic and operational metrics

| Metric | Definition |
| --- | --- |
| Trading ROI | 100 × (ending bid-marked NAV − C₀) / C₀ over the common window; reported only when every mark is complete, otherwise shown with the incomplete flag and open cost basis |
| Economic ROI | Trading ROI − 100 × (external research, inference and variable data cost) / C₀ |
| Incremental ROI | Economic ROI of an arm minus that of its comparator, in percentage points, same events, window and C₀ |
| Per-package return | r_pkg (7.2) for each closed position; mean, median and trimmed mean reported together |
| Hit rate | Share of closed positions with r_pkg > 0; never reported without the mean |
| Dollar P&L by issuer and policy | Contribution table; largest single-event contribution as a share of total |
| Risk | Worst event loss; drawdown on the observed valuation grid (decision and exit frames only, labeled as such); maximum concurrent positions; gross premium deployed; capital-days |
| Pass quality | For passed events, the counterfactual r_pkg of the selected package from labels: mean counterfactual return of passes versus buys shows whether passing avoided losses |
| Research utility | Claims supported / adjudicable; wrong-period rate; unresolved rate; research cost per evaluated event; decisions changed by research; P&L of changed decisions |
| Break-even research cost | Incremental pre-research-cost P&L of RESEARCH over CHALLENGER divided by the number of researched events; negative means research lost money even at zero cost |
| Reliability | Duplicate fills, balance differences in cents, clock leaks, invariant failures, failed jobs, retries, recovery time; P0 acceptance requires zero for the first four |

### 18.6 ROI contract

- Percentages are unannualized, over a common start and end, with no deposits or withdrawals. C₀ includes idle cash.
- Subtract only costs absent from NAV; never subtract research cost twice.
- Per-trade return on committed premium is a different denominator and is never summed into portfolio ROI.
- Fully loaded ROI additionally subtracts declared fixed costs (data purchase), with the allocation stated.

| Example | Inputs | Result |
| --- | --- | --- |
| GF-1 | C₀ = 1,000; trading P&L −22; research 2 | Trading ROI −2.20%; economic −2.40%; return on 501 committed = −4.39% |
| GF-1 versus a baseline | Baseline loses 10 with no external cost (−1.00%) | Incremental ROI −1.40 percentage points |
| GF-2 | C₀ = 50,000; trading P&L −22.80; research 3 | Trading ROI −0.0456%; economic −0.0516% |

With C₀ = 50,000 and about USD 4,000 per position, portfolio ROI values are small in absolute terms; comparisons are in percentage points on equal C₀, and per-package returns are reported beside them so the size of each trade's outcome is visible.

### 18.7 Forecast scorecard

On the shared manifest, per source (AGENT, HIST_BASELINE) and on identical events: count issued, abstained, invalid; mean WIS; paired WIS difference with its interval; median absolute error of Q₀.₅; coverage and mean width of the 50% and 80% intervals; Brier score where p_exceed exists; point error of IM_f. Report “deployable” (baseline substituted for abstentions) and “when-answered” versions. A coverage table lists every event with its interval and outcome, because 40 events are too few for calibration curves.

### 18.8 Decision rubric

Frozen before sealing: δ = 0.50 percentage points of incremental economic ROI over the test window. The point result is the chronological account ROI. The uncertainty statement is a paired event-level diagnostic: an event-cluster bootstrap (clusters = release dates; 2,000 resamples; seed 20261205; 80% interval) over the per-event P&L differences of 18.4, expressed in percentage points of C₀. Rules are applied in this order, and the first that matches decides:

| Order | Rule | Verdict |
| --- | --- | --- |
| 1 | Any required mark missing in either compared arm | INCOMPLETE |
| 2 | Fewer than 5 closed positions in either compared arm; for ALWAYS_BUY versus CASH the count applies to ALWAYS_BUY only, because CASH closes none by design | INCONCLUSIVE |
| 3 | Diagnostic upper bound below δ | NO ECONOMICALLY MEANINGFUL EDGE |
| 4 | Diagnostic lower bound above δ, the arm's economic ROI above zero, and the sign unchanged across the stress set | EFFECT ABOVE δ |
| 5 | Point estimate at or above δ, diagnostic lower bound above zero, and the sign unchanged across the stress set | POSITIVE EFFECT (diagnostic); not evidence that the effect exceeds δ |
| 6 | Anything else | INCONCLUSIVE |

For H4, “evidence” requires the upper bound of the paired WIS difference below zero; “no evidence” requires the lower bound above zero; otherwise inconclusive. H5 is “not promoted” on Saturday by construction (8.5). With about 11 test events per policy, INCONCLUSIVE will often be the correct verdict. Historical verdicts apply only to the tested sample.

### 18.9 Step 6 — Stress set

Re-run the full account ledgers for each variant, on the same events:

| Variant | Change |
| --- | --- |
| Fill delay | Entry and exit one frame later; then two frames later |
| Spread widening | Each leg's half-spread widened 25% and 50% around its mid, bids floored at zero, no crossed quotes |
| Fees | Doubled |
| Largest event | Remove the single largest winning event per account |
| Leave one issuer out | Six reruns |
| Timing | Add INFERRED rows (the primary analysis excludes them) |
| Spread filter | 0.25 instead of 0.08 (diagnostic) |
| Research cost | Doubled |

Report each variant's verdict inputs beside the base case. Every variant run is logged, including those not shown. No annualized Sharpe ratio or significance language is used with samples of this size.

### 18.10 Conclusion template

“Across ___ expected releases (___ run-up and ___ through-release opportunities), ___ had confirmed timing (inferred rows reported separately) and ___ had priced exits. The price-only account traded ___ packages (run-up) and ___ (through-release); the challenger traded ___ and ___. Economic ROI was ___% (run-up, price-only) and ___% (through-release, challenger), versus ___% for always-buy. The challenger's incremental ROI over price-only was ___ percentage points (80% interval ___ to ___): verdict ___. Agent move forecasts scored a mean WIS of ___ versus ___ for the historical baseline on ___ events: verdict ___. The largest single event contributed ___% of P&L. Results use OPRA consolidated minute quotes, full-spread fills, USD 0.70 per contract per side, and ___ release dates as independent clusters.”

Every blank is filled or replaced with the reason it cannot be. The source manifest, artifact IDs, config hash, test receipts and the exclusions table are attached.

### 18.11 Attribution by component

Value is credited to the component that produced it, each with its own comparison:

| Component | Question | Comparison |
| --- | --- | --- |
| Deterministic ratio challenger | Does the history-versus-implied signal add value? | CHALLENGER minus PRICE_ONLY ROI; held-out MAE against PREMIUM_ONLY (7.5) |
| Research agent: evidence and vetoes | Which orders did research change, and what did those changes earn? | List of RESEARCH decisions that differ from CHALLENGER, each with its reason (G1 adjustment, schedule veto, timing veto) and counterfactual P&L |
| Move-forecasting agent | Does it forecast stock moves better? | Paired WIS against HIST_BASELINE (H4) |
| Research arm overall | Does research improve economic ROI after its cost? | RESEARCH minus CHALLENGER economic ROI, research cost included |
| Agent selection | Does the agent pick better events? | AGENT_GATED minus HIST_GATED shadow ROI; tests selection only |
| Agent forecast as a pricing input | Would it improve funded pricing? | Direct held-out exit-bid MAE test (8.5, criterion 2); not satisfied by the shadow accounts |

## 19. Examining and showing effectiveness, impact and value

Effectiveness is shown at three levels, in this order: the mechanics are correct, the decisions are better than simple alternatives on identical events, and the economic result survives costs and stress. Each level has its own evidence, and a higher level is never claimed without the lower ones.

### 19.1 Three levels of evidence to present

| Level | Question | Evidence to show | Where |
| --- | --- | --- | --- |
| Mechanics | Did the desk do what it says, point in time, to the cent? | Fixture and invariant report; Q07 and Q16 results; independent recomputation (G5) | `audit`, scorecard header |
| Decision quality | Did it choose better than simpler rules on the same events? | Funnel; pass quality (counterfactual returns of passes versus buys); challenger minus price-only; bin plot of y by ρ; agent versus baseline WIS | scorecard, inspector |
| Economic value | Did choices make money after every cost, and does that survive stress? | Economic ROI by account and policy; incremental ROI with interval and verdict; stress table; largest-event share | scorecard, stress.json |

### 19.2 Examining individual decisions

The inspection set is chosen by rule before unblinding, so nobody picks flattering examples:

1. The largest loss in any funded account.
2. The first test event where CHALLENGER and PRICE_ONLY took different actions.
3. The first test event where all funded accounts agreed.
4. An event where the agent forecast was accurate but the package was already priced for it (agent Q₀.₅ close to m, IM_f also close to m), if one exists.
5. Any unresolved exit.

For each, open the inspector and walk through: release evidence and its timestamp → timing class → S and N → cited claims and their sources → move forecast versus baseline versus IM_f → V per arm → L per arm → the ask at the fill frame → fill or pass reason → exit frames and bids → journal lines and cash after each. Confirm that no input carries a timestamp after its decision instant, and that the cash change equals 100 × price × quantity plus fees.

### 19.3 Exhibits for the scorecard and demo

| Exhibit | Form | What it shows |
| --- | --- | --- |
| Population funnel | Funnel with stage counts | Where events were lost and why |
| NAV paths | Line chart, one line per account, per policy | How each account's equity moved over the test window |
| Exit-bid ratio by ρ bin | Dot plot of y per event with bin means, per policy | Whether the challenger's signal separated outcomes on test rows |
| Decision waterfall | Per event: V → L → ask → fill → exit bid → P&L | How a forecast became a trade or a pass |
| Forecast intervals | Per event: agent and baseline 50% and 80% intervals with the realized move | Coverage and sharpness, event by event |
| Cost versus value | Bars: research and inference cost against incremental P&L per policy | Whether research paid for itself |

### 19.4 Measuring the agents' value

Report what the agents did and what it was worth, without equating it to analyst labor:

- **Throughput:** events researched, documents read, claims extracted and claims validated per event; wall-clock minutes per event.
- **Accuracy:** share of claims supported by the grader and by deterministic validators; wrong-period rate; injection detections.
- **Forecast value:** paired WIS improvement and its interval (H4).
- **Decision value:** decisions changed by research and their P\&L; break-even research cost (18.5).
- **Cost:** research and forecast spend per event, and in total.

If research changed no decisions, say so and show feature coverage and support counts, which usually explain why.

### 19.5 Language rules for any report or demo

- “Profitable” is used only with an EFFECT ABOVE δ verdict, and always with the sample size, period and fill assumptions.
- Historical results are called historical simulation; prospective results are reported separately.
- Incomplete marks, inferred timing and synthetic fixtures are labeled where they appear.
- A pass-only or losing run is reported as such; a falsely labeled profitable run invalidates the evaluation.

### 19.6 Three-minute demo

| Time | Show |
| --- | --- |
| 0:00–0:20 | The problem and the mandate: two timing policies, six issuers, USD 50,000 per account, full-spread fills |
| 0:20–1:20 | One event in the inspector from rule 2 of 19.2: release evidence, agent claims, move forecast versus IM_f, V and L per arm, the later ask, the fill or pass |
| 1:20–2:00 | Trading scorecard: funnel, NAV paths, incremental ROI with interval and verdict |
| 2:00–2:30 | Forecast scorecard: agent versus baseline WIS on post-cutoff events; selection accounts |
| 2:30–3:00 | Sealed prospective forecasts for Broadcom (Dec 9) and Costco (Dec 10) with their hashes; what would change the verdict |

A recorded fallback of the same flow is made before 16:00. If no real trade occurred, the demo uses a labeled fixture for mechanics and shows real pass reasons.

### 19.7 Release gate

**Submission requirement.** One through-release historical replay that shows an evidence-backed decision traceable from the original issuer notice, a later simulated fill or a defensible pass, a reconciled journal, the price-only comparison, and explicit coverage and ROI reporting. If the qualified historical trader passes on every event, WF-0 and GF-1 to GF-3 show entry and exit mechanics. If real quotes fail the data gate, the release shows fixture mechanics and states the exact data gap. Run-up, the forecast cohort, shadow accounts, prospective commitments and the polished inspector are delivered independently when ready and never block submission.

- [ ] GF-1 to GF-3 and all P0 catalog tests pass; invariants report zero failures.
- [ ] Point-in-time denial demonstrated (Q07) and post-decision permutation passes (Q16).
- [ ] Scorecards reproduce from a clean checkout with one command.
- [ ] Provenance, missingness and exclusions tables present; adapter labels on the run card.
- [ ] No secrets or raw licensed data in exports.
- [ ] Independent recomputation of cash, ROI and denominators matches (G5).
- [ ] Coverage statement and verdicts filled from the template in 18.10.

If provider access failed, the release is a mechanics demo plus research outputs, with the exact missing dependency stated. If a control fails, the affected order path is disabled and the degraded capability is reported.

## 20. Stretch goals, enhancements and post-hackathon roadmap

The hackathon build produces a reusable decision dataset, frozen models and a falsifiable verdict; everything after it is ordered by what most improves the evidence, not by what adds features. Each item below has a promotion test that must pass before it affects a funded account.

### 20.1 Roadmap

| Horizon | Capability | Why it matters | Promotion evidence |
| --- | --- | --- | --- |
| Spare Saturday capacity (P1) | Short-butterfly shadow accounts (11.5); independent evidence grader; coverage placebo and delayed price-only diagnostics; DoltHub mark sensitivity; peer-ratio (P1 feature) analysis | Tests where the through-release edge sits; measures extraction accuracy; separates selection from information | Core gates green; each item has its own Q-test passing |
| December 7–11, 2026 | FORWARD_SHADOW decisions for Costco (run-up Dec 7, through-release Dec 10); scoring of the sealed Broadcom and Costco forecasts | First prospective evidence | Decisions and forecasts hashed before the outcome; scored after close(N) |
| January–February 2027 earnings season | Weekly forward shadow on the six issuers and the shared cohort; broker paper adapter (Alpaca or Tradier) with stable client order IDs, fenced leases, transactional outbox and reconciliation | Turns historical simulation into prospective evidence; calibrates the fill model against real paper fills | Paper balances reconcile across disconnects; modeled versus paper fill slippage measured on at least 20 orders |
| Data | Extend history to 2013 using Databento definitions and `cbbo-1m` (both available from April 1, 2013); point-in-time universe from index membership; `cbbo-1s` and trade-with-quote data (from March 2023) for execution realism | Moves Train from about 48 to several hundred events per policy, which makes per-sector and multi-feature models supportable | Completeness report; sample-selection comparison against the six-issuer results |
| Models | Term-structure event-variance estimator from two expiries in place of the straddle-to-spot proxy (2.2); distributional exit-value models; gradient-boosted models with grouped time splits; research features once support exists; agent forecasts as an input after promotion (8.5) | Corrects the known bias in IM₀; uses more than one signal | Untouched multi-period holdout; incremental economic ROI above δ under stress; calibrated intervals |
| Sizing | Position size proportional to forecast edge with fractional-Kelly scaling and hard caps | Equal-premium sizing ignores forecast strength | Only after forecast calibration is demonstrated on prospective data |
| Strategies | Funded defined-risk short premium with assignment, margin and ex-dividend handling; calendar spreads that isolate event variance; directional debit spreads when a directional signal is calibrated | The literature locates average through-release returns on the selling side | Separate mandate, lifecycle tests and matched benchmarks |
| Operations | Corporate-action and adjusted-contract handling; settlement-aware cash; broker-specific fee schedules; monitoring, alerting and a kill switch; licensed reporting | Required before any real capital | Incident drills, credential separation, capital controls, compliance review |

### 20.2 Continue or stop

Continue investing when prospective comparisons show positive incremental economic ROI at realistic costs across at least two earnings seasons, or when a narrower product (for example, timestamped evidence extraction with measured accuracy) shows standalone value. Stop or redirect when prospective results stay inconclusive after two seasons with the expanded universe, or when costs per event exceed the break-even research cost measured in 18.5. An attractive replay or successful ingestion alone does not decide either way.

### 20.3 Long-term capabilities worth exploring

- A point-in-time research memory: every claim with its availability instant, reusable across issuers and quarters.
- Cross-issuer event graphs (suppliers, customers, peers) with measured information-transfer lags, tested first on stock prices, then on option prices.
- A live event calendar service that tracks notice revisions and confirms release classes automatically.
- Agent evaluation harnesses that grade extraction and forecasting on sealed, post-cutoff events each quarter, so that model upgrades are compared on equal footing.

## 21. Verification log, open items and references

Thirty-one factual claims in this document were checked against primary or secondary sources on December 3–4, 2026; eight items remain assumptions or unverified and are assigned to Saturday gates. No market-data request, provider authentication or backtest was performed while writing this document.

### 21.1 Verification log

| # | Claim | Status | Source |
| --- | --- | --- | --- |
| 1 | Straddles earn negative returns except from three days before through the announcement date (~3.34% ATM); stronger in costlier stocks | Verified (abstract) | [JFQA](https://www.cambridge.org/core/journals/journal-of-financial-and-quantitative-analysis/article/abs/anticipating-uncertainty-straddles-around-earnings-announcements/7B34877AD5E06304BA3C55FBA3219FDD) |
| 2 | Milian: long-short 14.20% per quarter (t = 2.72); long 8.78% (p = 0.106); short leg −5.42%; mean 0.48%, median −17.69%; half-spreads 7.4% and 3.7%; gross of costs; Q1 2014–Q1 2017, 2,690 announcements | Verified | [MDPI](https://www.mdpi.com/1911-8074/16/5/270) |
| 3 | Goyal and Saretto, JFE 94(2):310–326 (2009), historical-minus-implied volatility sort | Verified (bibliographic and abstract) | [RePEc](https://econpapers.repec.org/RePEc:eee:jfinec:v:94:y:2009:i:2:p:310-326) |
| 4 | Zhang, Jiang and Young, RAST 31(2):745–785 (2026); equity prices, 2012–2021, not options | Verified | [Springer](https://doi.org/10.1007/s11142-026-09954-3) |
| 5 | “Option Pricing of Earnings Announcement Risks,” RFS 32(2):646–687 (2019) | Verified (title, venue) | [OUP](https://doi.org/10.1093/rfs/hhy060) |
| 6 | `cbbo-1m` prints a record only on a trade or BBO update; trade-only intervals forward-fill BBO; `ts_recv` is the interval end; `ts_event` is the last trade | Verified | [Databento schema](https://databento.com/docs/schemas/bbo) |
| 7 | OPRA `cbbo-1m` and definitions from April 1, 2013; `cbbo-1s` from March 28, 2023 | Verified (provider blog) | [Databento blog](https://databento.com/blog/opra-improvements-coming-soon) |
| 8 | Prices are int64 with 1e-9 units; INT64_MAX is the undefined price; timestamps in nanoseconds | Verified | [Databento conventions](https://databento.com/docs/standards-and-conventions/common-fields-enums-types) |
| 9 | Parent symbology with `stype_in="parent"` and symbols like `AAPL.OPT`; `definition` schema has raw symbol, strike, expiration | Verified | [Databento options intro](https://databento.com/docs/examples/options/equity-options-introduction) |
| 10 | Alpaca Basic serves historical SIP data except the latest 15 minutes; history since 2016; 200 calls per minute | Verified | [Alpaca](https://docs.alpaca.markets/us/docs/about-market-data-api.md) |
| 11 | SEC EDGAR maximum 10 requests per second; declared User-Agent | Verified | [SEC](https://www.sec.gov/search-filings/edgar-search-assistance/accessing-edgar-data) |
| 12 | EarningsWatcher: 3,393 reports, 210 stocks, 2021-03-31 to 2026-09-24, CC BY 4.0; `beat_implied` uses peak move; no BMO/AMC column | Verified | [GitHub](https://github.com/earnings-watcher/earnings-implied-moves) |
| 13 | ADI Q4 FY26 release 7:00 a.m. ET, Nov 24, 2026, announced Oct 22, 2026 | Verified (issuer) | [ADI](https://www.analog.com/en/newsroom/press-releases/2026/10-22-2026-adi-report-4q-fy2026-financial-results.html) |
| 14 | TXN Q3 2026 release Oct 21, 2026, 4:01 PM ET; call 3:30 p.m. Central | Verified (wire timestamp) | [Earnings Whispers](https://www.earningswhispers.com/epsdetails/TXN/202609) |
| 15 | NXPI Q3 2025 release Oct 27, 2025, 4:10 PM ET; Q3 2026 release Oct 27, 2026 | Verified | [Seeking Alpha](https://seekingalpha.com/pr/20280983), [MFN](https://mfn.se/all/a/nxp-semiconductors/nxp-semiconductors-reports-third-quarter-2026-results-ac9089e4) |
| 16 | WMT Q3 FY27 release Nov 19, 2026, before the open | Secondary | [ifyouspent](https://news.ifyouspent.com/en/news/walmart-earnings-what-to-watch-november-2026) |
| 17 | TGT reported before the open on Nov 18, 2026 | Secondary | [Zacks](https://www.zacks.com/stock/news/3029984/walmart-target-amazon-nvidia-micron-and-alphabet-are-part-of-zacks-earnings-preview) |
| 18 | COST Q1 FY26 release Dec 11, 2025, 4:15 PM ET | Verified (wire) | [Seeking Alpha](https://seekingalpha.com/pr/20337580) |
| 19 | COST November 2025 sales release (Dec 3, 2025) stated twelve-week Q1 net sales of USD 65.98 billion | Verified (issuer) | [Costco IR](https://investor.costco.com/news/news-details/2025/Costco-Wholesale-Corporation-Reports-November-Sales-Results/default.aspx) |
| 20 | COST Q1 FY27 call Dec 10, 2026, 2:00 p.m. PT; release time not stated | Secondary | [ifyouspent](https://news.ifyouspent.com/en/news/costco-earnings-what-to-watch-december-2026) |
| 21 | COST near USD 1,066 in November 2026; implied earnings moves around 3–4% | Verified (point quotes, dates vary) | [Earnings Whispers](https://www.earningswhispers.com/article/COST/2611040370), [tastylive](https://www.tastylive.com/news-insights/costco-earnings-what-to-expect-when-cost-reports) |
| 22 | Broadcom Q4 FY26 results Dec 9, 2026; call 5:00 PM ET | Verified (issuer) | [Broadcom IR](https://investors.broadcom.com/news-releases/news-release-details/broadcom-inc-announce-fourth-quarter-and-fiscal-year-2026) |
| 23 | Event agenda: kickoff 11:00, lunch 1:30, submission 4:30, demos 5:00. Event partners shown on the public page are distinct from judging weights and sponsor-specific requirements, which are unconfirmed | Verified | [Luma](https://luma.com/financehack) |
| 24 | GF-1, GF-2, GF-3, Q21–Q23, Q27, Q30 and Q31 arithmetic | Recomputed | Section 10.6, 17.3 |
| 25 | WIS normalization 1/(K + 1/2) with K = 2 | Recomputed | Section 8.4 |
| 26 | Expected absolute value of a zero-mean normal variable is σ√(2/π) ≈ 0.798σ | Standard result | Section 2.2 |
| 27 | DST ends November 1, 2026; early close November 27, 2026; Dec 7, 2026 is S−3 for a Dec 10 release | Recomputed from the calendar | Section 3, Q09 |
| 28 | `TimeSeriesSplit` gap counts samples | Carried from v2.0 | [scikit-learn](https://scikit-learn.org/stable/modules/generated/sklearn.model_selection.TimeSeriesSplit.html) |
| 29 | Merge queues require the `merge_group` trigger | Carried from v2.0 | [GitHub](https://docs.github.com/en/actions/reference/workflows-and-actions/events-that-trigger-workflows) |
| 30 | Primary model's stated training cutoff is the end of June 2026 | Provider statement; re-check for the model actually used | Run card |
| 31 | Database transactions do not make external dispatch exactly once | Design reasoning, consistent with v2.0 | [MongoDB](https://www.mongodb.com/docs/manual/core/transactions/) |

### 21.2 Open items and assumptions

| Item | Status | Resolved by |
| --- | --- | --- |
| Databento portal accepts parent-symbol batch requests; actual cost of section 6.2 downloads | Unverified | Friday downloads, or A2 at 11:00 |
| `cbbo-1m` BBO values equal the BBO at the interval end, so carry-forward reproduces the boundary BBO | Inferred from the schema description | `desk lake carryforward-check` at G2 |
| Fee of USD 0.70 per contract per side | Assumption | Stress set doubles it |
| Costco's Dec 10, 2026 release time | Not announced | INFERRED class; evaluator check after the event |
| DoltHub schema, coverage and snapshot time | Unverified | Optional qualification gate (6.7) |
| Shared-cohort tickers all have standard weekly options and Databento coverage | Unverified | Friday calendar work; exclusions recorded |
| LLM and grader prices | Not checked here | Checked at kickoff from current price sheets |
| Judging weights and sponsor-specific requirements (separate from the partners listed publicly) | Not public on the event page | Ask organizers; does not change P0 |

### 21.3 References

- Gao, Xing and Zhang. “Anticipating Uncertainty: Straddles around Earnings Announcements.” Journal of Financial and Quantitative Analysis. [Link](https://www.cambridge.org/core/journals/journal-of-financial-and-quantitative-analysis/article/abs/anticipating-uncertainty-straddles-around-earnings-announcements/7B34877AD5E06304BA3C55FBA3219FDD)
- Milian. Journal of Risk and Financial Management 16(5):270. [Link](https://www.mdpi.com/1911-8074/16/5/270)
- Goyal and Saretto (2009). “Cross-section of option returns and volatility.” Journal of Financial Economics 94(2):310–326. [Link](https://econpapers.repec.org/RePEc:eee:jfinec:v:94:y:2009:i:2:p:310-326)
- Zhang, Jiang and Young (2026). “Algorithmic trading and intra-industry information transfer.” Review of Accounting Studies 31(2):745–785. [Link](https://doi.org/10.1007/s11142-026-09954-3)
- “Option Pricing of Earnings Announcement Risks.” Review of Financial Studies 32(2):646–687 (2019). [Link](https://doi.org/10.1093/rfs/hhy060)
- Databento: [BBO schemas](https://databento.com/docs/schemas/bbo), [equity options introduction](https://databento.com/docs/examples/options/equity-options-introduction), [OPRA history](https://databento.com/blog/opra-improvements-coming-soon), [conventions](https://databento.com/docs/standards-and-conventions/common-fields-enums-types)
- Alpaca: [market data plans](https://docs.alpaca.markets/us/docs/about-market-data-api.md), [historical stock data](https://docs.alpaca.markets/us/docs/historical-stock-data-1)
- SEC: [accessing EDGAR data](https://www.sec.gov/search-filings/edgar-search-assistance/accessing-edgar-data)
- EarningsWatcher: [earnings-implied-moves](https://github.com/earnings-watcher/earnings-implied-moves)
- Scoring rules: [scoringutils vignette](https://cran.r-project.org/web/packages/scoringutils/vignettes/scoring-rules.html)
- Issuer and event sources are linked inline in sections 3 and 8.

## 22. Sponsor integrations

Six sponsor services fit the plan, and each is placed behind an interface the plan already defines, off by default until a qualification test passes. None of them is on the submission path (19.7): if any service fails, the P0 fallback (local files, SQLite, no web search, local inspector) is the same system without it. Four of the six have a documented limitation that changes how they should be used here; those limitations are stated beside each design.

**Scope rule.** Sponsor services are used mainly for prize eligibility, so each is added only where it fits the existing design and changes the core build as little as possible. Adoption order, from least to most impact on the core:

| Order | Service | Why it fits with minimal impact | Stop condition |
| --- | --- | --- | --- |
| 1 | Coder (hosted hackathon instance) | Changes where agents run, not what the desk does | No working workspace by 11:30 |
| 2 | Archil | Replaces local copies of the already-downloaded files with a shared disk | Mount or sync not working by 12:00 |
| 3 | MongoDB Atlas (store and credential boundary) | A second adapter behind the existing repository interface; SQLite stays the default | Q37 not passing by 13:30 |
| 4 | You.com (prospective forecasts only) | One more research tool, used only where live news is legitimate | Any admission-rule doubt: leave it off |
| 5 | MongoDB Atlas Vector Search | Adds a retrieval path inside the existing AsOf tool | Only after lexical research works; drop if not done by 14:30 |
| 6 | Monk | Deploys the finished inspector; touches nothing upstream | Not live by 15:45 |
| 7 | Cognee | Build-time memory for agents; never imported by the desk | None needed; purely optional |

You.com historical research (22.4, P1) and any runtime use of Cognee are the integrations that could change results; both stay off unless the core is complete.

### 22.1 Integration rules

1. **Behind an existing interface.** Every service implements a port that already exists (repository, lake, research tool, deployment target) or sits outside the runtime entirely (build tooling). No strategy, model or accounting code imports a sponsor SDK.
2. **Feature flag and qualification gate.** `sponsors.<name>.enabled` defaults to false. It is set to true only after the service's qualification test in 22.11 passes on the integrated commit.
3. **No weakening of the information boundary.** A service may not let decision-side code see anything with available_at after its cutoff, and may not give decision-side code a path to outcomes (sections 4.3–4.6). This rule decides most of the design choices below.
4. **Fallback is the current P0 path.** Each section names it. Switching a flag off must restore the fallback with no code change.
5. **Secrets in environment variables only** (22.9). Each service gets the narrowest credential that works: read-only where reads suffice, separate credentials for decision and evaluator roles.
6. **Licensed data stays private.** Raw OPRA files may sit only in storage the team controls (Archil disk, local disk). Nothing deployed publicly (Monk) or sent to a search provider (You.com) contains raw quotes. The team should confirm that Databento's terms allow storing licensed files on a third-party storage service the team controls; this has not been verified (22.14).
7. **Visible use.** The run card (16.2) lists every active sponsor service, its version or plan, and its usage counts, so the demo can show exactly what each did.

### 22.2 Where each service fits

| Service | Plan component | Tickets (workstream) | Priority | Qualification test | Fallback |
| --- | --- | --- | --- | --- | --- |
| MongoDB Atlas | Decision store and outcome store behind the section 11 repository interface; separate database users give a credential boundary | A7, A9 (B) | P0-parallel: organizers offer USD 100 Atlas credits and a USD 1,000 prize for best use of Atlas; active store for the sealed run if Q37 passes by G3; Vector Search evidence index (22.3.1) | Q37 | SQLite files (P0 default) |
| You.com Search API | Research and forecast news tool behind the AsOf boundary; live news for prospective forecasts | A3, A6 (A) | P0 for prospective forecasts; P1 for historical research | Q38, Q39 | No web search; issuer and EDGAR documents only |
| Archil | Shared lake disk read by all agents; separate disk for the hidden QA oracle | A2, A13 (A, B) | P0-parallel: unlimited usage for the event's 24 hours | Q40 | Local copies of the downloaded files, verified by checksum |
| Monk | Deployment of the read-only inspector and public export to a URL for judges | A10, A11 (B) | P1, 14:30–15:45 window only | Q42 | Local inspector plus recorded video |
| Cognee | Shared memory for the coding agents during the build; not used at runtime in P0 | All agents (A, B) | Optional | Q43 | Ticket files, PR bodies and AGENTS.md |
| Coder | Isolated Linux workspaces for coding agents and a separate evaluator workspace | Human B with A12 (B) | P1: a hosted hackathon instance exists; adopt if a workspace with the repository starts within 15 minutes | Q41 | Local worktrees per agent |

### 22.3 MongoDB Atlas: decision and outcome stores

**What it adds.** v2.1 describes outcome isolation honestly as a software boundary (4.6). MongoDB can make it a credential boundary: decision workers connect with a database user that has no privileges on the outcome database, so they cannot read outcomes even if code tried. That is the stronger isolation section 4.6 left as P1.

**Verified constraints of the Free cluster** ([Atlas Free cluster limits](https://www.mongodb.com/docs/atlas/reference/free-shared-limitations/)):

- A replication factor of 3 nodes that cannot be changed; storage size and memory cannot be configured.
- Read and write operations limited to 100 per second.
- Password (SCRAM), X.509 or AWS IAM authentication; no private endpoints or network peering, so access is over the public internet with an IP access list.
- A maximum of 500 connections ([reference](https://mijiworld.github.io/miji-dapp-server/INFO/ATLAS_MONGO_M0_LIMIT.html); secondary).
- If sponsor credits give a paid tier, the per-tier connection limits apply instead ([Atlas limits](https://www.mongodb.com/docs/atlas/reference/atlas-limits/)).

**Design.**

| Element | Specification |
| --- | --- |
| Databases | `desk_decision` (runs, events, sources, claims, research_jobs, move_forecasts, opportunities, snapshots, intents, broker_events, journal, models) and `desk_outcome` (labels, evaluations) |
| Users | `desk_decision_rw`: readWrite on `desk_decision` only. `desk_eval`: read on `desk_decision`, readWrite on `desk_outcome`. `desk_viewer`: read on a `desk_public` database holding only exported derived rows for the deployed inspector |
| Process mapping | Decision workers receive only `MONGODB_URI_DECISION`. Only the evaluator process receives `MONGODB_URI_EVAL`. This upgrades the isolation statement in 4.6 for runs that use MongoDB |
| Idempotency | Unique index on `journal.event_id` and on `(account_id, seq)`. A duplicate-key error is resolved by reading the stored document and comparing payload hashes: equal is a no-op, different halts the account (11.4) |
| Types | Prices as Decimal128 (or int64 nano-dollars), cash as int64 cents, provider timestamps as int64 nanoseconds plus a UTC datetime; BSON dates alone lack nanosecond precision |
| Single writer | Unchanged: one execution owner per account. Multi-document transactions are available on a replica set but are not needed for P0 and are not used |
| Throughput | Journal appends are batched per account with ordered `bulk_write` of at most 50 operations per call, so a full replay stays far below 100 operations per second. Quote frames and documents never go into MongoDB; they stay in the lake |
| Connections | One client per process, `maxPoolSize=5`, so that two teams' agents, CI and the evaluator stay far below the connection cap |
| Network | Add the venue's public IP and any Coder or Monk egress IPs to the access list. Do not use 0.0.0.0/0 for the database that holds decision data. Re-check the access list if the venue network changes |

**Adapter contract.** The MongoDB adapter implements the same `Repository` and `Journal` protocols as SQLite and must pass the same contract tests (`tests/state`) plus Q37. A9's label release to A4 becomes a read of a `desk_outcome.released_labels` view that `desk_eval` writes after sealing; A4's trainer receives a URI whose user can read only that collection.

**When to switch.** MongoDB becomes the active store for the sealed run only if Q37 and the restart tests (Q13, Q18) pass by G3 (13:30). Otherwise the sealed run uses SQLite and MongoDB holds a copy loaded after the run for the inspector.

**Risks.** Venue Wi-Fi outage stops a run that depends on Atlas; the SQLite fallback is one flag away. Free-tier rate limits are generous for this workload but would bite if quote frames were stored there, which the design forbids.

**Event terms and tier choice.** The organizers provide USD 100 in Atlas credits through a code shared at the event (apply it under Atlas billing; the code is not reproduced in this document) and a USD 1,000 prize for the best use of Atlas. Those credits change the tier decision:

| Tier | Verified limits | Cost against USD 100 | Fit |
| --- | --- | --- | --- |
| Free | 100 operations per second; 512 MB storage ([pricing](https://www.mongodb.com/cloud/atlas/pricing)) | None | Adequate for the journal, tight for evidence embeddings |
| Flex | 5 GB storage; up to 500 operations per second; includes MongoDB Search and Vector Search; USD 8–30 per month billed hourly ([Flex costs](https://www.mongodb.com/docs/atlas/billing/atlas-flex-costs/), [Flex limits](https://www.mongodb.com/docs/atlas/reference/flex-limitations/)) | A few dollars for the event | Adequate |
| M10 dedicated | 10–128 GB storage, 2 GB RAM, 2 vCPUs, USD 0.08 per hour ([pricing](https://www.mongodb.com/cloud/atlas/pricing)) | About USD 2 for 24 hours | Recommended: no shared-tier operation cap, room for vector indexes and change streams |

Create one M10 cluster in aws-us-east-1 (the same region as the Archil disks) at kickoff. Delete it after the event or once the credits are no longer wanted.

#### 22.3.1 Atlas Vector Search as the point-in-time evidence index

The research tools in 9.1 need passage retrieval. Atlas Vector Search can do it while enforcing the information boundary inside the database. MongoDB documents that a `$vectorSearch` pre-filter eliminates documents before the HNSW graph is traversed ([vector search stage](https://www.mongodb.com/docs/atlas/atlas-vector-search/vector-search-stage/)), that filter fields must be indexed as `filter` type ([vectorSearch](https://www.mongodb.com/docs/atlas/atlas-search/operators-collectors/vectorSearch)), and that date fields indexed as `filter` type are supported for pre-filtering since May 2024 ([changelog](https://www.mongodb.com/docs/atlas/search-changelog/)).

| Element | Specification |
| --- | --- |
| Collection | `desk_decision.evidence_chunks`: one document per passage with `issuer`, `source_version_id`, `content_hash`, `span_start`, `span_end`, `text`, `available_at` (date), `available_at_ns` (int64), `availability_basis`, `embedding`, `embedding_model` |
| Index | `vectorSearch` index `evidence_vs` with the vector field plus `filter` fields `issuer`, `available_at_ns`, `availability_basis` |
| Query contract | The repository function `search_evidence(query, issuer, cutoff)` always injects `filter: {available_at_ns: {$lte: cutoff_ns}, issuer: {$in: [...]}}`. Callers cannot pass a raw pipeline. A post-filter `$match` on the same condition runs again after retrieval, so a missing index field cannot silently drop the boundary |
| Integer instead of date | The filter uses `available_at_ns` (int64), because an older forum report showed a date-operand error on a legacy index type; the numeric field avoids depending on that behavior |
| Embeddings | Any embedding model the team chooses, recorded per chunk. Passages are embedded once at ingestion; the query embedding is computed at research time |
| Scope | Issuer and EDGAR documents in P0; You.com results admitted under 22.4 are added with `availability_basis = RECONSTRUCTED_WEB` and can be excluded by filter |

This replaces the plan's “exact and lexical search only” rule for research when the MongoDB integration is active; with the flag off, lexical search remains (9.1). Q45 tests the boundary.

#### 22.3.2 Change streams for the live inspector

The inspector can follow a replay as it happens by opening a change stream on `desk_decision.journal` and `desk_decision.snapshots` with the read-only viewer credential: each decision, fill and cash change appears on screen as the coordinator writes it. This is a demo feature (P1). It must use a read-only user and must not be the only way to view results; the static inspector remains the fallback (Q46).

#### 22.3.3 What the Atlas integration demonstrates

For the judges' “best use of Atlas” question, the integration shows three things that are specific to this system rather than generic storage:

1. A credential boundary between decisions and outcomes (separate users per database), which is how the desk proves it could not see the future.
2. A point-in-time evidence index whose time filter is enforced in the `$vectorSearch` pre-filter.
3. An append-only, idempotent journal with unique indexes, rebuilt by folding, and shown live through change streams.

### 22.4 You.com Search API: news for research and forecasts

**Verified capabilities** ([API reference](https://you.com/docs/api-reference/search/v1-search)):

- `freshness` accepts `day`, `week`, `month`, `year` or a `YYYY-MM-DDtoYYYY-MM-DD` date range; if the query contains a temporal keyword, the broader timeframe is used.
- `include_domains` is a strict allowlist of up to 500 domains; `exclude_domains` is a denylist; they cannot be combined.
- `extraction` with `extraction_mode: full_page` returns page content as Markdown or HTML; `highlights` returns query-relevant passages at no additional cost.
- Web results carry `page_age`, a publication timestamp shown without a timezone (for example `2026-02-16T21:26:51`).
- Earlier pricing documentation: with `count=10`, crawling all results adds USD 0.02 to a USD 0.005 base per call ([llms-full](https://you.com/docs/llms-full.txt)). New accounts receive USD 100 in credits, and every API is also exposed as an MCP server at `api.you.com/mcp` ([guide](https://you.com/docs/guides/search.md)).

**The point-in-time problem.** A search index returns pages as they exist today. A date filter selects by the provider's estimate of publication date; it does not prove the content was unchanged since then, and `page_age` has no timezone. Used naively in a historical replay, web search is the easiest way to leak outcomes into decisions. The design therefore distinguishes two modes:

| Mode | Allowed | Admission rule |
| --- | --- | --- |
| Prospective (FORWARD_SHADOW, sealed Broadcom and Costco forecasts) | Yes, P0 | Results retrieved before issuance are genuinely available. available_at = retrieval time. Store query, response, content hash and retrieval time |
| Historical research (HISTORICAL) | P1, behind the AsOf tool only | Request `freshness` as a range ending the day before the cutoff date. Treat `page_age` as date precision only, so available_at = next regular-session open after that date (rule in 4.3). Fetch full page content, hash it, and reject the result if the page shows an update or correction timestamp after the cutoff (UPDATED_AFTER_CUTOFF) or if no date can be confirmed in the content (DATE_UNVERIFIED). Tag every admitted result `availability_basis = RECONSTRUCTED_WEB` and `contamination = POSSIBLE` |

**Integration.** A3 implements `search_news(query, issuer, cutoff)` as one more AsOf tool (9.1). It calls the REST API, applies the admission rule, deduplicates syndicated copies into one evidence family (9.2) and returns only admitted passages. The agent never calls You.com directly.

- **The MCP server is forbidden inside runtime agents**, because it would return results that bypass the AsOf filter. It is fine for build-time research by humans and coding agents, for example finding issuer notice URLs for the event calendar.
- **Schedules come from issuers.** You.com may help locate a notice URL; the notice itself must be fetched from the issuer or EDGAR to count as release evidence (3.4).
- **Usage cap.** At most 3 calls per research job and 2 per forecast. About 120 jobs at about USD 0.025 per call is roughly USD 10, well inside the credits.

**Measured value.** Report, for the historical cohort, how many admitted web passages each event received, how many were rejected and why, and whether research decisions differed with web search on versus off (a single-flag ablation using the same frozen prompts).

### 22.5 Archil: shared lake and sealed oracle disks

**Verified capabilities** ([Archil docs](https://docs.archil.com/), [mount guide](https://docs.archil.com/guides/storage/mount-existing-bucket.md)):

- Disks use Archil-managed storage by default, so no bucket is needed. Bringing your own bucket needs a paid plan. A free plan exists with no card required.
- Regions: aws-us-east-1, aws-us-west-2, aws-eu-west-1 and gcp-us-central1.
- The documented install-and-mount procedure is for Linux servers, VMs and containers. macOS and Windows are not mentioned.
- Each disk has a mount token returned once at creation, passed through `ARCHIL_MOUNT_TOKEN`.
- Up to 5,000 clients per disk. Readers should use read-only mounts; several writers need conditional or shared mode.
- Other clients see a write once the disk is consistent; a write is durable once `fsync` returns.

**Design.**

| Disk | Contents | Writers | Readers |
| --- | --- | --- | --- |
| `financehack-lake` | The downloaded Databento files, EarningsWatcher CSV, documents, `MANIFEST.sha256` | A2 only (single writer by convention) | All agents, read-only mounts |
| `financehack-oracle` | A13's hidden QA oracle | A13 only | The scoring job only; its token is held only by A13 and Human B |

**Event terms.** The organizers granted unlimited Archil usage for the event's 24 hours, so storage and request cost do not constrain the design; the lake disk is the default shared source from 11:30 if the mount works.

**Platform caveat.** If the team's laptops run macOS, mount the disk inside a Linux container or VM (or inside Coder workspaces, 22.6), or use Archil's Python SDK (`archil` on PyPI) to copy files, rather than assuming a native macOS mount. Budget 20 minutes for this; if it is not working by 12:00, fall back to local copies.

**Honest isolation claim.** A mount token is per disk, so “read-only” for lake readers is enforced by the mount option on the client, not by the credential. The oracle disk is genuinely separated because its token is never given to implementation agents. The lake's integrity is protected by `desk lake verify` against the checksum manifest at every run start (Q40).

### 22.6 Coder: isolated agent workspaces

**Verified facts.** Coder is self-hosted; the quickstart installs with one script and `coder server`, needs a Docker-compatible runtime, and targets under 10 minutes on a machine with 2+ CPU cores and 4 GB+ RAM ([quickstart](https://coder.com/docs/tutorials/quickstart)). Community deployments can run up to five Coder Agents at a time at no cost, with an LLM provider key ([get started](https://coder.com/beta-docs/@main/get-started/)). Coder Tasks is being replaced by Coder Agents ([Tasks docs](https://coder.com/docs/@main/ai-coder/tasks)). Older documentation states that Community deployments do not include AI Bridge or Agent Boundaries ([v2.32.6 docs](https://coder.com/docs/@v2.32.6/ai-coder/tasks.md)). The network firewall for agents should therefore not be assumed available on a free deployment.

**Event terms.** The Coder team provides a hosted instance for the hackathon at coder.c1.workshop.cdr.dev, with sign-in through GitHub, plus a getting-started guide (announced on the event Discord and relayed by the team; neither the instance's templates nor the guide were read for this document). No installation is needed, which removes the main cost of using Coder.

**Use if** a workspace with the repository starts within 15 minutes of first sign-in. Check three things first: the available templates and whether they allow Docker or FUSE (needed for an Archil mount; otherwise sync the lake with the Archil SDK), the workspace's CPU and memory, and whether outbound access to Atlas, Archil, Databento and the LLM provider works. Then:

- One Docker template with Python 3.12, the repository, the Archil lake mounted read-only (Linux, which also solves the macOS caveat in 22.5) and only decision-side environment variables.
- One workspace per ticket group (14.8). The evaluator and A13 get a separate workspace whose template carries `MONGODB_URI_EVAL` and the oracle disk token; implementation workspaces never do. This makes the isolation in 4.6 operational rather than conventional.
- Up to five agents run inside Coder on a Community deployment; the remaining agents run locally in worktrees.

**Do not** spend the build window installing Kubernetes or premium features. If the deployment is not up by 11:30, skip Coder entirely.

### 22.7 Monk: deploying the inspector for judges

**Verified facts.** Monk is a DevOps agent used from the team's coding agent over MCP ([features](https://docs.monk.io/features.md)). It does not create infrastructure or deploy until a human approves the plan, and the cloud provider bills for resources separately ([FAQ](https://docs.monk.io/faq)). The Free plan covers up to 25 concurrently running resources for one user and one environment ([pricing](https://monk.io/pricing)). Workloads run in the team's own cloud account, so a cloud account with credits must exist.

**What to deploy.** The read-only inspector (A11) and the public export (16.3): derived per-event decision rows, scorecards, fixture traces and charts. No raw OPRA data, no outcome store, no write credentials. If the inspector reads MongoDB, it uses `desk_viewer` on `desk_public` only.

**Timing.** A dry-run plan at 14:30 (Human B approves); deploy at 15:15 with the release candidate's export; abandon at 15:45 if not live and present locally. Monk never deploys anything that runs the replay or touches broker-like code paths.

### 22.8 Cognee: build-time memory for coding agents

**Verified facts.** Cognee is an open-source memory platform that builds a knowledge graph from documents and offers a Claude Code memory plugin and an MCP server ([PyPI](https://pypi.org/project/cognee/1.4.1.dev0/)). Retrieval can be restricted to node sets, which are tags attached at ingestion, combined with OR or AND ([NodeSets](https://docs.cognee.ai/core-concepts/further-concepts/node-sets.md)). Permissions are enforced per dataset ([datasets](https://docs.cognee.ai/core-concepts/multi-user-mode/permissions-system/datasets)).

**Why not at runtime in P0.** Node-set filters are set membership, not time ranges, and graph extraction links entities across every document in a dataset. A query scoped to an early cutoff could reach facts from a later document through a shared entity. That would violate rule 3 of 22.1. A runtime design that is safe (one dataset per event and cutoff, built only from AsOf-admitted documents, queried by dataset) is P2 (section 20).

**Build-time use.** One shared dataset `financehack-build` for contract changes, decisions, gotchas and fixed bugs, tagged with node sets per ticket (for example `A2`, `contracts`). Each agent records a memory when it merges a PR or hits a blocker. Memory is advisory: the contracts package, ticket files and CI remain authoritative, and an import-linter rule forbids `import cognee` anywhere under `desk/` (Q43).

### 22.9 Configuration and secrets

```yaml
sponsors:
  mongodb:  {enabled: false, decision_db: desk_decision, outcome_db: desk_outcome, public_db: desk_public, max_pool_size: 5, bulk_batch: 50, tier: M10, region: aws-us-east-1, evidence_collection: evidence_chunks, vector_index: evidence_vs, change_streams: false}
  youcom:   {enabled_prospective: false, enabled_historical: false, max_calls_per_research_job: 3, max_calls_per_forecast: 2, extraction_mode: full_page}
  archil:   {enabled: false, lake_disk: financehack-lake, oracle_disk: financehack-oracle, region: aws-us-east-1, lake_mount: /mnt/lake}
  monk:     {enabled: false, deploy_window: ["15:15", "15:45"]}
  cognee:   {build_time_only: true}
  coder:    {enabled: false}
```

| Variable | Holder | Purpose |
| --- | --- | --- |
| `MONGODB_URI_DECISION` | Decision workers, A7 | `desk_decision_rw` user |
| `MONGODB_URI_EVAL` | Evaluator process only | `desk_eval` user |
| `MONGODB_URI_VIEWER` | Deployed inspector only | `desk_viewer` user |
| `YDC_API_KEY` | A3 and A6 research tools only | You.com Search API |
| `ARCHIL_MOUNT_TOKEN_LAKE` | All workspaces | Lake disk (mounted read-only except A2) |
| `ARCHIL_MOUNT_TOKEN_ORACLE` | A13 and the scoring job only | Oracle disk |
| Monk and Cognee credentials | The coding-agent session that uses them | Set by each tool's own login |

### 22.10 Schedule overlay

| Time | Sponsor work | Gate |
| --- | --- | --- |
| 11:00–11:30 | Human B signs in to the hosted Coder instance with GitHub and starts one test workspace; Human A applies the credit code, creates the M10 cluster in aws-us-east-1, three database users and the IP access list; A2 creates the two Archil disks and starts uploading the downloaded files | Coder go or no-go at 11:30 |
| 11:30–12:30 | A7 writes the MongoDB adapter behind the flag after SQLite passes the state tests; A2 mounts or syncs the lake and runs `desk lake verify`; A3 wraps You.com as an AsOf tool | Archil go or no-go at 12:00; Q40 |
| 12:30–13:30 | Q37 on the integrated commit; Q38 and Q39 | At G3: MongoDB active for the sealed run only if Q37, Q13 and Q18 pass |
| 13:30–14:30 | A6 runs the Broadcom and Costco prospective forecasts with You.com news (prospective mode) and seals them | Hashes committed |
| 14:30–15:45 | Monk plan at 14:30, deploy at 15:15, abandon at 15:45 | Q42 |
| All day | Agents record build memories in Cognee | Q43 in CI |

### 22.11 Qualification tests

| ID | Exercise | Expected observable result |
| --- | --- | --- |
| Q37 | Run the full state contract suite and GF-1 to GF-3 against the MongoDB adapter; then connect as `desk_decision_rw` and attempt to read `desk_outcome.labels` | All tests pass with identical journal hashes to SQLite; the read is refused with an authorization error |
| Q38 | Historical research for an event with cutoff date d: inject a You.com result whose `page_age` is d + 1, one dated d − 2 whose content shows an update after d, and one dated d − 2 with no update | First rejected (after cutoff); second rejected UPDATED_AFTER_CUTOFF; third admitted with available_at = next session open after d − 2 |
| Q39 | A runtime research agent is configured with the You.com MCP server | Startup check fails; runtime agents may use only AsOf tools |
| Q40 | Mount the lake on two clients; modify one byte of one file from the A2 client | `desk lake verify` fails on both clients and names the file; a read-only client cannot write |
| Q41 | In a Coder implementation workspace, list environment variables and mounts | No `MONGODB_URI_EVAL`, no oracle token, no oracle mount |
| Q42 | Scan the deployed inspector's bundle and its environment | No raw quote files, no write credentials, no outcome-store URI; the page renders the public export |
| Q43 | Add `import cognee` under `desk/` in a mutant branch | CI import-linter fails |
| Q44 | Turn every sponsor flag off and rerun the fixture suite and one real event | Identical decisions and journal hash to the run with flags on, except fields recording sponsor usage and web-search evidence |

| ID | Exercise | Expected observable result |
| --- | --- | --- |
| Q45 | Insert two evidence chunks for one issuer with identical text, available one second before and one second after the cutoff; run `search_evidence` at the cutoff. In a mutant branch, remove `available_at_ns` from the index definition | Only the earlier chunk is returned. In the mutant branch the post-filter still removes the later chunk and a startup check fails because the index lacks the filter field |
| Q46 | Open the inspector's change stream with the viewer credential, then attempt an insert | Events stream during a replay; the insert is refused |

Q44 has one deliberate exception: when You.com historical research is on, research features may differ. Its comparison is then the web-search ablation in 22.4, reported, not hidden.

### 22.12 Adversarial review of the integrations

| Claim | How it could fail | Control |
| --- | --- | --- |
| MongoDB makes isolation stronger | The evaluator URI is copied into a shared `.env` file | Separate env files per process; Q37 and Q41 check credentials |
| MongoDB is reliable enough for the sealed run | Venue Wi-Fi drops mid-run | Decide at G3; SQLite fallback with identical contracts |
| Web search improves research | It leaks post-cutoff information through updated pages or provider date estimates | Historical mode is P1, admission rule, contamination flag, on/off ablation |
| `freshness` date range is enough | Temporal keywords in the query widen the timeframe | Queries are built by code without temporal keywords; admission rule rechecks dates |
| Archil read-only mounts protect the lake | Read-only is a client option, not a credential | Checksum verification every run (Q40); single writer by convention |
| Archil works on the team laptops | Native macOS mount is undocumented | Linux container or Coder workspace, or SDK copy; 12:00 go or no-go |
| Coder adds an agent firewall | Agent Boundaries may not be included in Community deployments | Isolation relies on credentials per workspace, not on the firewall |
| Monk deploy is quick | Needs a cloud account and approval; deploy can stall | 14:30 dry run, 15:45 abandon, local fallback |
| Monk deployment is harmless | A public URL exposes licensed data or a write credential | Public export only; viewer credential only; Q42 |
| Cognee memory helps agents | Stale or wrong memories override the contracts | Memory is advisory; contracts and CI are authoritative |
| Cognee can serve runtime research | Graph links reach later documents | Forbidden in P0; Q43 |
| Sponsor usage impresses judges | Claims exceed what was used | Run card lists actual usage; the demo shows it (19.6) |

Atlas-specific risks added after the event terms were announced:

| Claim | How it could fail | Control |
| --- | --- | --- |
| Vector Search respects the cutoff | A caller passes a pipeline without the filter, or the filter field is missing from the index | The repository function injects the filter; a post-filter repeats it; a startup check verifies the index; Q45 |
| Embeddings are neutral | A hosted embedding model may encode knowledge of later events | Embeddings only rank admitted passages and never add facts; contamination flags are unchanged |
| Atlas usage wins the prize by itself | Using Atlas as a generic store is not distinctive | Show the three points in 22.3.3 with Q37 and Q45 evidence |
| Credits cover the event | A dedicated tier left running after the event keeps billing | Delete the cluster after the event; M10 costs about USD 2 per day |

### 22.13 How to show sponsor use in the demo

Add 20 seconds to the 19.6 script: show the run card's sponsor block (which services were active and their usage counts), the architecture diagram with sponsor services marked at their ports, and one concrete artifact per active service. Examples: the access-denied result from Q37, an admitted and a rejected You.com passage from Q38, the Archil checksum verification, the Monk-deployed URL. Do not claim a service contributed to returns unless the ablation in 22.4 or the attribution table in 18.11 shows it.

### 22.14 Verification log for this section

| Claim | Status | Source |
| --- | --- | --- |
| Atlas Free clusters: 3-node replica set; 100 operations per second; SCRAM, X.509 or AWS IAM; no private endpoints or peering | Verified | [MongoDB](https://www.mongodb.com/docs/atlas/reference/free-shared-limitations/) |
| Atlas Free clusters: 500 connections | Secondary source | [Mirror of Atlas limits](https://mijiworld.github.io/miji-dapp-server/INFO/ATLAS_MONGO_M0_LIMIT.html) |
| You.com `freshness` date ranges, `include_domains`, `full_page` extraction, `page_age` without timezone | Verified | [You.com API reference](https://you.com/docs/api-reference/search/v1-search) |
| You.com pricing example, MCP server, USD 100 credits | Verified (documentation) | [llms-full](https://you.com/docs/llms-full.txt), [guide](https://you.com/docs/guides/search.md) |
| Archil managed storage by default, regions, free plan, Linux mount procedure, mount tokens, 5,000 clients, read-only and multi-writer modes | Verified | [Archil](https://docs.archil.com/), [mount guide](https://docs.archil.com/guides/storage/mount-existing-bucket.md) |
| Archil native macOS mount | Not documented on the pages read | Treat as unsupported until tested |
| Coder quickstart, five free Coder Agents on Community, Tasks replaced by Agents | Verified | [Coder](https://coder.com/docs/tutorials/quickstart), [get started](https://coder.com/beta-docs/@main/get-started/), [Tasks](https://coder.com/docs/@main/ai-coder/tasks) |
| Agent Boundaries not in Community deployments | Older docs (v2.32.6); may have changed | [Coder v2.32.6](https://coder.com/docs/@v2.32.6/ai-coder/tasks.md) |
| Monk MCP, approval before deploy, provider billing, Free plan 25 resources | Verified | [Monk features](https://docs.monk.io/features.md), [FAQ](https://docs.monk.io/faq), [pricing](https://monk.io/pricing) |
| Cognee node sets (OR/AND), dataset permissions, Claude Code plugin and MCP | Verified | [Cognee](https://docs.cognee.ai/core-concepts/further-concepts/node-sets.md), [datasets](https://docs.cognee.ai/core-concepts/multi-user-mode/permissions-system/datasets), [PyPI](https://pypi.org/project/cognee/1.4.1.dev0/) |
| Databento terms permit storing licensed files on third-party storage the team controls | Not verified | Human A checks before uploading raw files to Archil |
| Sponsor credit amounts and terms at this event | Not verified | Organizers |

| Claim | Status | Source |
| --- | --- | --- |
| Atlas tiers: Free 512 MB and 100 operations per second; Flex 5 GB, up to 500 operations per second, Vector Search included, USD 8–30 per month; M10 USD 0.08 per hour | Verified | [Pricing](https://www.mongodb.com/cloud/atlas/pricing), [Flex costs](https://www.mongodb.com/docs/atlas/billing/atlas-flex-costs/), [Flex limits](https://www.mongodb.com/docs/atlas/reference/flex-limitations/) |
| `$vectorSearch` pre-filter removes documents before graph traversal; filter fields must be indexed; date pre-filters supported since May 2024 | Verified | [Stage](https://www.mongodb.com/docs/atlas/atlas-vector-search/vector-search-stage/), [operator](https://www.mongodb.com/docs/atlas/atlas-search/operators-collectors/vectorSearch), [changelog](https://www.mongodb.com/docs/atlas/search-changelog/) |
| USD 100 Atlas credits and a USD 1,000 best-use-of-Atlas prize | Stated by the MongoDB representative at the event, relayed by the team | Organizer message |
| Unlimited Archil usage for 24 hours | Stated by organizers, relayed by the team | Organizer message |

| Claim | Status | Source |
| --- | --- | --- |
| Hosted Coder instance for the event at coder.c1.workshop.cdr.dev with GitHub sign-in | Stated by the Coder team on the event Discord, relayed by the team | Organizer message; templates and the getting-started guide not read |
