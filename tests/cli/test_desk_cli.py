"""A10 CLI tests: --help for every 16.2 command, doctor, lazy dispatch, replay/audit wrappers, config validation."""
from __future__ import annotations

import dataclasses
import json
import sys
import types
from pathlib import Path

import pytest
import yaml

from desk.cli import registry
from desk.cli.main import main
from desk.contracts.config import DEFAULT_CONFIG
from desk.contracts.env import DESK_OUTCOME_DB, SECRET_VARS

# The exact 16.2 command lines (argument values included) must parse.
SECTION_16_2 = [
    "doctor --mode fixture",
    "replay --fixtures all --mode fixture",
    "audit --run last --check balances,clock,dedup,invariants",
    "lake verify --manifest data/MANIFEST.sha256",
    "lake carryforward-check --case NXPI-2025Q3",
    "calendar build --config config/hack.yaml",
    "calendar check",
    "research run --partition train,validation --config config/hack.yaml",
    "labels build --partition train,validation",
    "train --partition train --config config/hack.yaml",
    "models freeze",
    "forecast run --cohort shared --config config/hack.yaml",
    "forecast seal-prospective --events AVGO-FY2026Q4,COST-FY2027Q1",
    "manifest seal --partition test",
    "replay --mode historical --partition test --config config/hack.yaml",
    "evaluate --run last --include passes,exclusions,open,shadow",
    "stress --run last --set default",
    "export --run last --public",
    "ui build --run last",
]


@pytest.fixture(autouse=True)
def _isolated_runs(tmp_path, monkeypatch):
    monkeypatch.setenv("DESK_RUNS_DIR", str(tmp_path / "runs"))
    monkeypatch.delenv(DESK_OUTCOME_DB, raising=False)
    return tmp_path / "runs"


@pytest.mark.parametrize("name", [c.name for c in registry.COMMANDS])
def test_help_for_every_command(name, capsys):
    assert main([*name.split(), "--help"]) == 0
    out = capsys.readouterr().out
    assert f"usage: desk {name}" in out and "--config" in out


def test_top_level_help(capsys):
    assert main(["--help"]) == 0
    out = capsys.readouterr().out
    for head in {c.name.split()[0] for c in registry.COMMANDS}:
        assert head in out


@pytest.mark.parametrize("line", SECTION_16_2)
def test_section_16_2_lines_parse(line):
    from desk.cli.main import build_parser
    args = build_parser().parse_args(line.split())
    assert args._cmd in registry.BY_NAME


def test_registry_covers_section_16_2():
    names = {c.name for c in registry.COMMANDS}
    for line in SECTION_16_2:
        words = line.split()
        assert words[0] in names or " ".join(words[:2]) in names, line


def test_no_command_prints_help_and_returns_2(capsys):
    assert main([]) == 2
    assert main(["lake"]) == 2
    assert "usage" in capsys.readouterr().out


def test_doctor_fixture_exits_0_and_prints_names_not_values(monkeypatch, capsys, _isolated_runs):
    secret = "sekrit-value-DO-NOT-PRINT-12345"
    monkeypatch.setenv("DATABENTO_API_KEY", secret)
    assert main(["doctor", "--mode", "fixture"]) == 0
    out = capsys.readouterr().out
    assert "env DATABENTO_API_KEY: SET" in out
    assert secret not in out
    for fid in ("WF-0", "GF-1", "GF-2", "GF-3"):
        assert f"fixture {fid}:" in out
    assert "fixture path healthy" in out and "command targets:" in out
    assert "desk.execution.cli:replay_fixtures" in out
    # doctor's own command card, outside LAST
    cards = list((_isolated_runs / "commands").glob("*-doctor/run.json"))
    assert len(cards) == 1 and secret not in cards[0].read_text()
    assert not (_isolated_runs / "LAST").exists()


