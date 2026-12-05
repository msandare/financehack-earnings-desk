"""Command registry for the section 16.2 CLI surface (A10).

Pure data: nothing here imports a target. Each command maps to a ``"module:function"`` target with signature
``fn(args: argparse.Namespace, cfg: Config) -> int`` that its owner implements. A few commands go through a local
A10 handler first (``handler``) that calls the owner's helper functions (``target`` and ``extra_targets``).
``docs/CLI_TARGETS.md`` is generated from this table (``targets_markdown``).
"""
from __future__ import annotations

from dataclasses import dataclass, field

MODES = ("fixture", "historical", "forward_shadow")
AUDIT_CHECKS = ("balances", "clock", "dedup", "invariants")


@dataclass(frozen=True)
class Arg:
    flags: tuple[str, ...]
    kwargs: dict = field(default_factory=dict)


@dataclass(frozen=True)
class Command:
    name: str                        # "lake verify"
    target: str                      # owner's "module:function"
    owner: str                       # ticket that implements the target
    help: str
    args: tuple[Arg, ...] = ()
    handler: str | None = None       # local A10 wrapper "module:function" (called instead of target)
    extra_targets: tuple[str, ...] = ()   # further owner functions the handler calls
    needs_run: bool = False          # resolves --run into args.run_dir before dispatch
    card_mode: str | None = None     # run-card mode for the command card (None: from --mode or the run)
    example: str = ""


def _run(default: str = "last") -> Arg:
    return Arg(("--run",), {"default": default, "metavar": "ID|last",
                            "help": "run id, run directory, or 'last' (default: %(default)s)"})


def _partition(default: str | None) -> Arg:
    return Arg(("--partition",), {"default": default, "metavar": "P[,P]",
                                  "help": "comma-separated partitions (train, validation, test, shared, "
                                          "prospective, fixture); default: %(default)s"})


