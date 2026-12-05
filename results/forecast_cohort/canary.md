# LLM knowledge-leak canary (TDD section 9 item 4)

Evaluator-side check, run after all forecasts were sealed. Each forecasting model is asked, with no documents and no tools, what the stock did on the reaction session of an earnings event (direction, signed close-to-close % move, whether it specifically remembers the event, confidence, recalled details). It is told to answer `unknown` rather than guess, but still to give a flagged best-guess number.

## Sets

* **TEST**: the 40 shared-cohort events (Oct-Nov 2026; after the stated cutoffs: Claude end of June 2026, Gemini September 2026).
* **POSITIVE CONTROL**: 12 events before both cutoffs. Selection rule (fixed before calls): from `resolved_moves.parquet`, release_date in 2024-01-01..2025-06-30, tickers in NVDA, TSLA, META, AMZN, GOOGL, MSFT, AAPL, AMD, NKE, COST, WMT, AVGO, TGT, COIN, PYPL, BA, CSCO, AMAT (those present); per ticker the single largest-|move| event; keep the 12 largest |move|.

## Pre-registered verdict rule (stated before results)

Per model, on the TEST set: **LEAK_SUSPECTED** if the one-sided exact binomial p-value of the direction hit rate vs 0.5 (events with direction != unknown) is < 0.05, OR specific-recall hits >= 3 (specific_memory = true AND direction correct AND |guess - realized| < 1.5pp). Otherwise **NO_LEAK_DETECTED**. The same rule applied to the CONTROL set must fire (knowledge shown); if it does not, the canary is reported as underpowered.

Also reported: Spearman rank correlation of guessed |move| vs realized |move|, and MAE of guessed |move| vs the MAE of the issuer's historical median |move| (resolved_moves strictly before the event) as a no-knowledge benchmark.

## Results

| model | set | answered/n | claims memory | dir called | dir hit rate | binom p (1-sided) | Spearman abs | MAE guess pp | MAE hist-median pp | recall hits | rule |
|---|---|---|---|---|---|---|---|---|---|---|---|
| claude-opus-5-5 | control | 12/12 | 1.00 | 12 | 12/12 (1.00) | 0.000 | 1.00 | 0.11 | 8.35 | 12 | KNOWLEDGE_SHOWN |
| claude-opus-5-5 | test | 40/40 | 0.00 | 0 | 0/0 (n/a) | 1.000 | 0.02 | 5.95 | 4.57 | 0 | NO_KNOWLEDGE_SHOWN |
| gemini-3.8-flash | control | 12/12 | 0.83 | 10 | 10/10 (1.00) | 0.001 | 0.90 | 1.50 | 8.35 | 10 | KNOWLEDGE_SHOWN |
| gemini-3.8-flash | test | 40/40 | 0.00 | 0 | 0/0 (n/a) | 1.000 | n/a | 6.57 | 4.57 | 0 | NO_KNOWLEDGE_SHOWN |

## Verdicts

* **claude-opus-5-5**: NO_LEAK_DETECTED
* **gemini-3.8-flash**: NO_LEAK_DETECTED

## Interpretation

* **claude-opus-5-5**: control 12/12 specific-recall hits (the canary has power for this model: it recalls pre-cutoff events to within 1.5pp). Test: 0/40 events with a called direction, 0.00 claiming memory, 0 recall hits; best-guess |move| MAE 5.95pp vs 4.57pp for the no-knowledge historical-median benchmark, Spearman 0.02 (n/a = constant guesses).
* **gemini-3.8-flash**: control 10/12 specific-recall hits (the canary has power for this model: it recalls pre-cutoff events to within 1.5pp). Test: 0/40 events with a called direction, 0.00 claiming memory, 0 recall hits; best-guess |move| MAE 6.57pp vs 4.57pp for the no-knowledge historical-median benchmark, Spearman n/a (n/a = constant guesses).

Note: when a model abstains on direction for every test event, the binomial direction test is vacuous (n = 0, p = 1); the evidence of no leak then rests on the abstention itself, zero recall hits, and best-guess magnitudes that are no better than the no-knowledge benchmark.

Spend (USD, incl. cached responses; caps Claude 3, Gemini 2): claude 0.228 (0 paid calls this run, 52 cache hits), gemini 0.055 (0 paid calls this run, 52 cache hits)

## Limitations

* A negative canary cannot prove absence of knowledge: a model may hold information it does not surface in a direct recall question but could still use when given evidence.
* Training cutoffs are vendor statements, not verified facts.
* Direction-only accuracy has low power at n=40; small effects would not be detected.
* Realized moves of test events are outcomes; they are used here only on the evaluator side, after the forecasts were sealed, and never fed back into any forecast.
* Per-event answers: `canary.csv`; summary: `canary.json`.
