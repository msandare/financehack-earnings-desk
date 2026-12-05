# Autonomous Earnings-Options Desk

**Team:** N00bs4EquitiesOPtions · Mike Sandare, Alex Olive · FinanceHack, December 5, 2026
**Repo:** https://github.com/msandare/financehack-earnings-desk

An autonomous agent desk that trades US equity earnings straddles on a deterministic, point-in-time historical
replay, and reports honestly whether it has an edge, no edge, or not enough evidence.

## What it does

1. **Plans** every earnings release of six issuers (COST, WMT, TGT, TXN, NXPI, ADI) from 2024 to November 2026,
   placing each decision before the release whether the issuer reports before the open or after the close.
2. **Researches** each event before the decision with LLM agents that read only documents available at the time
   (EDGAR 8-Ks, dated news). Every number they extract is re-parsed from a cited span.
3. **Forecasts** the stock's reaction move as quantiles, and scores the agent against a historical baseline (WIS).
4. **Prices** an at-the-money straddle with a price-only model and a challenger. The challenger compares the
   issuer's historical earnings moves with the option-implied move, following Milian (2023) and Goyal and
   Saretto (2009).
5. **Trades** five accounts per policy (cash, always-buy, price-only, challenger, research), USD 50,000 each,
   against later minute OPRA quotes: it crosses the full spread, pays fees, and fills nothing at the midpoint.
6. **Accounts** for every pass and every cent in an append-only journal. Balances are a fold of the journal.
7. **Judges** itself with a rubric written before the test block was opened: EFFECT ABOVE δ /
   POSITIVE EFFECT (diagnostic) / NO ECONOMICALLY MEANINGFUL EDGE / INCONCLUSIVE / INCOMPLETE.

## Results (sealed test block, July–November 2026)

_Filled from `scorecard.json` of the sealed run, verbatim: funnel, ROI by account, verdicts, stress._

- Funnel: TBD
- Economic ROI (through-release): price-only TBD, challenger TBD, always-buy TBD
- Challenger vs price-only: TBD pp (80% interval TBD to TBD), verdict **TBD**
- Agent vs baseline WIS on TBD post-cutoff events: verdict **TBD**
- Sealed prospective forecasts: Broadcom (Dec 9) and Costco (Dec 10), with hashes in `desk/forecast/sealed/HASHES.txt`

These are historical simulations with simulated fills. With about 11 test events per policy, INCONCLUSIVE is the
expected honest verdict unless an effect is large.

## Why you can trust the numbers

- **Point-in-time:** every source carries the earliest instant it could have been seen, and decision code cannot
  read anything later than its cutoff.
- **Outcomes are walled off:** outcomes live in a separate store that only the evaluator can open. CI enforces
  this with import-linter contracts.
- **Golden fixtures:** every fixture's cash, fees and ROI were computed by hand before any code existed, and the
  replay reproduces them to the cent (WF-0, GF-1..3).
- **Independent QA:** a separate QA agent wrote 27 adversarial scenarios. 30% of them sit in a hidden oracle
  outside the repo.
- **Seeded mutants:** CI must kill them all: midpoint fills, a future exit funding an earlier entry, a stale
  schedule, a zero-bid leg treated as sold, and money-rounding bugs.
- **Independent recomputation (G5):** cash and ROI are recomputed from the fills alone and must match.

## Tools we built

- `desk` CLI (`python -m desk …`): calendar, lake, research, train, forecast, replay, audit, labels, evaluate,
  stress, export, UI build.
- A deterministic replay engine: a chronological per-account event queue, a governor, an all-or-none broker,
  and a journal with fold and invariants.
- An evaluator: labels with their own availability instants, cluster-bootstrap diagnostics, the ordered verdict
  rubric, a stress set, and a public export that holds no licensed data.
- A read-only replay inspector and the showcase site (`site/`), with an auto-generated walkthrough video.
- QA tooling: adversarial scenarios, a mutation harness, a hidden oracle and the G5 recompute.

## Tools and services we used

| Tool | How we used it |
|---|---|
| Claude (Claude Code agents) | Built the system with parallel coding, review and QA agents |
| Google Gemini | Move-forecast agent (model id frozen and recorded; contamination flagged before its cutoff) |
| You.com Search API | Live news for prospective forecasts only (historical web search stays off by design) |
| MongoDB Atlas | _TBD after qualification:_ decision and outcome stores behind separate database users, Vector Search with a time pre-filter, live change streams |
| Coder | _TBD:_ isolated evaluator workspace |
| Archil | _TBD:_ hidden-oracle disk |
| Databento (OPRA cbbo-1m, definitions) | Option quotes; raw rows never committed or exported |
| SEC EDGAR, Yahoo Finance, Finnhub, EarningsWatcher (CC BY 4.0) | Release timing, daily moves, dated news, implied-move cross-check |
| Python 3.12, uv, pandas, PyArrow, exchange-calendars, SQLite, import-linter, pytest, GitHub Actions, ffmpeg | Core stack |

## Stated deviations from our own design

- **Timing class:** no dated advance notices were collected, so release timing is INFERRED (four prior releases
  in the same session, plus EDGAR/Yahoo agreement). INFERRED is the primary analysis; the CONFIRMED-only funnel
  is printed alongside.
- **Multiplier:** OPRA definitions carry a placeholder multiplier, so 100 is set when the option root equals the
  ticker. Adjusted contracts use different roots and are excluded.
- **Exit legs:** OPRA instrument ids change daily, so exit legs are matched by OCC symbol.

## Run it

```
uv sync --all-extras
uv run pytest                                          # full suite
uv run python -m desk replay --fixtures all --mode fixture   # golden fixtures to the cent
scripts/sealed_run.sh                                  # full sealed run (needs the local data lake)
```