def test_doctor_warns_when_outcome_db_set(monkeypatch, capsys):
    monkeypatch.setenv(DESK_OUTCOME_DB, "/tmp/outcome-store-should-not-be-here.db")
    assert main(["doctor", "--mode", "fixture"]) == 0
    out = capsys.readouterr().out
    assert "[WARN] DESK_OUTCOME_DB is SET" in out
    assert "/tmp/outcome-store-should-not-be-here.db" not in out


def test_doctor_fails_on_broken_config(tmp_path, capsys):
    bad = tmp_path / "bad.yaml"
    bad.write_text("version: '2.1'\n")
    assert main(["doctor", "--config", str(bad)]) == 1
    assert "cannot load config" in capsys.readouterr().out


def test_missing_target_module_returns_3_with_owner(monkeypatch, capsys):
    cmd = registry.BY_NAME["calendar build"]
    monkeypatch.setitem(registry.BY_NAME, "calendar build",
                        dataclasses.replace(cmd, target="desk.providers.events.no_such_module_xyz:calendar_build"))
    assert main(["calendar", "build"]) == 3
    assert "not implemented yet (owner A1)" in capsys.readouterr().err


def test_missing_target_function_returns_3(monkeypatch, capsys):
    cmd = registry.BY_NAME["stress"]
    monkeypatch.setitem(registry.BY_NAME, "stress",
                        dataclasses.replace(cmd, target="desk.cli.dispatch:no_such_function", needs_run=False))
    assert main(["stress"]) == 3
    assert "not implemented yet (owner A9)" in capsys.readouterr().err


def test_target_receives_args_and_cfg(monkeypatch, capsys, _isolated_runs):
    seen = {}

    def calendar_check(args, cfg):
        seen["cfg_hash"], seen["runs_dir"] = cfg.hash, args.runs_dir
        return 0

    mod = types.ModuleType("desk_test_fake_events_cli")
    mod.calendar_check = calendar_check
    monkeypatch.setitem(sys.modules, "desk_test_fake_events_cli", mod)
    cmd = registry.BY_NAME["calendar check"]
    monkeypatch.setitem(registry.BY_NAME, "calendar check",
                        dataclasses.replace(cmd, target="desk_test_fake_events_cli:calendar_check"))
    assert main(["calendar", "check"]) == 0
    assert len(seen["cfg_hash"]) == 64 and Path(seen["runs_dir"]) == _isolated_runs


def _fake_execution(monkeypatch, results=None, failures=None):
    mod = types.ModuleType("desk.execution.cli")
    calls = {}

    def replay_fixtures(fixture_ids, runs_root, cfg=None):
        calls["ids"] = list(fixture_ids)
        out = []
        for fid in fixture_ids:
            rd = Path(runs_root) / f"fixture-{fid.lower().replace('-', '')}"
            rd.mkdir(parents=True, exist_ok=True)
            out.append((fid, rd, (results or {}).get(fid, [])))
        return out

    def audit_run(run_dir, checks):
        calls["audit"] = (Path(run_dir), list(checks))
        return list(failures or [])

    mod.replay_fixtures, mod.audit_run = replay_fixtures, audit_run
    monkeypatch.setitem(sys.modules, "desk.execution.cli", mod)
    return calls


def test_replay_fixtures_all_pass(monkeypatch, capsys, _isolated_runs):
    calls = _fake_execution(monkeypatch)
    assert main(["replay", "--fixtures", "all", "--mode", "fixture"]) == 0
    out = capsys.readouterr().out
    assert calls["ids"] == ["WF-0", "GF-1", "GF-2", "GF-3"]
    for fid in calls["ids"]:
        assert f"PASS {fid}" in out
    assert "4/4 fixtures PASS" in out
    card = json.loads((_isolated_runs / "fixture-gf3" / "run.json").read_text())
    assert card["mode"] == "FIXTURE" and card["adapters"]["quotes"]["durable"] is False
    assert (_isolated_runs / "LAST").read_text().strip() == "fixture-gf3"


