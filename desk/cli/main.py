"""CLI entry for ``python -m desk`` and the ``desk`` script: the section 16.2 command surface (A10).

Each command dispatches lazily to ``"module:function"`` from ``desk.cli.registry``; the target is imported only
when its command runs. Missing targets print ``not implemented yet (owner <ticket>)`` and exit 3.

NOT FOR DEPLOYMENT: local hackathon CLI. Secrets are env vars only and are never printed or written.
"""
from __future__ import annotations

import argparse
import sys
from datetime import UTC, datetime
from decimal import InvalidOperation
from pathlib import Path

import yaml

from desk.cli import registry
from desk.cli.dispatch import not_implemented, resolve_target
from desk.contracts.config import REPO_ROOT, Config, load_config

DEFAULT_CONFIG_ARG = "config/hack.yaml"
EPILOG = ("Exit codes: 0 ok, 1 command failure, 2 usage/config error, 3 target not implemented yet. "
          "Secrets are read from environment variables only (16.1, 22.9) and are never printed. "
          "Local CLI, NOT FOR DEPLOYMENT.")


def _common() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(add_help=False)
    p.add_argument("--config", default=DEFAULT_CONFIG_ARG, metavar="PATH",
                   help="secret-free YAML config (default: %(default)s)")
    p.add_argument("--runs-dir", dest="runs_dir_arg", default=None, metavar="DIR",
                   help="runs root (default: $DESK_RUNS_DIR, else ./runs)")
    return p


def build_parser() -> argparse.ArgumentParser:
    common = _common()
    top = argparse.ArgumentParser(
        prog="desk", description="Earnings-options paper desk (TDD v2.1 rev3, section 16.2 commands).",
        epilog=EPILOG)
    top.set_defaults(_cmd=None, _parser=top)
    subs = top.add_subparsers(title="commands", metavar="COMMAND")
    groups: dict[str, argparse._SubParsersAction] = {}
    for cmd in registry.COMMANDS:
        words = cmd.name.split()
        if len(words) == 1:
            p = subs.add_parser(words[0], parents=[common], help=cmd.help, description=cmd.help, epilog=EPILOG)
        else:
            head, tail = words[0], " ".join(words[1:])
            if head not in groups:
                gp = subs.add_parser(head, help=f"{head} commands", description=f"{head} commands")
                gp.set_defaults(_cmd=None, _parser=gp)
                groups[head] = gp.add_subparsers(title=f"{head} commands", metavar="SUBCOMMAND")
            p = groups[head].add_parser(tail, parents=[common], help=cmd.help, description=cmd.help,
                                        epilog=EPILOG)
        for a in cmd.args:
            p.add_argument(*a.flags, **a.kwargs)
        p.set_defaults(_cmd=cmd.name, _parser=p)
    return top


def resolve_config_path(arg: str | None) -> Path:
    p = Path(arg or DEFAULT_CONFIG_ARG)
    if p.is_absolute() or p.exists():
        return p
    alt = REPO_ROOT / p
    return alt if alt.exists() else p


def _load(cmd: registry.Command, args: argparse.Namespace) -> tuple[Config | None, int | None]:
    from desk.cli.config_check import validate_config

    args.config_path = resolve_config_path(args.config)
    args.config_load_error = None
    args.config_errors = []
    args.config_warnings = []
    try:
        cfg = load_config(args.config_path)
        errors, warnings = validate_config(cfg)
    except (OSError, yaml.YAMLError, KeyError, TypeError, ValueError, InvalidOperation, AttributeError) as e:
        msg = f"cannot load config {args.config_path}: {type(e).__name__}: {e}"
        if cmd.name == "doctor":
            args.config_load_error = msg
            return None, None
        print(f"desk: {msg}", file=sys.stderr)
        return None, 2
    args.config_errors, args.config_warnings = errors, warnings
    if cmd.name != "doctor":
        for w in warnings:
            print(f"desk: config warning: {w}", file=sys.stderr)
        if errors:
            for err in errors:
                print(f"desk: config error: {err}", file=sys.stderr)
            return cfg, 2
    return cfg, None


def _card_mode(cmd: registry.Command, args: argparse.Namespace) -> str:
    if cmd.card_mode:
        return cmd.card_mode
    mode = getattr(args, "mode", None)
    if mode:
        return str(mode).upper()
    rd = getattr(args, "run_dir", None)
    if rd is not None:
        from desk.cli.runcard import read_run_card
        card = read_run_card(rd) or {}
        if card.get("mode"):
            return str(card["mode"])
    return "HISTORICAL"


def _write_command_card(cmd: registry.Command, args: argparse.Namespace, cfg: Config | None, rc: int) -> None:
    """16.2 'every command writes a run card': <runs>/commands/<ts>-<command>/run.json (never touches LAST)."""
    from desk.cli.runcard import write_run_card

    now = datetime.now(UTC)
    run_id = f"{now.strftime('%Y%m%dT%H%M%S%fZ')}-{cmd.name.replace(' ', '-')}"
    notes = f"command={cmd.name}; exit={rc}"
    rd = getattr(args, "run_dir", None)
    if rd is not None:
        notes += f"; run={Path(rd).name}"
    try:
        write_run_card(Path(args.runs_dir) / "commands" / run_id, run_id=run_id, mode=_card_mode(cmd, args),
                       cfg=cfg, adapters={}, provider_costs={}, model_artifact_ids={}, sponsors=None,
                       notes=notes, created_at=now)
    except (OSError, ValueError) as e:
        print(f"desk: warning: command run card not written: {e}", file=sys.stderr)


def main(argv: list[str] | None = None) -> int:
    from desk.cli.runcard import default_runs_root, resolve_run

    argv = list(sys.argv[1:] if argv is None else argv)
    parser = build_parser()
    try:
        args = parser.parse_args(argv)
    except SystemExit as e:  # --help (0) and usage errors (2)
        return e.code if isinstance(e.code, int) else (0 if e.code is None else 2)
    if args._cmd is None:
        args._parser.print_help()
        return 2
    cmd = registry.BY_NAME[args._cmd]
    if cmd.name == "replay" and args.mode is None:
        args.mode = "fixture" if args.fixtures else "historical"

    cfg, rc = _load(cmd, args)
    if rc is not None:
        return rc
    args.runs_dir = default_runs_root(args.runs_dir_arg).resolve()
    args.runs_root = args.runs_dir  # alias some targets read

    spec = cmd.handler or cmd.target
    fn = resolve_target(spec)
    if fn is None:
        return not_implemented(cmd.name, spec, cmd.owner)

    if cmd.needs_run:
        try:
            args.run_dir = resolve_run(args.runs_dir, args.run).resolve()
        except FileNotFoundError as e:
            print(f"desk {cmd.name}: {e}", file=sys.stderr)
            return 2
        # Targets that re-resolve args.run themselves get the absolute run directory, never a cwd-relative id.
        args.run_ref, args.run = args.run, str(args.run_dir)

    try:
        out = fn(args, cfg)
    except KeyboardInterrupt:
        print(f"desk {cmd.name}: interrupted", file=sys.stderr)
        return 130
    rc = 0 if out is None else int(out)
    if cmd.name != "replay" and rc != 3:  # replay writes one card per run directory
        _write_command_card(cmd, args, cfg, rc)
    return rc


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
