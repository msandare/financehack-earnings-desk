"""A12 mutation harness (TDD 14.7 step 5, Q15): CI MUST fail on every seeded mutant.

For each mutant in mutants.yaml:
  1. copy the repository (git ls-files equivalent: source files only, no .git/.venv/runs/caches/data) into an
     ABSOLUTE temporary directory;
  2. replace the exact `find` text in `file` with `replace` (it must occur exactly once);
  3. run the mutant's `tests` there with cwd and PYTHONPATH set to that absolute directory, inside a Python process
     that first asserts `desk` was imported from the copy (a relative path silently imports the original checkout
     through the editable install and every mutant falsely "survives");
  4. classify:
       KILLED          tests ran and failed (pytest exit 1)
       SURVIVED        tests passed (exit 0) -> the test suite does not detect this defect
       NOT_APPLICABLE  file missing, find text absent / ambiguous, or a TODO placeholder
       ERROR           collection error, no tests ran, usage error, timeout, or the import came from elsewhere
                       (a crash is not a kill)
     Before any mutant runs, the same test selection must pass on an unmutated copy (BASELINE); a failing baseline
     makes every mutant on that selection BASELINE_FAILED.

Exit status: 0 only if every selected mutant is KILLED.

Usage:
  uv run python tests/acceptance/mutation/run_mutants.py                 # all mutants
  uv run python tests/acceptance/mutation/run_mutants.py --ids M00-money-target-ceiling
  uv run python tests/acceptance/mutation/run_mutants.py --json report.json --keep
"""
from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path

import yaml

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[2]
DEFAULT_SPEC = HERE / "mutants.yaml"

EXCLUDE_DIRS = {".git", ".venv", "venv", "runs", "__pycache__", ".pytest_cache", ".ruff_cache", ".mypy_cache",
                ".import_linter_cache", "node_modules", "build", "dist", ".idea", ".vscode", "data"}
EXCLUDE_SUFFIXES = {".pyc", ".pyo", ".db", ".db-journal", ".db-wal", ".db-shm", ".parquet"}
KEEP_UNDER_DATA = {"MANIFEST.sha256", "README.md"}

# Runs inside the mutant copy: assert the import origin, then hand over to pytest.
_RUNNER = r"""
import os, sys
root = os.path.realpath(os.environ["A12_MUTANT_ROOT"])
import desk
origin = os.path.realpath(desk.__file__)
if not origin.startswith(root + os.sep):
    print(f"A12_IMPORT_ORIGIN_MISMATCH desk imported from {origin}, expected under {root}", file=sys.stderr)
    sys.exit(97)
print(f"A12_IMPORT_ORIGIN_OK {origin}")
import pytest
sys.exit(pytest.main(sys.argv[1:]))
"""


@dataclass
class Mutant:
    id: str
    description: str
    file: str
    find: str
    replace: str
    tests: list[str]
    catalog: str = ""
    todo: bool = False


@dataclass
class Result:
    id: str
    status: str
    detail: str = ""
    seconds: float = 0.0
    returncode: int | None = None
    tests: list[str] = field(default_factory=list)


def load_mutants(spec: Path) -> list[Mutant]:
    raw = yaml.safe_load(spec.read_text(encoding="utf-8"))
    out = []
    for m in raw["mutants"]:
        find = str(m.get("find", ""))
        out.append(Mutant(id=str(m["id"]), description=str(m.get("description", "")), file=str(m["file"]),
                          find=find, replace=str(m.get("replace", "")), tests=[str(t) for t in m["tests"]],
                          catalog=str(m.get("catalog", "")),
                          todo=bool(m.get("todo", False)) or find.strip().startswith("TODO")))
    ids = [m.id for m in out]
    dup = {i for i in ids if ids.count(i) > 1}
    if dup:
        raise SystemExit(f"duplicate mutant ids: {sorted(dup)}")
    return out


def _wanted(rel: Path) -> bool:
    parts = rel.parts
    if any(p in EXCLUDE_DIRS for p in parts[:-1]):
        # data/ keeps only its manifest and README (mirrors .gitignore)
        if parts[0] == "data" and len(parts) == 2 and parts[1] in KEEP_UNDER_DATA:
            return True
        return False
    if rel.suffix in EXCLUDE_SUFFIXES:
        return False
    if parts[-1] in {".DS_Store"} or parts[-1].startswith(".env"):
        return False
    return True


def copy_repo(src: Path, dst: Path) -> int:
    """Copy source files (git ls-files equivalent without invoking git). Returns the file count."""
    n = 0
    for dirpath, dirnames, filenames in os.walk(src):
        d = Path(dirpath)
        rel_dir = d.relative_to(src)
        dirnames[:] = [x for x in dirnames if x not in EXCLUDE_DIRS or (rel_dir == Path(".") and x == "data")]
        for f in filenames:
            rel = rel_dir / f
            if not _wanted(rel):
                continue
            target = dst / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(d / f, target)
            n += 1
    return n


