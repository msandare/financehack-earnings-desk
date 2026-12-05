# Shared-cohort move forecasts (40 events, Oct 1 - Nov 30, 2026)
Per-event forecast records and realized moves behind the 40-event model table in SUBMISSION.md. No option quotes.
- `forecasts.csv`: 120 rows = 40 events x {HIST_BASELINE, AGENT claude-opus-5-5, AGENT gemini-3.8-flash}; quantiles q10..q90 of
  |close(N)/close(S) - 1|, p_exceed, im_f (option-implied move, a derived scalar), issued_at <= t_f (15:30 ET on S), prompt_hash.
- `realized_moves.csv`: m = |close(N)/close(S) - 1| per event (split-adjusted closes), available after N's close.
- `shared_manifest.csv`: the outcome-blind event list (TDD 8.2) and denominators.
- `model_comparison.md` / `.json`: WIS, median abs error, coverage, Brier, paired differences with event-cluster bootstrap
  (clusters = release dates; 2000 resamples, seed 20261205, 80% intervals); `per_event` holds each event's scores.
Recompute: score `forecasts.csv` against `realized_moves.csv` with `desk.forecast.scoring` (WIS per TDD 8.4).