COMMANDS: tuple[Command, ...] = (
    # environment and fixtures
    Command("doctor", "desk.cli.doctor:doctor", "A10",
            "Check Python, config, fixtures, env-var presence (names only), runs dir, SQLite and command targets.",
            (Arg(("--mode",), {"choices": MODES, "default": "fixture",
                               "help": "which path to check (default: %(default)s)"}),),
            example="python -m desk doctor --mode fixture"),
    Command("replay", "desk.execution.cli:replay", "A8",
            "Replay fixtures (--mode fixture: GF-1..GF-3 to the cent, PASS/FAIL per fixture) or a partition "
            "(--mode historical).",
            (Arg(("--fixtures",), {"default": None, "metavar": "all|ID[,ID]",
                                   "help": "fixture ids (WF-0, GF-1, GF-2, GF-3) or 'all'; implies --mode fixture"}),
             Arg(("--mode",), {"choices": MODES, "default": None,
                               "help": "fixture or historical (default: fixture when --fixtures is given, "
                                       "else historical)"}),
             _partition(None),
             Arg(("--events",), {"default": None, "metavar": "ID[,ID]",
                                 "help": "historical: replay only these event ids (e.g. NXPI-2025Q3)"})),
            handler="desk.cli.commands:replay", extra_targets=("desk.execution.cli:replay_fixtures",),
            example="python -m desk replay --fixtures all --mode fixture"),
    Command("audit", "desk.execution.cli:audit_run", "A8",
            "Audit a run directory: balances, clock, dedup, invariants (10.7).",
            (_run(), Arg(("--check",), {"default": ",".join(AUDIT_CHECKS), "metavar": "C[,C]",
                                        "help": "comma-separated checks (default: %(default)s)"})),
            handler="desk.cli.commands:audit", needs_run=True,
            example="python -m desk audit --run last --check balances,clock,dedup,invariants"),
    # data
    Command("lake verify", "desk.lake.cli:lake_verify", "A2",
            "Verify lake files against the sha256 manifest.",
            (Arg(("--manifest",), {"default": "data/MANIFEST.sha256", "help": "manifest path (default: %(default)s)"}),),
            example="python -m desk lake verify --manifest data/MANIFEST.sha256"),
    Command("lake carryforward-check", "desk.lake.cli:carryforward_check", "A2",
            "Run the 6.4 carry-forward check on a development case.",
            (Arg(("--case",), {"default": "NXPI-2025Q3", "help": "development case event id (default: %(default)s)"}),),
            example="python -m desk lake carryforward-check --case NXPI-2025Q3"),
    Command("calendar build", "desk.providers.events.cli:calendar_build", "A1",
            "Build the event calendar (planned S, N, timing classes, partitions).",
            example="python -m desk calendar build --config config/hack.yaml"),
    Command("calendar check", "desk.providers.events.cli:calendar_check", "A1",
            "Check S/N and timing classes of the built calendar.",
            example="python -m desk calendar check"),
    # research, labels, models
    Command("research run", "desk.research.cli:research_run", "A3",
            "Run research jobs for the given partitions.",
            (_partition("train,validation"),),
            example="python -m desk research run --partition train,validation --config config/hack.yaml"),
    Command("labels build", "desk.evaluation.cli:labels_build", "A9",
            "Build labels and the released-labels file (evaluator process only).",
            (_partition("train,validation"), _run("last"),
             Arg(("--fixture",), {"default": None, "metavar": "ID[,ID]",
                                  "help": "build labels from fixtures instead of a run's opportunities"})),
            example="python -m desk labels build --partition train,validation"),
    Command("train", "desk.models.cli:train", "A4",
            "Fit model artifacts from released labels.",
            (_partition("train"),),
            example="python -m desk train --partition train --config config/hack.yaml"),
    Command("models freeze", "desk.models.cli:models_freeze", "A4",
            "Freeze model artifact ids and training_row_hash values (G3).",
            example="python -m desk models freeze"),
    # forecasts
    Command("forecast run", "desk.forecast.cli:forecast_run", "A6",
            "Issue move forecasts for a cohort.",
            (Arg(("--cohort",), {"default": "shared", "help": "forecast cohort (default: %(default)s)"}),),
            example="python -m desk forecast run --cohort shared --config config/hack.yaml"),
    Command("forecast seal-prospective", "desk.forecast.cli:seal_prospective", "A6",
            "Seal prospective forecasts and their sha256 (prospective/HASHES.txt).",
            (Arg(("--events",), {"required": True, "metavar": "ID[,ID]",
                                 "help": "comma-separated event ids, e.g. AVGO-FY2026Q4,COST-FY2027Q1"}),),
            card_mode="FORWARD_SHADOW",
            example="python -m desk forecast seal-prospective --events AVGO-FY2026Q4,COST-FY2027Q1"),
    # sealed test run and evaluation
    Command("manifest seal", "desk.evaluation.cli:manifest_seal", "A9",
            "Seal the test manifest and its hash (G4).",
            (_partition("test"),),
            example="python -m desk manifest seal --partition test"),
    Command("evaluate", "desk.evaluation.cli:evaluate", "A9",
            "Score a run: scorecard.json and scorecard.md (section 18).",
            (_run(), Arg(("--include",), {"default": "passes,exclusions,open,shadow", "metavar": "X[,X]",
                                          "help": "row groups to include (default: %(default)s)"})),
            needs_run=True,
            example="python -m desk evaluate --run last --include passes,exclusions,open,shadow"),
    Command("stress", "desk.evaluation.cli:stress", "A9",
            "Run the 18.9 stress set on a run: stress.json.",
            (_run(), Arg(("--set",), {"default": "default", "help": "stress set name (default: %(default)s)"})),
            needs_run=True,
            example="python -m desk stress --run last --set default"),
    Command("export", "desk.evaluation.cli:export", "A9",
            "Export derived rows of a run (--public: no raw quotes, no outcome store).",
            (_run(), Arg(("--public",), {"action": "store_true", "help": "public export (derived rows only)"})),
            needs_run=True,
            example="python -m desk export --run last --public"),
    Command("promotion check", "desk.evaluation.promotion:cli", "A9",
            "Evaluate the H5 promotion criteria C1-C4 (8.5) per agent model: promotion.json and promotion.md.",
            (Arg(("--forecasts",), {"default": "results/forecast_cohort/forecasts.csv",
                                    "help": "forecast rows CSV (default: %(default)s)"}),
             Arg(("--realized",), {"default": "results/forecast_cohort/realized_moves.csv",
                                   "help": "realized moves CSV (default: %(default)s)"}),
             Arg(("--pseudo-prospective-from",), {"default": None, "metavar": "YYYY-MM-DD",
                                                  "help": "C4 PSEUDO-PROSPECTIVE mode: events released on or "
                                                          "after this date form the held-out segment"}),
             Arg(("--out",), {"default": None, "help": "output directory (default: new folder under the runs dir)"})),
            example="python -m desk promotion check --forecasts results/forecast_cohort/forecasts.csv "
                    "--realized results/forecast_cohort/realized_moves.csv"),
    # inspector
    Command("ui build", "ui.inspector:build_inspector", "A11",
            "Build the static read-only inspector into <run>/inspector/ (no server, no network).",
            (_run(), Arg(("--out",), {"default": None, "help": "output directory (default: <run>/inspector)"})),
            handler="desk.cli.commands:ui_build", needs_run=True,
            example="python -m desk ui build --run last"),
    # MongoDB Atlas (22.3): qualification and loading a finished run for the inspector / demo
    Command("mongo check", "desk.state.mongo_check:cli", "A7",
            "Qualify MongoDB Atlas (Q37, Q45, Q46) with the MONGODB_URI_* variables; prints variable names only.",
            (Arg(("--no-q45",), {"action": "store_true", "help": "skip the Vector Search check"}),
             Arg(("--no-q46",), {"action": "store_true", "help": "skip the change-stream check"}),
             Arg(("--index-timeout",), {"type": float, "default": 240.0, "metavar": "S",
                                        "help": "seconds to wait for the vector index (default: %(default)s)"}),
             Arg(("--server-timeout-ms",), {"type": int, "default": 15_000, "metavar": "MS",
                                            "help": "server selection timeout per URI (default: %(default)s)"})),
            example="python -m desk mongo check"),
    Command("mongo load", "desk.state.mongo_load:cli", "A7",
            "Load a finished run into Atlas: decision (MONGODB_URI_DECISION), evaluator and public "
            "(MONGODB_URI_EVAL) phases; --evidence indexes public documents. Idempotent; prints no URIs.",
            (Arg(("--run",), {"default": None, "metavar": "ID|last",
                              "help": "run id, run directory, or 'last' (default: last; with --evidence alone no "
                                      "run is loaded)"}),
             Arg(("--pace",), {"type": float, "default": 0.0, "metavar": "S",
                               "help": "seconds to sleep after each new journal event, for a live change stream "
                                       "(default: %(default)s)"}),
             Arg(("--phases",), {"default": "decision,evaluator,public", "metavar": "P[,P]",
                                 "help": "phases to run (default: %(default)s)"}),
             Arg(("--scope",), {"default": None, "help": "journal scope (default: the run id)"}),
             Arg(("--public-dir",), {"default": None, "metavar": "DIR",
                                     "help": "public export directory (default: <run>/public from "
                                             "`desk export --public`)"}),
             Arg(("--labels",), {"default": None, "metavar": "PATH",
                                 "help": "outcome-export labels JSONL (default: <run>/outcome/labels.jsonl)"}),
             Arg(("--evidence",), {"default": None, "metavar": "DIR",
                                   "help": "index *.htm/*.txt documents with a sibling _meta.json "
                                           "(acceptance_datetime) into evidence_chunks"}),
             Arg(("--issuer",), {"default": None,
                                 "help": "issuer for --evidence documents whose _meta.json has none"}),
             Arg(("--dims",), {"type": int, "default": None,
                               "help": "demo embedding dimensions for --evidence (default: 256)"})),
            example="python -m desk mongo load --run last --pace 0.2"),
)

