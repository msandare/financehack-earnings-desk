"""``desk doctor`` (A10): environment health for a mode. Exit 0 when that path is healthy.

Prints env-var NAMES and whether they are set; never a value.
"""
from __future__ import annotations

import argparse
import os
import platform
import sqlite3
import sys
import tempfile
from pathlib import Path

from desk.cli import registry
from desk.cli.dispatch import target_status
from desk.contracts import env as envmod
from desk.contracts.config import REPO_ROOT, Config


class _Report:
    def __init__(self) -> None:
        self.failures = 0
        self.warnings = 0

    def line(self, status: str, what: str) -> None:
        if status == "FAIL":
            self.failures += 1
        elif status == "WARN":
            self.warnings += 1
        print(f"[{status:<4}] {what}")


def env_names() -> list[str]:
    names = [envmod.DESK_DECISION_DB, envmod.DESK_OUTCOME_DB, envmod.DESK_RELEASED_LABELS, envmod.DESK_RUNS_DIR,
             envmod.DESK_LAKE_DIR, *envmod.SECRET_VARS, *envmod.NON_SECRET_VARS]
    return list(dict.fromkeys(names))


def _check_sqlite() -> str:
    with tempfile.TemporaryDirectory(prefix="desk-doctor-") as d:
        con = sqlite3.connect(str(Path(d) / "probe.db"))
        try:
            mode = con.execute("PRAGMA journal_mode=DELETE").fetchone()[0]
            con.execute("CREATE TABLE t (k TEXT PRIMARY KEY, v INTEGER)")
            con.execute("INSERT INTO t VALUES ('a', 1)")
            con.commit()
            assert con.execute("SELECT v FROM t WHERE k='a'").fetchone()[0] == 1
        finally:
            con.close()
    return f"sqlite {sqlite3.sqlite_version} usable (journal_mode={mode})"


def doctor(args: argparse.Namespace, cfg: Config | None) -> int:
    mode = getattr(args, "mode", "fixture") or "fixture"
    r = _Report()
    print(f"desk doctor --mode {mode}")

    # Python
    ok_py = sys.version_info[:2] >= (3, 12)
    r.line("OK" if ok_py else "FAIL", f"python {platform.python_version()} (requires >= 3.12)")

    # Config
    load_err = getattr(args, "config_load_error", None)
    if cfg is None:
        r.line("FAIL", load_err or "config not loaded")
    else:
        r.line("OK", f"config {cfg.path} hash={cfg.hash}")
        for e in getattr(args, "config_errors", []) or []:
            r.line("FAIL", f"config: {e}")
        for w in getattr(args, "config_warnings", []) or []:
            r.line("WARN", f"config: {w}")

    # Fixtures
    from desk.contracts.fixture import all_fixture_ids, load_fixture
    for fid in all_fixture_ids():
        try:
            fx = load_fixture(fid, cfg) if cfg is not None else load_fixture(fid)
            r.line("OK", f"fixture {fid}: run_id={fx.run_id} plans={len(fx.plans)} events={len(fx.events)}")
        except Exception as e:  # noqa: BLE001 - any failure to load is a fixture-path failure
            r.line("FAIL", f"fixture {fid}: {type(e).__name__}: {e}")

    # Environment variables: names only
    for name in env_names():
        r.line("INFO", f"env {name}: {'SET' if os.environ.get(name) else 'unset'}")
    if os.environ.get(envmod.DESK_OUTCOME_DB):
        r.line("WARN", f"{envmod.DESK_OUTCOME_DB} is SET in this process: it must be set only for the evaluator "
                       "process (4.5); unset it for decision-side commands")

    # Runs dir writable
    runs = Path(getattr(args, "runs_dir", None) or "runs")
    try:
        runs.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(dir=runs, prefix=".doctor-", delete=True) as fh:
            fh.write(b"ok")
        r.line("OK", f"runs dir writable: {runs.resolve()}")
    except OSError as e:
        r.line("FAIL", f"runs dir not writable: {runs}: {e}")

    # SQLite
    try:
        r.line("OK", _check_sqlite())
    except Exception as e:  # noqa: BLE001
        r.line("FAIL", f"sqlite unusable: {type(e).__name__}: {e}")

    # Mode-specific (historical / forward_shadow need the lake and a decision store)
    if mode != "fixture":
        manifest = REPO_ROOT / "data" / "MANIFEST.sha256"
        r.line("OK" if manifest.is_file() else "FAIL", f"data manifest {manifest}: "
               f"{'present' if manifest.is_file() else 'missing (run lake verify after acquisition)'}")
        lake = Path(os.environ.get(envmod.DESK_LAKE_DIR) or REPO_ROOT / "data" / "lake")
        r.line("OK" if lake.is_dir() else "FAIL", f"lake dir {lake}: {'present' if lake.is_dir() else 'missing'}")
        if not os.environ.get(envmod.DESK_DECISION_DB):
            r.line("WARN", f"{envmod.DESK_DECISION_DB} unset: the decision store location is not configured")

    # Registry targets (no target module is imported)
    print("\ncommand targets:")
    width = max(len(c.name) for c in registry.COMMANDS)
    present = 0
    total = 0
    for c in registry.COMMANDS:
        for spec in (c.target, *c.extra_targets):
            total += 1
            st = target_status(spec)
            present += st == "present"
            print(f"  {c.name:<{width}}  {spec:<45} {c.owner:<4} {st}")
    print(f"  {present}/{total} targets present (missing targets exit 3 until their owner lands them)")

    verdict = "healthy" if r.failures == 0 else f"UNHEALTHY ({r.failures} failure(s))"
    print(f"\ndoctor: {mode} path {verdict}; {r.warnings} warning(s)")
    return 0 if r.failures == 0 else 1
