# H5 promotion criteria (TDD 8.5)

Baseline: HIST_BASELINE. C4 mode: **pseudo-prospective (historical, post-model-cutoff)**, cutoff 2026-11-01. Pseudo-prospective results are historical and are never truly prospective.

| Model | C1 paired WIS | C2 exit-bid MAE | C3 gated ROI | C4 prospective | H5 |
| --- | --- | --- | --- | --- | --- |
| claude-opus-5-5 | MET (n=40 mean=-0.00214 hi=-0.00032) | NOT_EVALUABLE (n=0) | NOT_EVALUABLE (n=0) | MET (n=16 mean=-0.00343) | NOT PROMOTED (failing: -; missing: C2, C3) |
| gemini-3.8-flash | MET (n=40 mean=-0.00176 hi=-0.00063) | NOT_EVALUABLE (n=0) | NOT_EVALUABLE (n=0) | MET (n=16 mean=-0.00223) | NOT PROMOTED (failing: -; missing: C2, C3) |

## Reasons

- claude-opus-5-5 C1: MET — mean -0.0021444310 < 0 and upper bound -0.0003207255 < 0 on 40 >= 30 events
- claude-opus-5-5 C2: NOT_EVALUABLE — needs A4 variant forecasts on held-out execution rows
- claude-opus-5-5 C3: NOT_EVALUABLE — needs shadow selection accounts replayed with quotes
- claude-opus-5-5 C4: MET — [pseudo-prospective (historical, post-model-cutoff)] mean -0.003433467311519105275 < 0 on 16 >= 10 events (not truly prospective)
- gemini-3.8-flash C1: MET — mean -0.0017648096 < 0 and upper bound -0.0006296943 < 0 on 40 >= 30 events
- gemini-3.8-flash C2: NOT_EVALUABLE — needs A4 variant forecasts on held-out execution rows
- gemini-3.8-flash C3: NOT_EVALUABLE — needs shadow selection accounts replayed with quotes
- gemini-3.8-flash C4: MET — [pseudo-prospective (historical, post-model-cutoff)] mean -0.002226470855732644775 < 0 on 16 >= 10 events (not truly prospective)
