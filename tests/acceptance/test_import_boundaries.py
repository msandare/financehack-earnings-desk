"""A12: the .importlinter contracts pass on the tree AND bite on planted violations (14.5, Q43).

Each planted violation runs lint-imports on an ABSOLUTE temporary copy of desk/ with PYTHONPATH set to that copy,
so the linter analyses the mutated tree, not this checkout.
"""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
LINT = shutil.which("lint-imports") or str(Path(sys.executable).with_name("lint-imports"))
IGNORE = shutil.ignore_patterns("__pycache__", "*.pyc")


def _lint(tree: Path) -> subprocess.CompletedProcess:
    env = {**os.environ, "PYTHONPATH": str(tree)}
    return subprocess.run([LINT, str(tree / ".importlinter"), "--no-cache", "--no-logo"], cwd=tree, env=env,
                          capture_output=True, text=True, timeout=300)


def _copy_tree() -> Path:
    tmp = Path(tempfile.mkdtemp(prefix="a12-imports-")).resolve()
    shutil.copytree(ROOT / "desk", tmp / "desk", ignore=IGNORE)
    shutil.copy(ROOT / ".importlinter", tmp / ".importlinter")
    return tmp


def _plant(tree: Path, rel: str, code: str) -> None:
    p = tree / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    for parent in p.relative_to(tree).parents:
        if str(parent) != "." and not (tree / parent / "__init__.py").exists():
            (tree / parent / "__init__.py").write_text("")
    p.write_text(code)


pytestmark = pytest.mark.skipif(not Path(LINT).exists(), reason="lint-imports not installed (uv sync --dev)")


def test_contracts_kept_on_current_tree():
    tree = _copy_tree()
    try:
        r = _lint(tree)
        assert r.returncode == 0, r.stdout + r.stderr
        assert "0 broken" in r.stdout
    finally:
        shutil.rmtree(tree, ignore_errors=True)


VIOLATIONS = [
    # (contract name prefix, files to plant)
    ("(a)", {"desk/evaluation/outcome_store.py": "X = 1\n",
             "desk/cli/a12_probe.py": "import desk.evaluation.outcome_store\n"}),
    ("(a)", {"desk/evaluation/outcome_store.py": "X = 1\n",
             "desk/state/a12_probe.py": "from desk.evaluation.outcome_store import X\n"}),
    ("(b)", {"desk/execution/a12_engine.py": "Y = 1\n",
             "desk/policy/a12_probe.py": "from desk.execution.a12_engine import Y\n"}),
    ("(b)", {"desk/execution/a12_engine.py": "Y = 1\n",
             "desk/forecast/a12_probe.py": "import desk.execution\n"}),
    ("(c)", {"desk/evaluation/a12_score.py": "Z = 1\n",
             "desk/models/a12_probe.py": "import desk.evaluation.a12_score\n"}),
    ("(c)", {"desk/evaluation/a12_score.py": "Z = 1\n",
             "desk/execution/a12_probe.py": "from desk.evaluation import a12_score\n"}),
    ("(d)", {"desk/research/a12_probe.py": "import cognee\n"}),           # Q43
    ("(d)", {"desk/cli/a12_probe.py": "from cognee import add\n"}),
    ("(e)", {"desk/models/a12_probe.py": "import pymongo\n"}),
    ("(e)", {"desk/execution/a12_probe.py": "import databento\n"}),
]


@pytest.mark.parametrize("contract,files", VIOLATIONS, ids=[f"{c}-{next(iter(reversed(f)))}" for c, f in VIOLATIONS])
def test_planted_violation_breaks_contract(contract, files):
    tree = _copy_tree()
    try:
        for rel, code in files.items():
            _plant(tree, rel, code)
        r = _lint(tree)
        assert r.returncode != 0, f"lint-imports passed with a planted {contract} violation:\n{r.stdout}"
        broken = [ln for ln in r.stdout.splitlines() if ln.strip().endswith("BROKEN")]
        assert any(ln.startswith(contract) for ln in broken), r.stdout
    finally:
        shutil.rmtree(tree, ignore_errors=True)


def test_cli_may_import_evaluation_modules_that_use_the_outcome_store():
    """desk.cli -> desk.evaluation.scorecard -> desk.evaluation.outcome_store is allowed (indirect)."""
    tree = _copy_tree()
    try:
        _plant(tree, "desk/evaluation/outcome_store.py", "X = 1\n")
        _plant(tree, "desk/evaluation/a12_scorecard.py", "from desk.evaluation.outcome_store import X\n")
        _plant(tree, "desk/cli/a12_probe.py", "from desk.evaluation import a12_scorecard\n")
        r = _lint(tree)
        assert r.returncode == 0, r.stdout + r.stderr
    finally:
        shutil.rmtree(tree, ignore_errors=True)
