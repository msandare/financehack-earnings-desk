# Three-minute demo script (TDD 19.6)

Official run `historical-test-20261205T175452Z`. All numbers come from its sealed `scorecard.json` / `stress.json`
(committed under `results/historical-test-20261205T175452Z/`), `desk_lake/forecast/model_comparison.md` and
`desk/forecast/sealed/HASHES.txt`. The language follows TDD 19.5: historical simulation, rubric verdicts only, and a
sample size wherever a result appears. Never say "profitable".

Pace: about 150 words per minute. Each block is 40–75 words of narration.

## Before recording (set up the screens)

```bash
cd financehack-earnings-desk
export DESK_RUNS_DIR=<official runs dir>      # the directory that holds historical-test-20261205T175452Z
export DESK_LAKE_DIR=<lake dir>  DESK_DATA_ROOT=<raw data dir>
RUN=historical-test-20261205T175452Z
INS=$DESK_RUNS_DIR/$RUN/inspector
```

Open these browser tabs in order:
1. `$INS/index.html` (run card and opportunities list)
2. `$INS/opp-TXN-2026Q2-THROUGH-1d02fdbf.html` (the demo event)
3. `$INS/portfolio.html` (NAV paths)

Open a terminal with large fonts and run these once before recording, so the output is already on screen:

```bash
python -m desk audit --run $RUN --check balances,clock,dedup,invariants     # -> PASS
python tests/adversarial/recompute.py $DESK_RUNS_DIR/$RUN                     # -> G5 recompute: MATCH
cat results/$RUN/scorecard.md
cat $DESK_LAKE_DIR/forecast/model_comparison.md
cat desk/forecast/sealed/HASHES.txt
```

Do **not** run `python -m desk replay --fixtures all` against the official `DESK_RUNS_DIR`: it rewrites the `LAST`
pointer. For the fixture clip, point `DESK_RUNS_DIR` at a scratch directory.

---

## 0:00–0:20: the problem and the mandate

**Screen:** showcase site hero, or tab 1 (run card, the line "historical simulation, no real orders").

> An earnings straddle buys a call and a put before a company reports and sells them after the reaction. Our desk
> trades straddles on its own across six issuers (Costco, Walmart, Target, Texas Instruments, NXP and Analog
> Devices) under two timing policies. Each policy runs five accounts with fifty thousand dollars each. Every fill
> crosses the full spread and pays fees. The question is whether the desk has an edge, and whether you can trust
> the answer.

## 0:20–1:20: one event, end to end (inspector)

**Screen:** tab 2, `TXN TXN-2026Q2 THROUGH`. Scroll through the sections in order: *Clock*, *Release evidence and timing
class*, *Package at t0*, *Move forecast vs baseline vs IM_f*, *Decision per arm*, *Journal lines and cash after
each*.

> We pick the demo event by a rule fixed in advance. The first rule asks for an event where the challenger and the
> price-only model acted differently, and none exists in this run. So we take the first through-release test event:
> Texas Instruments, July 22, 2026.
> *(Clock)* The desk decides at 15:45 Eastern. Orders expire at 15:47, and the exit is at 10:00 the next morning.
> *(Release evidence)* The timing class is INFERRED. It cites EDGAR 8-K filings and four prior after-close releases.
> *(Package)* This is the 295 straddle. The market implied a 9.2% move, and TI's own history says 8.3%.
> *(Forecast)* This July event is outside the forecast cohort, so the inspector shows no agent forecast here.
> *(Decisions)* Price-only valued the package at $24.81 and bid at most $23.96. The challenger's limit was $26.56,
> and research's was $26.48. The ask stayed above every limit, so all three orders expired. The always-buy
> control paid the ask and lost $1,549.80 overnight.
> *(Journal)* Every reserve, fill and release is a journal line, and the cash reconciles to the cent.

## 1:20–2:00: trading scorecard

**Screen:** tab 3 (*NAV paths*), then the terminal on `scorecard.md` (*Funnel*, *Hypotheses*, *Reliability*), then the
`audit` / `recompute` output.

> The sealed test block has 11 releases from July to November 2026, and 9 were eligible through-release. The
> model-priced accounts wanted to buy all 9 and filled none, because the market asked more than our models thought
> the straddles were worth. Had they paid the ask, those 9 would have averaged minus 16% per package. The always-buy
> control lost $5,657 on 7 closed trades (one exit unresolved); run-up always-buy lost 2.35%, and H2 reads NO
> ECONOMICALLY MEANINGFUL EDGE. Challenger
> versus price-only had zero closed trades: INCONCLUSIVE. Research's single winning fill vanishes under stress:
> INCONCLUSIVE. The mechanics show zero duplicate fills, zero clock leaks and zero cents unexplained, and an
> independent recomputation matches.

## 2:00–2:30: forecast scorecard

**Screen:** terminal on `model_comparison.md` (both tables), then the *Forecast scorecard* block of `scorecard.md`.