BY_NAME: dict[str, Command] = {c.name: c for c in COMMANDS}


def targets_markdown() -> str:
    """Body of docs/CLI_TARGETS.md (generated; tests check the file matches)."""
    lines = [
        "# CLI command targets (A10)",
        "",
        ("Generated from `desk/cli/registry.py` (`python -c \"from desk.cli.registry import targets_markdown; "
        "print(targets_markdown(), end='')\" > docs/CLI_TARGETS.md`). Do not edit by hand."),
        "",
        ("Every target has the signature `fn(args: argparse.Namespace, cfg: Config) -> int` (0 = ok, 1 = failure)."
        " The CLI imports a target only when its command runs; a missing module or function prints"),
        "`not implemented yet (owner <ticket>)` and exits 3. `python -m desk doctor` lists which targets exist.",
        "",
        "Attributes every target receives on `args`: `config` (as typed), `config_path` (resolved `Path`),",
        "`runs_dir` (`Path`: `--runs-dir`, else `$DESK_RUNS_DIR`, else `./runs`), and the command's options below",
        "**as typed** (comma lists are not split; use `desk.cli.dispatch.split_csv`). Commands with `--run` also get",
        "`run_dir` (absolute `Path`, already resolved; `last` reads `runs/LAST`); `args.run` is then the same",
        "absolute path as a string (the value as typed stays in `args.run_ref`); `args.runs_root` aliases `runs_dir`.",
        "",
        "Run directories: create with `desk.cli.runcard.new_run_dir(runs_root, run_id)` (updates `runs/LAST`) and",
        "write `run.json` with `desk.cli.runcard.write_run_card(...)`. Never put env-var values in a run card.",
        "",
        "| Command | Target | Owner | Options |",
        "| --- | --- | --- | --- |",
    ]
    for c in COMMANDS:
        tgt = f"`{c.target}`"
        if c.extra_targets:
            tgt += " + " + " + ".join(f"`{t}`" for t in c.extra_targets)
        if c.handler:
            tgt += f" (via A10 handler `{c.handler}`)"
        opts = ", ".join(f"`{a.flags[0]}`" for a in c.args) + (", " if c.args else "") + "`--config`"
        lines.append(f"| `{c.example}` | {tgt} | {c.owner} | {opts} |")
    lines += [
        "",
        "## Notes per owner",
        "",
        ("- **A8** `desk.execution.cli`: `replay(args, cfg)` handles `--mode historical|forward_shadow` "
        "(`args.mode` is lower-case; `args.partition` e.g. `test`). `replay_fixtures(fixture_ids, runs_root, "
        "cfg=None) -> list[(fixture_id, run_dir, mismatches)]` serves `--mode fixture`; the CLI prints "
        "PASS/FAIL per fixture, writes `run.json` if the run dir lacks one, and points `runs/LAST` at the last "
        "run dir. `audit_run(run_dir, checks) -> list[str]` returns the failures (empty list = PASS); `checks` is "
        "a list drawn from `balances, clock, dedup, invariants`."),
        ("- **A9** `desk.evaluation.cli`: `labels_build`, `manifest_seal`, `evaluate`, `stress`, `export`. "
        "`evaluate/stress/export` get `args.run_dir`; `args.include`, `args.set`, `args.public`."),
        "- **A1** `desk.providers.events.cli`: `calendar_build`, `calendar_check`.",
        "- **A2** `desk.lake.cli`: `lake_verify` (`args.manifest`), `carryforward_check` (`args.case`).",
        "- **A3** `desk.research.cli`: `research_run` (`args.partition`).",
        "- **A4** `desk.models.cli`: `train` (`args.partition`), `models_freeze`.",
        "- **A6** `desk.forecast.cli`: `forecast_run` (`args.cohort`), `seal_prospective` (`args.events`).",
        ("- Historical replay is `desk.execution.cli:replay` with `--mode historical`; there is no "
        "`desk.policy.cli` target."),
        "",
        "Exit codes: 0 ok, 1 command failure, 2 usage/config/run-resolution error, 3 target not implemented yet.",
        "",
    ]
    return "\n".join(lines)
