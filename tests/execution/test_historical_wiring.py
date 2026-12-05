"""desk replay --mode historical wiring: Workstream A factories -> run_replay -> run dir (WF-0 stand-ins)."""
from __future__ import annotations

import argparse

from desk.contracts.config import load_config
from desk.contracts.fixture import load_fixture
from desk.execution import historical


def test_historical_wiring_with_fixture_factories(tmp_path, monkeypatch):
    fx = load_fixture("WF-0")

    class Cal:
        def events(self, partitions):
            return fx.events

    class Prov:
        def plans(self, events):
            return fx.plans

    fakes = {"calendar": lambda cfg: Cal(), "provider": lambda cfg, run_id, mode: Prov(),
             "quotes": lambda cfg: fx.quotes}
    monkeypatch.setattr(historical, "_factory", lambda name: fakes[name])
    args = argparse.Namespace(mode="historical", partition="test", runs_dir=str(tmp_path), events=None)
    assert historical.replay(args, load_config()) == 0
    run_dirs = [p for p in tmp_path.iterdir() if p.is_dir()]
    assert len(run_dirs) == 1
    for f in ("decisions.csv", "journal.csv", "fills.csv", "nav.csv", "event_rows.csv", "opportunities.jsonl"):
        assert (run_dirs[0] / f).exists(), f
    assert "LIMIT_EXPIRED" in (run_dirs[0] / "decisions.csv").read_text()


def test_missing_factory_returns_3(tmp_path):
    args = argparse.Namespace(mode="historical", partition="test", runs_dir=str(tmp_path), events=None)
    # Workstream A modules are not present in this checkout yet -> clear "not available" exit 3
    try:
        import desk.providers.events.calendar  # noqa: F401
        has_calendar = True
    except ModuleNotFoundError:
        has_calendar = False
    if not has_calendar:
        assert historical.replay(args, load_config()) == 3
