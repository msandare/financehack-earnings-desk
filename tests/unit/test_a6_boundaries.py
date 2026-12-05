"""Import boundary (14.5): desk/forecast must not import desk/execution or any outcome-store adapter."""
import ast
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2] / "desk" / "forecast"


def _imports(path: Path) -> set[str]:
    mods = set()
    for node in ast.walk(ast.parse(path.read_text())):
        if isinstance(node, ast.Import):
            mods |= {a.name for a in node.names}
        elif isinstance(node, ast.ImportFrom) and node.module:
            mods.add(node.module)
    return mods


def test_forecast_does_not_import_execution_or_evaluation():
    for py in ROOT.rglob("*.py"):
        for m in _imports(py):
            assert not m.startswith(("desk.execution", "desk.evaluation", "desk.state")), (py, m)


def test_decision_modules_do_not_read_outcome_columns():
    # close_N / move of the target event only reach the scorer (evaluator-side) and the CLI 'score' command
    for name in ("baseline.py", "agent.py", "tools.py", "runner.py", "prospective.py", "implied.py", "manifest.py"):
        src = (ROOT / name).read_text()
        assert "close_N" not in src and "close_n" not in src, name
