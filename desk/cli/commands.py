"""A10 handlers that wrap owner helpers: replay (fixture mode), audit, ui build.

Owner functions are resolved lazily (desk.cli.dispatch.resolve_target) so this module imports nothing from
desk.execution or ui at import time.
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

from desk.cli import registry
from desk.cli.dispatch import not_implemented, resolve_target, split_csv
from desk.contracts.config import Config
from desk.contracts.env import RUN_FILES

FIXTURE_ADAPTERS = {
    "quotes": {"impl": "fixture (in-memory FixtureQuoteSource)", "durable": False},
    "bars": {"impl": "fixture (in-memory FixtureBarSource)", "durable": False},
    "plans": {"impl": "fixture plans (WF-0/GF json)", "durable": False},
    "run_files": {"impl": "run directory files (16.3)", "durable": True},
}


def replay(args: argparse.Namespace, cfg: Config) -> int:
    """--mode fixture: replay_fixtures + PASS/FAIL per fixture. Other modes: desk.execution.cli:replay."""
    from desk.contracts.fixture import all_fixture_ids

    if args.mode != "fixture":
        if args.fixtures:
            print("desk replay: --fixtures is only valid with --mode fixture", file=sys.stderr)
            return 2
        fn = resolve_target("desk.execution.cli:replay")
        if fn is None:
            return not_implemented("replay", "desk.execution.cli:replay", "A8")
        return int(fn(args, cfg) or 0)

    known = all_fixture_ids()
    wanted = split_csv(args.fixtures) or ["all"]
    ids = known if wanted == ["all"] else wanted
    unknown = [f for f in ids if f not in known]
    if unknown:
        print(f"desk replay: unknown fixture id(s) {', '.join(unknown)}; known: {', '.join(known)}",
              file=sys.stderr)
        return 2
    fn = resolve_target("desk.execution.cli:replay_fixtures")
    if fn is None:
        return not_implemented("replay", "desk.execution.cli:replay_fixtures", "A8")

    from desk.cli.runcard import mark_last, write_run_card

    runs_root = Path(args.runs_dir)
    results = list(fn(ids, runs_root, cfg) or [])
    seen = set()
    failed = 0
    last_dir = None
    for fixture_id, run_dir, mismatches in results:
        seen.add(fixture_id)
        mismatches = list(mismatches or [])
        status = "PASS" if not mismatches else "FAIL"
        failed += bool(mismatches)
        print(f"{status} {fixture_id}  {run_dir}  ({len(mismatches)} mismatch{'es' if len(mismatches) != 1 else ''})")
        for m in mismatches:
            print(f"    - {m}")
        if run_dir is not None:
            rd = Path(run_dir)
            last_dir = rd
            if rd.is_dir() and not (rd / RUN_FILES["run_card"]).exists():
                write_run_card(rd, run_id=rd.name, mode="FIXTURE", cfg=cfg, adapters=FIXTURE_ADAPTERS,
                               provider_costs={}, model_artifact_ids={}, sponsors=None,
                               notes=f"fixture={fixture_id}; written by desk replay (A10)")
    for fixture_id in ids:
        if fixture_id not in seen:
            failed += 1
            print(f"FAIL {fixture_id}  (no result returned by replay_fixtures)")
    if last_dir is not None and last_dir.is_dir():
        mark_last(runs_root, last_dir)
    total = len(ids)
    print(f"replay --mode fixture: {total - failed}/{total} fixtures PASS")
    return 0 if failed == 0 else 1


def audit(args: argparse.Namespace, cfg: Config) -> int:
    """desk.execution.cli:audit_run(run_dir, checks) -> list of failures; prints PASS/FAIL."""
    checks = split_csv(args.check)
    bad = [c for c in checks if c not in registry.AUDIT_CHECKS]
    if bad or not checks:
        print(f"desk audit: unknown or empty --check {', '.join(bad)}; choose from "
              f"{', '.join(registry.AUDIT_CHECKS)}", file=sys.stderr)
        return 2
    fn = resolve_target("desk.execution.cli:audit_run")
    if fn is None:
        legacy = resolve_target("desk.execution.cli:audit")
        if legacy is None:
            return not_implemented("audit", "desk.execution.cli:audit_run", "A8")
        return int(legacy(args, cfg) or 0)
    failures = [str(f) for f in (fn(Path(args.run_dir), checks) or [])]
    for f in failures:
        print(f"FAIL {f}")
    print(f"audit {Path(args.run_dir).name} [{','.join(checks)}]: "
          f"{'PASS' if not failures else f'FAIL ({len(failures)})'}")
    return 0 if not failures else 1


def ui_build(args: argparse.Namespace, cfg: Config) -> int:
    fn = resolve_target("ui.inspector:build_inspector")
    if fn is None:
        return not_implemented("ui build", "ui.inspector:build_inspector", "A11")
    out = Path(args.out) if getattr(args, "out", None) else None
    index = fn(Path(args.run_dir), out)
    print(f"inspector: {index}")
    return 0
