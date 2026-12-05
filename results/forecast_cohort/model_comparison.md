# Move-forecast model comparison (shared manifest)

WIS = weighted interval score (K=2, 50/80% intervals + median); lower is better.

| model | n | mean WIS | median AE(Q0.5) | coverage 50% | coverage 80% | Brier p_exceed (n) |
|---|---|---|---|---|---|---|
| HIST_BASELINE | 40 | 0.0320 | 0.0440 | 0.47 | 0.80 | 0.240 (39) |
| claude-opus-5-5 | 40 | 0.0299 | 0.0398 | 0.38 | 0.68 | 0.210 (39) |
| gemini-3.8-flash | 40 | 0.0302 | 0.0405 | 0.40 | 0.72 | 0.219 (39) |

Paired WIS differences (a - b, negative = a better), event-cluster bootstrap by release date:

| a | b | n events | clusters | mean diff | 80% interval |
|---|---|---|---|---|---|
| claude-opus-5-5 | HIST_BASELINE | 40 | 25 | -0.00214 | [-0.00394, -0.00032] |
| gemini-3.8-flash | HIST_BASELINE | 40 | 25 | -0.00176 | [-0.00289, -0.00063] |
| claude-opus-5-5 | gemini-3.8-flash | 40 | 25 | -0.00038 | [-0.00132, 0.00059] |
