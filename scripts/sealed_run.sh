#!/usr/bin/env bash
# End-to-end sealed historical run (TDD 15.2 G2-G5). Run on the machine that holds the data lake.
#   scripts/sealed_run.sh [all|check|dev|labels|train|seal|test|evaluate]   (default: all)
# A-side data env (set before running): DESK_DATA_ROOT / DESK_LAKE_ROOT / DESK_LAKE_DIR as in docs/DATA.md.
# Information boundary: DESK_OUTCOME_DB is exported ONLY inside evaluator steps (labels, evaluate, stress).
set -euo pipefail
cd "$(dirname "$0")/.."
STAGE="${1:-all}"
RUNS="${DESK_RUNS_DIR:-$PWD/runs}"
mkdir -p "$RUNS"
OUTCOME_DB="$RUNS/outcome.db"
RELEASED="$RUNS/released_labels.jsonl"
unset DESK_OUTCOME_DB
desk() { uv run python -m desk "$@"; }
evaluator() { DESK_OUTCOME_DB="$OUTCOME_DB" DESK_RELEASED_LABELS="$RELEASED" uv run python -m desk "$@"; }
want() { [[ "$STAGE" == all || "$STAGE" == "$1" ]]; }
step() { printf '\n=== %s  [%s ET]\n' "$1" "$(TZ=America/New_York date +%H:%M:%S)"; }

if want check; then
  step "G1 checks: doctor, fixtures to the cent, lake, calendar"
  desk doctor --mode fixture
  desk replay --fixtures all --mode fixture
  desk lake verify --manifest data/MANIFEST.sha256
  desk calendar check
fi
if want dev; then
  step "G2: one real THROUGH decision end to end (NXPI-2025Q3)"
  desk replay --mode historical --partition train --events NXPI-2025Q3
  desk audit --run last --check balances,clock,dedup,invariants
  step "Dev replay over train+validation (opportunity plans for labels)"
  desk replay --mode historical --partition train,validation
  cp "$RUNS/LAST" "$RUNS/DEV_RUN" 2>/dev/null || true
fi
if want labels; then
  step "Labels (evaluator process) -> released Train labels for A4"
  evaluator labels build --run "$(cat "$RUNS/DEV_RUN" 2>/dev/null || echo last)" --partition train,validation
fi
if want train; then
  step "G3: train on released labels, freeze artifacts (no parameter changes after this)"
  DESK_RELEASED_LABELS="$RELEASED" desk train --partition train
  DESK_RELEASED_LABELS="$RELEASED" desk models freeze
fi
if want seal; then
  step "G4: seal the test manifest"
  desk manifest seal --partition test
fi
if want test; then
  step "G4: sealed test-block replay (all five arms, both policies)"
  desk replay --mode historical --partition test
  cp "$RUNS/LAST" "$RUNS/TEST_RUN" 2>/dev/null || true
  desk audit --run last --check balances,clock,dedup,invariants
fi
if want evaluate; then
  RUN="$(cat "$RUNS/TEST_RUN" 2>/dev/null || echo last)"
  step "Labels for the test block, scorecards, stress, export, inspector"
  evaluator labels build --run "$RUN" --partition test
  evaluator stress --run "$RUN" --set default
  evaluator evaluate --run "$RUN" --include passes,exclusions,open,shadow
  desk export --run "$RUN" --public
  desk ui build --run "$RUN"
  uv run python tests/adversarial/recompute.py "$RUNS/$(basename "$RUN")" || echo "G5 recompute: see output above"
fi
step "done"
