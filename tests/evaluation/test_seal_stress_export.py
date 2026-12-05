"""Seal (18.2), stress set (18.9), public export (6.6), CLI handlers, and an A8 end-to-end check."""
from __future__ import annotations

import argparse
import json
import sys
import types
from decimal import Decimal as D

import pytest

from desk.contracts.canonical import parse_dt
from desk.contracts.fixture import load_fixture
from desk.evaluation import cli
from desk.evaluation.export import export_public
from desk.evaluation.scorecard import evaluate_run
from desk.evaluation.seal import seal_manifest, verify_seal
from desk.evaluation.stress import REQUIRES_RERUN, default_variants, run_stress, unrunnable_variants

from .conftest import build_wf0_run


def test_seal_roundtrip_and_refusal(tmp_path, wf0, wf0_run):
    hashes = {"code": "abc", "config": wf0.config.hash, "prompt": "p1", "model": "m1", "data": "d1"}
    doc = seal_manifest(wf0.events, "test", wf0_run, hashes=hashes)
    again = seal_manifest(wf0.events, "test", tmp_path / "s2", hashes=hashes)
    assert doc["events_sha256"] == again["events_sha256"] and doc["seal_sha256"] == again["seal_sha256"]
    assert doc["event_ids"] == ["WFZ-2025Q3"]
    assert verify_seal(wf0_run, hashes) == []
    assert verify_seal(wf0_run, {**hashes, "events_sha256": doc["events_sha256"]}) == []
    probs = verify_seal(wf0_run, {**hashes, "config": "changed"})
    assert probs and probs[0].startswith("MISMATCH config")
    with pytest.raises(RuntimeError, match="refusing to score"):
        evaluate_run(wf0_run, wf0.config, current_hashes={**hashes, "prompt": "p2"})
    card = evaluate_run(wf0_run, wf0.config, current_hashes=hashes)
    assert card["seal"]["status"] == "SEALED_OK"
    assert verify_seal(tmp_path / "nowhere", hashes)[0].startswith("NO_SEAL")


def test_default_variants_cover_18_9(wf0):
    vs = default_variants(wf0.plans, largest_winners={"THROUGH:CHALLENGER": "WFZ-2025Q3",
                                                      "THROUGH:ALWAYS_BUY": "WFZ-2025Q3"})
    names = [v.name for v in vs]
    assert names == ["fill_delay_1", "fill_delay_2", "spread_widen_25", "spread_widen_50", "fees_x2",
                     "largest_winner_removed:WFZ-2025Q3", "leave_out_issuer:WFZ", "research_cost_x2"]
    by = {v.name: v for v in vs}
    assert by["fill_delay_2"].fill_delay_frames == 2 and by["spread_widen_50"].half_spread_widen == D("0.50")
    assert by["fees_x2"].fee_multiplier == 2 and by["research_cost_x2"].research_cost_multiplier == 2
    assert by["leave_out_issuer:WFZ"].exclude_issuers == ("WFZ",)
    un = unrunnable_variants(wf0.plans, wf0.config)
    assert [u["name"] for u in un] == ["timing_add_inferred", "spread_filter_0.25"]
    assert all(u["status"] == REQUIRES_RERUN for u in un)


def _fake_engine(monkeypatch, base_dir, shift_cents):
    """Fake A8: each variant's outputs are the base run with CHALLENGER P&L shifted (variant-specific)."""
    import shutil

    eng = types.ModuleType("desk.execution.engine")
    outs = types.ModuleType("desk.execution.outputs")

    def run_replay(plans, quotes, cfg, *, run_id, mode, journal=None, stress=None):
        return types.SimpleNamespace(name=stress.name, journal_hash="h-" + stress.name)

    def write_replay_outputs(result, run_dir):
        run_dir.mkdir(parents=True, exist_ok=True)
        for f in base_dir.iterdir():   # run files only (stress/ lives inside base_dir)
            if f.is_file() and f.suffix in (".csv", ".jsonl"):
                shutil.copy(f, run_dir / f.name)
        p = run_dir / "event_rows.csv"
        lines = p.read_text().splitlines()
        out = [lines[0]]
        for ln in lines[1:]:
            cells = ln.split(",")
            if cells[0] == "THROUGH:CHALLENGER":
                cells[9] = str(int(cells[9]) + shift_cents(result.name))
            out.append(",".join(cells))
        p.write_text("\n".join(out) + "\n")
    eng.run_replay, outs.write_replay_outputs = run_replay, write_replay_outputs
    monkeypatch.setitem(sys.modules, "desk.execution.engine", eng)
    monkeypatch.setitem(sys.modules, "desk.execution.outputs", outs)


