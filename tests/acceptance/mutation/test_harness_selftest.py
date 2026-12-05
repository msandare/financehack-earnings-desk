"""Self-test of the A12 mutation harness: a mutant on desk/contracts/money.py is KILLED by tests/contracts, and a
mutant whose find text is absent is NOT_APPLICABLE (never a silent survivor)."""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
HARNESS = HERE / "run_mutants.py"

pytestmark = pytest.mark.skipif("A12_MUTANT_ROOT" in os.environ, reason="never run the harness inside a mutant copy")


def _run(spec: str, *ids: str) -> tuple[int, dict]:
    with tempfile.TemporaryDirectory() as d:
        spec_path = Path(d, "spec.yaml")
        spec_path.write_text(spec)
        report = Path(d, "report.json")
        p = subprocess.run([sys.executable, str(HARNESS), "--spec", str(spec_path), "--json", str(report),
                            *(["--ids", *ids] if ids else [])], capture_output=True, text=True, timeout=900)
        assert report.exists(), p.stdout + p.stderr
        return p.returncode, {r["id"]: r for r in json.loads(report.read_text())["results"]}


def test_money_mutant_is_killed_by_contract_tests():
    rc, res = _run("""
mutants:
  - id: self-money-ceiling
    description: size_quantity target cap rounded up
    file: desk/contracts/money.py
    find: "by_target = max(1, int((target_premium / unit).to_integral_value(rounding=ROUND_FLOOR)))"
    replace: "by_target = max(1, int((target_premium / unit).to_integral_value(rounding='ROUND_CEILING')))"
    tests: [tests/contracts]
""")
    assert res["self-money-ceiling"]["status"] == "KILLED", res
    assert rc == 0


def test_absent_find_text_and_todo_are_not_applicable_and_fail_the_gate():
    rc, res = _run("""
mutants:
  - id: self-absent
    description: find text that does not exist
    file: desk/contracts/money.py
    find: "this text is not in money.py"
    replace: "x"
    tests: [tests/contracts]
  - id: self-todo
    description: placeholder
    file: desk/execution/broker.py
    find: "TODO: fill me"
    replace: "TODO"
    tests: [tests/contracts]
""")
    assert res["self-absent"]["status"] == "NOT_APPLICABLE"
    assert res["self-todo"]["status"] == "NOT_APPLICABLE"
    assert rc != 0


def test_equivalent_mutant_survives_and_fails_the_gate():
    # Replacing a docstring word changes no behavior: the harness must report SURVIVED, and exit non-zero.
    rc, res = _run("""
mutants:
  - id: self-equivalent
    description: docstring-only change
    file: desk/contracts/money.py
    find: "Floats are rejected to avoid binary rounding."
    replace: "Floats are rejected (equivalent mutant)."
    tests: [tests/contracts]
""")
    assert res["self-equivalent"]["status"] == "SURVIVED", res
    assert rc != 0
