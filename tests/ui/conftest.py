"""Fixtures for the A11 inspector tests; the WF-0 run-directory builder lives in ui_wf0_rundir.py."""
from __future__ import annotations

from pathlib import Path

import pytest
from ui_wf0_rundir import make_wf0_run


@pytest.fixture
def wf0_run(tmp_path: Path) -> Path:
    return make_wf0_run(tmp_path / "runs")