def run_tests(root: Path, tests: list[str], timeout: int) -> tuple[int, str]:
    env = {k: v for k, v in os.environ.items() if k not in ("PYTHONPATH", "PYTHONHOME")}
    env["PYTHONPATH"] = str(root)            # ABSOLUTE: a relative path re-imports the original checkout
    env["A12_MUTANT_ROOT"] = str(root)
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    env.pop("DESK_OUTCOME_DB", None)
    cmd = [sys.executable, "-c", _RUNNER, "-x", "-p", "no:cacheprovider", "--rootdir", str(root),
           "-c", str(root / "pyproject.toml"), *tests]
    try:
        p = subprocess.run(cmd, cwd=root, env=env, capture_output=True, text=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        return -9, f"timeout after {timeout}s"
    return p.returncode, (p.stdout + "\n" + p.stderr)


def classify(rc: int, out: str) -> tuple[str, str]:
    if rc == 97 or "A12_IMPORT_ORIGIN_OK" not in out:
        return "ERROR", "import did not come from the mutant copy: " + _tail(out)
    if rc == 1:
        return "KILLED", _summary(out)
    if rc == 0:
        return "SURVIVED", _summary(out)
    if rc == 5:
        return "ERROR", "no tests collected (exit 5): " + _summary(out)
    if rc == -9:
        return "ERROR", out
    return "ERROR", f"pytest exit {rc} (collection/usage error is a crash, not a kill): " + _tail(out)


_COUNTS = re.compile(r"\b\d+ (failed|passed|error|errors|skipped)\b|no tests ran")


def _summary(out: str) -> str:
    lines = [ln.strip() for ln in out.splitlines() if ln.strip()]
    counts = next((ln for ln in reversed(lines) if _COUNTS.search(ln) and not ln.startswith("E ")), "")
    first_fail = next((ln for ln in lines if ln.startswith(("FAILED ", "ERROR "))), "")
    return " | ".join(x for x in (counts, first_fail) if x) or _tail(out)


def _tail(out: str, n: int = 6) -> str:
    return " | ".join(ln.strip() for ln in out.strip().splitlines()[-n:])


def _existing(root: Path, tests: list[str]) -> list[str]:
    return [t for t in tests if (root / t.split("::")[0]).exists()]


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--spec", type=Path, default=DEFAULT_SPEC)
    ap.add_argument("--repo", type=Path, default=REPO)
    ap.add_argument("--ids", nargs="*", help="run only these mutant ids")
    ap.add_argument("--timeout", type=int, default=600, help="seconds per test run")
    ap.add_argument("--json", type=Path, help="write the report as JSON")
    ap.add_argument("--keep", action="store_true", help="keep temporary copies for inspection")
    args = ap.parse_args(argv)

    repo = args.repo.resolve()
    mutants = load_mutants(args.spec)
    if args.ids:
        unknown = set(args.ids) - {m.id for m in mutants}
        if unknown:
            print(f"unknown mutant ids: {sorted(unknown)}", file=sys.stderr)
            return 2
        mutants = [m for m in mutants if m.id in set(args.ids)]

    work = Path(tempfile.mkdtemp(prefix="a12-mutants-")).resolve()   # ABSOLUTE, symlinks resolved (macOS /var)
    results: list[Result] = []
    baselines: dict[tuple[str, ...], tuple[str, str]] = {}
    try:
        pristine = work / "pristine"
        nfiles = copy_repo(repo, pristine)
        print(f"copied {nfiles} files from {repo} -> {pristine}")
        for m in mutants:
            t0 = time.monotonic()
            src = pristine / m.file
            if m.todo:
                results.append(Result(m.id, "NOT_APPLICABLE", "TODO placeholder: integrator fills `find` once the "
                                      "code lands", tests=m.tests))
                continue
            if not src.exists():
                results.append(Result(m.id, "NOT_APPLICABLE", f"file not found: {m.file}", tests=m.tests))
                continue
            text = src.read_text(encoding="utf-8")
            count = text.count(m.find)
            if count != 1:
                results.append(Result(m.id, "NOT_APPLICABLE",
                                      f"find text occurs {count} times in {m.file} (need exactly 1)", tests=m.tests))
                continue
            tests = _existing(pristine, m.tests)
            if not tests:
                results.append(Result(m.id, "ERROR", f"none of the test paths exist: {m.tests}", tests=m.tests))
                continue
            key = tuple(tests)
            if key not in baselines:
                rc, out = run_tests(pristine, tests, args.timeout)
                status, detail = classify(rc, out)
                baselines[key] = ("OK" if status == "SURVIVED" else "FAILED", detail)
                print(f"baseline {list(key)}: {baselines[key][0]} ({detail})")
            if baselines[key][0] != "OK":
                results.append(Result(m.id, "BASELINE_FAILED", f"unmutated tests do not pass: {baselines[key][1]}",
                                      tests=tests))
                continue
            mdir = work / m.id
            shutil.copytree(pristine, mdir)
            target = mdir / m.file
            target.write_text(text.replace(m.find, m.replace, 1), encoding="utf-8")
            rc, out = run_tests(mdir, tests, args.timeout)
            status, detail = classify(rc, out)
            results.append(Result(m.id, status, detail, round(time.monotonic() - t0, 1), rc, tests))
            if not args.keep:
                shutil.rmtree(mdir, ignore_errors=True)
    finally:
        if not args.keep:
            shutil.rmtree(work, ignore_errors=True)
        else:
            print(f"kept {work}")

    width = max([len(r.id) for r in results] + [10])
    print("\nmutation report")
    for r in results:
        print(f"  {r.id:<{width}}  {r.status:<15} {r.detail}")
    counts: dict[str, int] = {}
    for r in results:
        counts[r.status] = counts.get(r.status, 0) + 1
    print("  totals: " + ", ".join(f"{k}={v}" for k, v in sorted(counts.items())))
    if args.json:
        args.json.write_text(json.dumps({"repo": str(repo), "results": [asdict(r) for r in results],
                                         "counts": counts}, indent=1))
    ok = bool(results) and all(r.status == "KILLED" for r in results)
    print("MUTATION GATE: " + ("PASS (every mutant killed)" if ok else "FAIL"))
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