def test_run_stress_writes_every_variant_and_feeds_sign_stability(tmp_path, monkeypatch, wf0, wf0_labels):
    base = build_wf0_run(tmp_path / "base", wf0)
    _fake_engine(monkeypatch, base, lambda name: 0)
    doc = run_stress(wf0.plans, wf0.quotes, wf0.config, base, labels=wf0_labels)
    names = [v["name"] for v in doc["variants"]]
    assert "fill_delay_1" in names and "largest_winner_removed:WFZ-2025Q3" in names
    assert "timing_add_inferred" in names and "spread_filter_0.25" in names
    ran = [v for v in doc["variants"] if v["status"] == "RUN"]
    assert len(ran) == 8 and all("verdict_inputs" in v for v in ran)
    assert (base / "stress.json").exists()
    log = (base / "stress" / "stress_log.jsonl").read_text().splitlines()
    assert len(log) == len(doc["variants"])
    assert doc["base"]["verdict_inputs"]["comparisons"]["THROUGH:CHALLENGER-PRICE_ONLY"]["point_pp"] == "0.5976"
    card = evaluate_run(base, wf0.config, labels=wf0_labels)
    c = card["comparisons"]["THROUGH:CHALLENGER-PRICE_ONLY"]
    assert c["stress"]["variants_run"] == 8 and c["stress"]["sign_stable"] is True


def test_export_public_has_no_raw_quotes_and_rights_class(tmp_path, monkeypatch, wf0, wf0_run, wf0_labels):
    evaluate_run(wf0_run, wf0.config, labels=wf0_labels, forecasts=wf0.move_forecasts)
    out = export_public(wf0_run, tmp_path / "public")
    files = sorted(p.name for p in out.iterdir())
    assert files == ["public_decisions.csv", "public_missingness.csv", "public_summary.json"]
    header = (out / "public_decisions.csv").read_text().splitlines()[0].split(",")
    assert "rights_class" in header and "entry_price" not in header and "entry_frame" not in header
    assert "SYNTHETIC_FIXTURE" in (out / "public_decisions.csv").read_text()
    summary = json.loads((out / "public_summary.json").read_text())
    assert summary["rights_class"] == "SYNTHETIC_FIXTURE" and "coverage_table" not in summary["forecast"]
    monkeypatch.setenv("LLM_API_KEY", "THROUGH:CHALLENGER")   # a "secret" that appears in the rows
    with pytest.raises(RuntimeError, match="secret"):
        export_public(wf0_run, tmp_path / "public2")
    assert not (tmp_path / "public2" / "public_decisions.csv").exists()


def test_cli_evaluate_export_seal(tmp_path, wf0, wf0_run, capsys):
    args = argparse.Namespace(run=str(wf0_run), partition="test", include=None, set="default", public=True,
                              runs_root=str(tmp_path))
    assert cli.evaluate(args, wf0.config) == 0
    assert (wf0_run / "scorecard.json").exists()
    assert cli.export(args, wf0.config) == 0 and (wf0_run / "public" / "public_summary.json").exists()
    seal_args = argparse.Namespace(run="last", partition="test", include=None, set=None, public=None,
                                   runs_root=str(tmp_path), fixture="WF-0")
    assert cli.manifest_seal(seal_args, wf0.config) == 0
    assert (tmp_path / "seals" / "test" / "manifest_seal.json").exists()
    last = argparse.Namespace(run="last", runs_root=str(tmp_path))
    assert cli.resolve_run(last) == wf0_run


def test_cli_labels_build_needs_outcome_store(monkeypatch, tmp_path, wf0):
    monkeypatch.delenv("DESK_OUTCOME_DB", raising=False)
    args = argparse.Namespace(run=None, partition="fixture", include=None, set=None, public=None,
                              runs_root=str(tmp_path))
    assert cli.labels_build(args, wf0.config) == 2
    monkeypatch.setenv("DESK_OUTCOME_DB", str(tmp_path / "outcome.sqlite"))
    args.released_path = str(tmp_path / "released.jsonl")
    assert cli.labels_build(args, wf0.config) == 0
    from desk.evaluation.labels import load_labels
    from desk.evaluation.outcome_store import open_outcome_store
    labs = load_labels(open_outcome_store())
    assert len(labs) == 1 and labs[0].y == D("1.1131498471")
    assert labs[0].m_available_at == parse_dt(wf0.raw["expected"]["labels"][0]["m_available_at"])


@pytest.mark.parametrize("fid", ["WF-0", "GF-1", "GF-2", "GF-3"])
def test_end_to_end_with_replay_engine(tmp_path, fid):
    eng = pytest.importorskip("desk.execution.engine")
    outs = pytest.importorskip("desk.execution.outputs")
    if not hasattr(eng, "run_replay"):
        pytest.skip("A8 engine not integrated")
    fx = load_fixture(fid)
    res = eng.run_replay(fx.plans, fx.quotes, fx.config, run_id=fx.run_id, mode="FIXTURE")
    outs.write_replay_outputs(res, tmp_path / fid)
    card = evaluate_run(tmp_path / fid, fx.config)
    for acct, e in fx.raw["expected"]["accounts"].items():
        a = card["accounts"][acct]
        if "trading_roi_pct" in e:
            assert D(a["trading_roi_pct"]) == D(e["trading_roi_pct"]), acct
        if "economic_roi_pct" in e:
            assert D(a["economic_roi_pct"]) == D(e["economic_roi_pct"]), acct
        if "trading_pnl_cents" in e:
            assert a["trading_pnl_cents"] == e["trading_pnl_cents"], acct
    assert card["reliability"]["p0_acceptance"] is True