def test_replay_fixture_mismatch_fails(monkeypatch, capsys):
    _fake_execution(monkeypatch, results={"GF-2": ["THROUGH:CHALLENGER cash 4999998 != 5000000"]})
    assert main(["replay", "--fixtures", "GF-1,GF-2"]) == 1
    out = capsys.readouterr().out
    assert "PASS GF-1" in out and "FAIL GF-2" in out and "cash 4999998" in out


def test_replay_unknown_fixture_is_usage_error(monkeypatch, capsys):
    _fake_execution(monkeypatch)
    assert main(["replay", "--fixtures", "GF-9"]) == 2
    assert "unknown fixture" in capsys.readouterr().err


def test_replay_historical_dispatches_to_replay(monkeypatch):
    mod = types.ModuleType("desk.execution.cli")
    got = {}
    mod.replay = lambda args, cfg: got.update(mode=args.mode, partition=args.partition) or 0
    monkeypatch.setitem(sys.modules, "desk.execution.cli", mod)
    assert main(["replay", "--mode", "historical", "--partition", "test"]) == 0
    assert got == {"mode": "historical", "partition": "test"}


def test_audit_calls_audit_run(monkeypatch, capsys, _isolated_runs):
    calls = _fake_execution(monkeypatch, failures=["dedup: duplicate broker_event_id abc"])
    from desk.cli.runcard import new_run_dir
    rd = new_run_dir(_isolated_runs, "r1")
    assert main(["audit", "--run", "last", "--check", "balances,dedup"]) == 1
    assert calls["audit"] == (rd, ["balances", "dedup"])
    assert "FAIL dedup: duplicate" in capsys.readouterr().out
    _fake_execution(monkeypatch, failures=[])
    assert main(["audit", "--run", "r1"]) == 0


def test_run_resolution_failure_is_2(monkeypatch, capsys):
    _fake_execution(monkeypatch)
    assert main(["audit", "--run", "last"]) == 2
    assert "no runs under" in capsys.readouterr().err


def _write_cfg(tmp_path: Path, mutate) -> Path:
    raw = yaml.safe_load(DEFAULT_CONFIG.read_text())
    mutate(raw)
    p = tmp_path / "cfg.yaml"
    p.write_text(yaml.safe_dump(raw))
    return p


def test_invalid_config_blocks_commands(tmp_path, capsys):
    p = _write_cfg(tmp_path, lambda r: r["mandate"].update(position_cap_fraction=2))
    assert main(["calendar", "check", "--config", str(p)]) == 2
    assert "position_cap_fraction" in capsys.readouterr().err


def test_secret_in_config_is_an_error(tmp_path, capsys):
    p = _write_cfg(tmp_path, lambda r: r["providers"]["databento"].update(api_key="db-abc123"))
    assert main(["models", "freeze", "--config", str(p)]) == 2
    err = capsys.readouterr().err
    assert "secret-looking key" in err and "db-abc123" not in err


def test_enabled_sponsor_is_a_warning(tmp_path, capsys, monkeypatch):
    p = _write_cfg(tmp_path, lambda r: r["sponsors"]["mongodb"].update(enabled=True))
    from desk.cli.config_check import validate_config
    from desk.contracts.config import load_config
    errors, warnings = validate_config(load_config(p))
    assert not errors and any("mongodb" in w for w in warnings)


def test_shipped_config_is_valid():
    from desk.cli.config_check import validate_config
    from desk.contracts.config import load_config
    assert validate_config(load_config()) == ([], [])


def test_secret_vars_never_in_any_card(monkeypatch, _isolated_runs):
    for i, n in enumerate(SECRET_VARS):
        monkeypatch.setenv(n, f"unique-secret-value-{i:02d}-zzz")
    assert main(["doctor"]) == 0
    for card in _isolated_runs.rglob("run.json"):
        text = card.read_text()
        assert "unique-secret-value" not in text
