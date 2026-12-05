"""A11 inspector smoke tests on a hand-made WF-0 run directory (see conftest.make_wf0_run)."""
from __future__ import annotations

import re
import shutil
from pathlib import Path

from ui_wf0_rundir import make_wf0_run

from desk.cli.main import main
from ui.inspector import build_inspector

ACCOUNTS = ("THROUGH:CASH", "THROUGH:ALWAYS_BUY", "THROUGH:PRICE_ONLY", "THROUGH:CHALLENGER", "THROUGH:RESEARCH")
PAYLOAD = '<script>alert("x")</script><img src=x onerror=alert(1)>'


def _pages(out: Path) -> dict[str, str]:
    return {p.name: p.read_text(encoding="utf-8") for p in out.glob("*.html")}


def _row(html_text: str, *needles: str) -> str | None:
    for tr in re.findall(r"<tr>.*?</tr>", html_text, flags=re.DOTALL):
        if all(n in tr for n in needles):
            return tr
    return None


def test_wf0_inspector_renders(wf0_run: Path):
    index = build_inspector(wf0_run)
    out = wf0_run / "inspector"
    assert index == out / "index.html" and index.is_file()
    pages = _pages(out)
    opp = [n for n in pages if n.startswith("opp-")]
    assert len(opp) == 1 and "portfolio.html" in pages
    opp_html = pages[opp[0]]
    for a in ACCOUNTS:
        assert a in opp_html and a in pages["portfolio.html"] and a in pages["index.html"]
    # CHALLENGER/RESEARCH fill at the deadline-inclusive 15:47 frame; ALWAYS_BUY at 15:46
    assert _row(opp_html, "THROUGH:CHALLENGER", "8.30", "15:47:00 ET")
    assert _row(opp_html, "THROUGH:ALWAYS_BUY", "8.40", "15:46:00 ET")
    # PRICE_ONLY: ask above L in every frame of the window -> LIMIT_EXPIRED
    assert _row(opp_html, "THROUGH:PRICE_ONLY", "LIMIT_EXPIRED")
    assert _row(opp_html, "THROUGH:CASH", "CASH_ACCOUNT")
    # exits: 3 @ 9.10 at 10:01 ET, 1 @ 9.00 at 10:02 ET; journal cash after the last exit
    assert "9.10" in opp_html and "9.00" in opp_html and "10:01:00 ET" in opp_html
    assert "$50,298.80" in opp_html            # CHALLENGER final cash 5,029,880 cents
    assert "LIMIT_EXPIRED" in pages["index.html"]
    # badges: fixture mode and synthetic rows
    for name in ("index.html", opp[0]):
        assert 'b-fixture">FIXTURE' in pages[name]
    assert 'b-synthetic">SYNTHETIC' in opp_html
    # clock in ET and UTC
    assert "15:45:00 ET" in opp_html and "19:45:00Z" in opp_html
    # exhibits from scorecard.json: funnel, NAV paths, forecast intervals with IM_f
    assert "Population funnel: THROUGH (primary, CONFIRMED timing)" in pages["index.html"]
    assert "THROUGH: terminal stages per account" in pages["index.html"]
    assert "schedule_recovered" in pages["index.html"]
    assert "NAV path: THROUGH accounts" in pages["index.html"]
    assert "IM_f" in opp_html and "HIST_BASELINE" in opp_html
    # portfolio ROI recomputed from nav.csv: CHALLENGER trading ROI 0.5976 %
    assert _row(pages["portfolio.html"], "THROUGH:CHALLENGER", "0.5976%")
    assert _row(pages["portfolio.html"], "THROUGH:RESEARCH", "0.5968%")   # economic ROI after USD 0.40 research


def test_malicious_field_values_are_escaped(tmp_path: Path):
    rd = make_wf0_run(tmp_path / "runs", payload=PAYLOAD)
    build_inspector(rd)
    pages = _pages(rd / "inspector")
    joined = "\n".join(pages.values())
    assert "<script" not in joined.lower()
    assert "<img" not in joined.lower()
    assert "&lt;script&gt;" in joined


def test_self_contained_no_scripts_or_external_assets(wf0_run: Path):
    build_inspector(wf0_run)
    for name, text in _pages(wf0_run / "inspector").items():
        assert "<script" not in text.lower(), name
        assert not re.search(r'(src|href)\s*=\s*"(https?:)?//', text), name
        assert "Content-Security-Policy" in text and "default-src 'none'" in text, name
        assert "<link" not in text.lower(), name


def test_missing_files_render_not_available(tmp_path: Path):
    rd = tmp_path / "empty-run"
    rd.mkdir()
    index = build_inspector(rd)
    text = index.read_text(encoding="utf-8")
    assert "not available" in text
    assert (rd / "inspector" / "portfolio.html").is_file()


def test_partial_run_without_scorecard(tmp_path: Path):
    rd = make_wf0_run(tmp_path / "runs", scorecard=False)
    (rd / "fills.csv").unlink()
    (rd / "nav.csv").unlink()
    build_inspector(rd)
    pages = _pages(rd / "inspector")
    assert "Population funnel: not available" in pages["index.html"]
    assert "NAV paths not available" in pages["portfolio.html"]
    opp = next(v for k, v in pages.items() if k.startswith("opp-"))
    assert _row(opp, "THROUGH:PRICE_ONLY", "LIMIT_EXPIRED")
    assert "Move forecast vs baseline vs IM_f" in opp and "not available" in opp


def test_move_forecasts_parquet_is_read(tmp_path: Path):
    rd = make_wf0_run(tmp_path / "runs", scorecard=False, move_forecasts_parquet=True)
    build_inspector(rd)
    opp = next(v for k, v in _pages(rd / "inspector").items() if k.startswith("opp-"))
    assert _row(opp, "AGENT", "4.50%")         # agent median 0.045
    assert _row(opp, "HIST_BASELINE", "4.00%")


def test_ui_build_command_resolves_last(tmp_path: Path, monkeypatch):
    runs = tmp_path / "runs"
    make_wf0_run(runs)
    monkeypatch.setenv("DESK_RUNS_DIR", str(runs))
    assert main(["ui", "build", "--run", "last"]) == 0
    assert (runs / "fixture-wf0" / "inspector" / "index.html").is_file()
    out = tmp_path / "site"
    assert main(["ui", "build", "--run", "fixture-wf0", "--out", str(out)]) == 0
    assert (out / "index.html").is_file()
    shutil.rmtree(out)


def test_inspector_on_real_a8_wf0_replay(tmp_path: Path):
    """Integration: A8's replay_fixtures output renders with the same WF-0 facts (skips until A8 lands)."""
    import pytest

    from desk.cli.dispatch import resolve_target
    replay_fixtures = resolve_target("desk.execution.cli:replay_fixtures")
    if replay_fixtures is None:
        pytest.skip("desk.execution.cli:replay_fixtures not implemented yet (A8)")
    [(fid, run_dir, mismatches)] = replay_fixtures(["WF-0"], tmp_path / "runs")
    assert fid == "WF-0" and not mismatches
    build_inspector(Path(run_dir))
    pages = _pages(Path(run_dir) / "inspector")
    opp = next(v for k, v in pages.items() if k.startswith("opp-"))
    assert _row(opp, "THROUGH:CHALLENGER", "8.30", "15:47:00 ET")
    assert _row(opp, "THROUGH:PRICE_ONLY", "LIMIT_EXPIRED")
    assert "$50,298.80" in opp
    assert _row(pages["portfolio.html"], "THROUGH:RESEARCH", "0.5968%")
