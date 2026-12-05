# CLI command targets (A10)

Generated from `desk/cli/registry.py` (`python -c "from desk.cli.registry import targets_markdown; print(targets_markdown(), end='')" > docs/CLI_TARGETS.md`). Do not edit by hand.

Every target has the signature `fn(args: argparse.Namespace, cfg: Config) -> int` (0 = ok, 1 = failure). The CLI imports a target only when its command runs; a missing module or function prints
`not implemented yet (owner <ticket>)` and exits 3. `python -m desk doctor` lists which targets exist.

Attributes every target receives on `args`: `config` (as typed), `config_path` (resolved `Path`),
`runs_dir` (`Path`: `--runs-dir`, else `$DESK_RUNS_DIR`, else `./runs`), and the command's options below
**as typed** (comma lists are not split; use `desk.cli.dispatch.split_csv`). Commands with `--run` also get
`run_dir` (absolute `Path`, already resolved; `last` reads `runs/LAST`); `args.run` is then the same
absolute path as a string (the value as typed stays in `args.run_ref`); `args.runs_root` aliases `runs_dir`.

Run directories: create with `desk.cli.runcard.new_run_dir(runs_root, run_id)` (updates `runs/LAST`) and
write `run.json` with `desk.cli.runcard.write_run_card(...)`. Never put env-var values in a run card.

| Command | Target | Owner | Options |
| --- | --- | --- | --- |
| `python -m desk doctor --mode fixture` | `desk.cli.doctor:doctor` | A10 | `--mode`, `--config` |
| `python -m desk replay --fixtures all --mode fixture` | `desk.execution.cli:replay` + `desk.execution.cli:replay_fixtures` (via A10 handler `desk.cli.commands:replay`) | A8 | `--fixtures`, `--mode`, `--partition`, `--events`, `--config` |
| `python -m desk audit --run last --check balances,clock,dedup,invariants` | `desk.execution.cli:audit_run` (via A10 handler `desk.cli.commands:audit`) | A8 | `--run`, `--check`, `--config` |
| `python -m desk lake verify --manifest data/MANIFEST.sha256` | `desk.lake.cli:lake_verify` | A2 | `--manifest`, `--config` |
| `python -m desk lake carryforward-check --case NXPI-2025Q3` | `desk.lake.cli:carryforward_check` | A2 | `--case`, `--config` |
| `python -m desk calendar build --config config/hack.yaml` | `desk.providers.events.cli:calendar_build` | A1 | `--config` |
| `python -m desk calendar check` | `desk.providers.events.cli:calendar_check` | A1 | `--config` |
| `python -m desk research run --partition train,validation --config config/hack.yaml` | `desk.research.cli:research_run` | A3 | `--partition`, `--config` |
| `python -m desk labels build --partition train,validation` | `desk.evaluation.cli:labels_build` | A9 | `--partition`, `--run`, `--fixture`, `--config` |
| `python -m desk train --partition train --config config/hack.yaml` | `desk.models.cli:train` | A4 | `--partition`, `--config` |
| `python -m desk models freeze` | `desk.models.cli:models_freeze` | A4 | `--config` |
| `python -m desk forecast run --cohort shared --config config/hack.yaml` | `desk.forecast.cli:forecast_run` | A6 | `--cohort`, `--config` |
| `python -m desk forecast seal-prospective --events AVGO-FY2026Q4,COST-FY2027Q1` | `desk.forecast.cli:seal_prospective` | A6 | `--events`, `--config` |
| `python -m desk manifest seal --partition test` | `desk.evaluation.cli:manifest_seal` | A9 | `--partition`, `--config` |
| `python -m desk evaluate --run last --include passes,exclusions,open,shadow` | `desk.evaluation.cli:evaluate` | A9 | `--run`, `--include`, `--config` |
| `python -m desk stress --run last --set default` | `desk.evaluation.cli:stress` | A9 | `--run`, `--set`, `--config` |
| `python -m desk export --run last --public` | `desk.evaluation.cli:export` | A9 | `--run`, `--public`, `--config` |
| `python -m desk promotion check --forecasts results/forecast_cohort/forecasts.csv --realized results/forecast_cohort/realized_moves.csv` | `desk.evaluation.promotion:cli` | A9 | `--forecasts`, `--realized`, `--pseudo-prospective-from`, `--out`, `--config` |
| `python -m desk ui build --run last` | `ui.inspector:build_inspector` (via A10 handler `desk.cli.commands:ui_build`) | A11 | `--run`, `--out`, `--config` |
| `python -m desk mongo check` | `desk.state.mongo_check:cli` | A7 | `--no-q45`, `--no-q46`, `--index-timeout`, `--server-timeout-ms`, `--config` |
| `python -m desk mongo load --run last --pace 0.2` | `desk.state.mongo_load:cli` | A7 | `--run`, `--pace`, `--phases`, `--scope`, `--public-dir`, `--labels`, `--evidence`, `--issuer`, `--dims`, `--config` |

## Notes per owner

- **A8** `desk.execution.cli`: `replay(args, cfg)` handles `--mode historical|forward_shadow` (`args.mode` is lower-case; `args.partition` e.g. `test`). `replay_fixtures(fixture_ids, runs_root, cfg=None) -> list[(fixture_id, run_dir, mismatches)]` serves `--mode fixture`; the CLI prints PASS/FAIL per fixture, writes `run.json` if the run dir lacks one, and points `runs/LAST` at the last run dir. `audit_run(run_dir, checks) -> list[str]` returns the failures (empty list = PASS); `checks` is a list drawn from `balances, clock, dedup, invariants`.
- **A9** `desk.evaluation.cli`: `labels_build`, `manifest_seal`, `evaluate`, `stress`, `export`. `evaluate/stress/export` get `args.run_dir`; `args.include`, `args.set`, `args.public`.
- **A1** `desk.providers.events.cli`: `calendar_build`, `calendar_check`.
- **A2** `desk.lake.cli`: `lake_verify` (`args.manifest`), `carryforward_check` (`args.case`).
- **A3** `desk.research.cli`: `research_run` (`args.partition`).
- **A4** `desk.models.cli`: `train` (`args.partition`), `models_freeze`.
- **A6** `desk.forecast.cli`: `forecast_run` (`args.cohort`), `seal_prospective` (`args.events`).
- Historical replay is `desk.execution.cli:replay` with `--mode historical`; there is no `desk.policy.cli` target.

Exit codes: 0 ok, 1 command failure, 2 usage/config/run-resolution error, 3 target not implemented yet.
