"""A10 run-card and run-directory tests (16.2, 16.3, 22.1 rule 7): no env-var values ever reach run.json."""
from __future__ import annotations

import json
import os
import re
from datetime import UTC
from pathlib import Path

import pytest

from desk.cli import runcard
from desk.cli.registry import targets_markdown
from desk.contracts.codec import from_dict
from desk.contracts.config import REPO_ROOT, load_config
from desk.contracts.env import DESK_OUTCOME_DB, SECRET_VARS
from desk.contracts.types import RunCard


def _write(rd: Path, **kw) -> Path:
    args = {"run_id": rd.name, "mode": "FIXTURE", "cfg": load_config(),
            "adapters": {"quotes": {"impl": "fixture", "durable": False}, "decision_store": "sqlite"},
            "provider_costs": {"llm": "0.45", "databento": 0}, "model_artifact_ids": {"CHALLENGER": "m-1"},
            "sponsors": None}
    args.update(kw)
    return runcard.write_run_card(rd, **args)


def test_run_card_has_no_env_var_values(tmp_path, monkeypatch):
    values = {}
    for i, n in enumerate((*SECRET_VARS, DESK_OUTCOME_DB)):
        values[n] = f"secret-{i:02d}-{n.lower()}-qqq"
        monkeypatch.setenv(n, values[n])
    path = _write(tmp_path / "run-a")
    text = path.read_text()
    for n, v in values.items():
        assert v not in text, n
    card = json.loads(text)
    rc = from_dict(RunCard, card)
    assert rc.mode.value == "FIXTURE"
    assert card["config_hash"] == load_config().hash
    assert card["git_sha"] == "unknown" or re.fullmatch(r"[0-9a-f]{40}", card["git_sha"])
    assert card["adapters"]["decision_store"] == {"impl": "sqlite", "durable": False}
    assert card["provider_costs_usd"] == {"databento": "0", "llm": "0.45"}
    # sponsor block: every configured service listed, all disabled by default
    assert set(card["sponsors"]) == {"mongodb", "youcom", "archil", "monk", "cognee", "coder"}
    assert not any(s["enabled"] or s["active"] for s in card["sponsors"].values())


def test_run_card_refuses_secret_values_and_names_the_variable(tmp_path, monkeypatch):
    secret = "mongodb+srv://desk_rw:hunter2-long@cluster0.example.net"
    monkeypatch.setenv("MONGODB_URI_DECISION", secret)
    with pytest.raises(ValueError) as ex:
        _write(tmp_path / "run-b", adapters={"store": {"impl": "mongodb", "durable": True, "uri": secret}})
    assert "MONGODB_URI_DECISION" in str(ex.value) and secret not in str(ex.value)
    assert not (tmp_path / "run-b" / "run.json").exists()


def test_sponsor_usage_marks_active_only_when_enabled():
    cfg = load_config()
    usage = {"mongodb": {"version": "8.0", "usage": {"inserts": 12}}, "youcom": {"usage": {"calls": 2}}}
    off = runcard.sponsor_block(cfg, usage)
    assert off["mongodb"]["usage"] == {"inserts": 12} and off["mongodb"]["active"] is False
    on = runcard.sponsor_block(cfg.with_overrides({"sponsors": {"mongodb": {"enabled": True},
                                                                "youcom": {"enabled_prospective": True}}}), usage)
    assert on["mongodb"]["active"] is True and on["mongodb"]["plan"] == "M10" and on["mongodb"]["version"] == "8.0"
    assert on["youcom"]["active"] is True and on["cognee"]["enabled"] is False


def test_new_run_dir_and_resolve_last(tmp_path):
    root = tmp_path / "runs"
    a = runcard.new_run_dir(root, "run-a")
    b = runcard.new_run_dir(root, "run-b")
    assert runcard.resolve_run(root, "last") == b
    assert runcard.resolve_run(root, "run-a") == a
    assert runcard.resolve_run(root, str(a)) == a
    with pytest.raises(FileNotFoundError):
        runcard.resolve_run(root, "nope")


def test_resolve_last_without_last_file_uses_latest_card(tmp_path):
    from datetime import datetime
    root = tmp_path / "runs"
    for name, hour in (("old", 1), ("new", 2)):
        _write(root / name, created_at=datetime(2026, 12, 5, hour, tzinfo=UTC))
    assert runcard.resolve_run(root, "last").name == "new"
    with pytest.raises(FileNotFoundError):
        runcard.resolve_run(tmp_path / "empty", "last")


@pytest.mark.parametrize("bad", ["../escape", "a/b", "", ".hidden", "x" * 200])
def test_run_id_validation(tmp_path, bad):
    with pytest.raises(ValueError):
        runcard.new_run_dir(tmp_path, bad)


def test_data_manifest_hash(tmp_path):
    p = tmp_path / "MANIFEST.sha256"
    assert runcard.data_manifest_hash(p) is None
    p.write_text("abc  data/x.dbn.zst\n")
    assert len(runcard.data_manifest_hash(p)) == 64


def test_default_runs_root(monkeypatch, tmp_path):
    monkeypatch.delenv("DESK_RUNS_DIR", raising=False)
    assert runcard.default_runs_root() == Path("runs")
    monkeypatch.setenv("DESK_RUNS_DIR", str(tmp_path))
    assert runcard.default_runs_root() == tmp_path
    assert runcard.default_runs_root("x") == Path("x")


def test_cli_targets_doc_matches_registry():
    doc = (REPO_ROOT / "docs" / "CLI_TARGETS.md").read_text(encoding="utf-8")
    assert doc == targets_markdown(), "regenerate docs/CLI_TARGETS.md from desk.cli.registry.targets_markdown()"


def test_no_secret_names_resolve_to_values_in_doctor_output(capsys, monkeypatch, tmp_path):
    from desk.cli.main import main
    monkeypatch.setenv("DESK_RUNS_DIR", str(tmp_path))
    monkeypatch.setenv("LLM_API_KEY", "llm-key-value-not-for-output")
    assert main(["doctor"]) == 0
    assert "llm-key-value-not-for-output" not in capsys.readouterr().out
    assert os.environ["LLM_API_KEY"]  # untouched