> The move forecasts cover 40 events from October and November, all after both models' training cutoffs. Claude
> Opus 5.5 and Gemini 3.8 Flash got the same prompt and the same evidence. Both beat the historical baseline on
> weighted interval score: 0.0299 and 0.0302 against 0.0320, with paired intervals entirely below zero across 25
> release dates. Between the two models we can't tell a difference. Both are overconfident: their 80% intervals
> covered only 68% and 72% of moves. It's 40 events, and inside the sealed test block just 4. So the agent is
> **not promoted** to a pricing input.

## 2:30–3:00: sealed prospective forecasts and what would change the verdict

**Screen:** terminal on `desk/forecast/sealed/HASHES.txt`, then
`git log --format='%h %ad %s' -2 -- desk/forecast/sealed` (commits `5a1adb7`, `73f3f24`).

> Last, we committed forecasts for releases that haven't happened yet. Broadcom reports December 9: the agent's
> median move is 7.5% and the baseline's is 8.4%. Costco reports December 10: 2.3% against 2.7%. These hashes went to
> GitHub today, before either release. Three things would change our verdict: at least five closed trades per
> compared account, confirmed release times, and these prospective scores. Until then, the honest answer is
> inconclusive.

---

## Numbers on screen (cheat sheet)

| Item | Value | Source |
|---|---|---|
| Test block | 11 releases, S 2026-07-22 to 2026-11-23, 10 release-date clusters, timing INFERRED | scorecard funnel, calendar |
| Eligible | Through-release 9/11 (2 NXPI NO_EXPIRY); run-up 5/11 (plus 4 EXCESS_SPREAD) | funnel |
| Model arms | 9 BUY decisions (through-release) and 5 (run-up), 0 fills for PRICE_ONLY and CHALLENGER, all LIMIT_EXPIRED | accounts.reasons |
| Pass quality | Counterfactual mean r_pkg at the ask: −16.0% (n = 9, through-release), −7.5% (n = 5, run-up) | pass_quality |
| ALWAYS_BUY through-release | −USD 5,657.60 realized, 7 closed (1 positive), 1 open (ADI-2026Q4, zero-bid leg) | accounts, decisions.csv |
| ALWAYS_BUY run-up | −USD 1,173.80, 5 closed (0 positive); H2 NO ECONOMICALLY MEANINGFUL EDGE (after the A9 ending-NAV fix; earlier INCOMPLETE), diagnostic −3.52 to −1.25 pp | accounts, hypotheses |
| H3 | INCONCLUSIVE, 0/0 closed | hypotheses |
| RESEARCH through-release | +USD 2,575.20 (+5.15%), 1 fill (WMT-2027Q2); 0 with the largest winner removed; 0 closed with spreads +25% | accounts, stress.json |
| H4 (sealed) | 0.04123 vs 0.04530, diff −0.00407 [−0.00664, −0.00158], **n = 4**, EVIDENCE | forecast |
| 40-event cohort | Claude 0.0299 vs baseline 0.0320, diff −0.00214 [−0.00394, −0.00032], 25 clusters; Gemini n = 16 | model_comparison.md |
| H5 | NOT PROMOTED (by construction) | hypotheses |
| Reliability | 0 duplicate fills, 0 ¢ balance difference, 0 clock leaks, 0 invariant failures; audit PASS; G5 MATCH | reliability, audit |
| Seal | SEALED_OK; events sha256 `ab5b9540…3845`; seal `0acfb58c…7e1a` | manifest_seal.json |
| AVGO-2026Q4 (Dec 9) | Agent Q0.5 7.5% (`5066fcbe…0b71`); baseline 8.4% (`31a0e87c…1950`) | HASHES.txt |
| COST-2027Q1 (Dec 10) | Agent Q0.5 2.3% (`7ca7a651…a867`); baseline 2.66% (`58dbcaf4…8fa388`) | HASHES.txt |

## Backup clips (if time allows, or for the recorded fallback)

- **Fixture mechanics, to the cent:** run `DESK_RUNS_DIR=$(mktemp -d) python -m desk replay --fixtures all --mode fixture`.
  It prints `4/4 fixtures PASS`, 0 mismatches. Label the clip "synthetic fixture".
- **One real event joined end to end:** run `python -m desk.lake gate-nxpi`, which ends in `GATE PASS`. Note that it
  is `desk.lake`; `python -m desk lake gate-nxpi` is rejected by the top-level CLI. This output prints a few
  licensed OPRA quote values (bids and asks for NXPI-2025Q3). Show it live only, or crop the quote lines before
  publishing a recording (TDD 6.6).
- **Information boundary:** run `uv run lint-imports` to show the five import-linter contracts (a)–(e).

## Known gaps to avoid on screen

- In this run directory the inspector's *Forecast intervals* exhibit, the per-event move-forecast tables and the
  *Sealed hashes* card are empty ("not available", "–"), because `move_forecasts.parquet` is not in the run
  directory. Show forecasts from the terminal files listed above instead.
- The scorecard's first funnel stage prints `expected_releases 106`. Say "11 test-block releases".
- The scorecard H4 AGENT series mixes Gemini (TXN-2026Q3) and Claude (the other three events). If asked, point to
  the per-model 40-event table.
