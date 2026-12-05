"""Claim schema + validators: span offsets/hash, deterministic number parsing, units, periods."""
from decimal import Decimal

import pytest

from conftest import ADI_Q4, NXPI_Q3, TGT_Q1, TXN_Q3, WMT_Q2, build_store
from desk.research.claims import (Claim, parse_pct_range, parse_quarter, parse_usd_range, periods_match,
                                  validate_claim)
from desk.research.extract import extract_g1
from desk.research.normalize import normalize_html, sha256_text
from desk.research.tools import ResearchTools

SPAN = "revenue in the range of $4.22 billion to $4.58 billion"


def _claim(text, **kw):
    start = text.index(SPAN)
    base = dict(source_version_id="src", content_hash=sha256_text(text), span_start=start, span_end=start + len(SPAN),
                verbatim_span=SPAN, issuer="TXN", metric="REVENUE_GUIDANCE", fiscal_quarter=4, fiscal_year=2025,
                period_label="Q4 2025", low=Decimal("4.22e9"), high=Decimal("4.58e9"), unit="USD",
                available_at="2025-10-21T20:05:00+00:00")
    base.update(kw)
    return Claim(**base)


@pytest.fixture
def text():
    pytest.importorskip("bs4")  # offline index-building dependency, absent in CI
    pytest.importorskip("lxml")
    return normalize_html(f"<html><body><p>{TXN_Q3}</p></body></html>")


def test_valid_claim_passes(text):
    v = validate_claim(_claim(text), text, sha256_text(text), 4, 2025)
    assert v.ok, v.errors


def test_span_offset_mismatch(text):
    c = _claim(text)
    c = c.model_copy(update={"span_start": c.span_start + 1, "span_end": c.span_end + 1})
    assert "SPAN_MISMATCH" in validate_claim(c, text, sha256_text(text)).errors


def test_span_out_of_range(text):
    c = _claim(text).model_copy(update={"span_end": len(text) + 5})
    assert "SPAN_OUT_OF_RANGE" in validate_claim(c, text, sha256_text(text)).errors


def test_content_hash_mismatch(text):
    c = _claim(text, content_hash="sha256:" + "0" * 64)
    assert "CONTENT_HASH_MISMATCH" in validate_claim(c, text, sha256_text(text)).errors


def test_text_changed_under_same_hash_detected(text):
    assert "DOC_HASH_INTEGRITY" in validate_claim(_claim(text), text + " x", sha256_text(text)).errors


def test_number_mismatch_rejected(text):
    c = _claim(text, high=Decimal("4.68e9"))
    assert "NUMBER_MISMATCH" in validate_claim(c, text, sha256_text(text)).errors


def test_unit_mismatch_rejected(text):
    c = _claim(text, unit="PCT")
    assert "UNIT_MISMATCH" in validate_claim(c, text, sha256_text(text)).errors


def test_period_mismatch_rejected(text):
    assert "PERIOD_MISMATCH" in validate_claim(_claim(text), text, sha256_text(text), 1, 2026).errors
    assert "PERIOD_MISMATCH" in validate_claim(_claim(text), text, sha256_text(text), 4, 2024).errors


def test_same_quarter_word_different_years_not_merged(text):
    a = _claim(text)
    b = a.model_copy(update={"fiscal_year": 2024, "period_label": "Q4 2024"})
    assert not periods_match(a, b)
    assert periods_match(a, a.model_copy(update={"source_version_id": "other"}))
    # fiscal vs calendar: both "Q3" but no year -> not mergeable
    assert not periods_match(a.model_copy(update={"fiscal_year": None}), a.model_copy(update={"fiscal_year": None}))


@pytest.mark.parametrize("span,lo,hi,form", [
    ("revenue in the range of $4.22 billion to $4.58 billion", "4.22e9", "4.58e9", "RANGE"),
    ("revenue of $3.1 billion, +/- $100 million", "3.0e9", "3.2e9", "PLUS_MINUS"),
    ("revenue between $910 million and $990 million", "9.10e8", "9.90e8", "RANGE"),
    ("($ millions, except Per Share data) Low Mid High Total Revenue $3,200 $3,300 $3,400", "3.2e9", "3.4e9",
     "TABLE_LOW_MID_HIGH"),
])
def test_usd_forms(span, lo, hi, form):
    r = parse_usd_range(span)
    assert (r.low, r.high, r.form) == (Decimal(lo), Decimal(hi), form)


def test_pct_forms_and_sign():
    r = parse_pct_range("net sales expected to increase 3.75% to 4.75%")
    assert (r.low, r.high) == (Decimal("0.0375"), Decimal("0.0475"))
    r = parse_pct_range("expects a 0 to 2 percent increase in its comparable sales")
    assert (r.low, r.high) == (Decimal("0"), Decimal("0.02"))
    r = parse_pct_range("comparable sales decline of 1 to 3 percent")
    assert (r.low, r.high) == (Decimal("-0.03"), Decimal("-0.01"))


def test_parse_quarter():
    assert parse_quarter("For the first quarter of fiscal 2026") == (1, 2026)
    assert parse_quarter("Guidance for the Fourth Quarter 2025") == (4, 2025)
    assert parse_quarter("Q3 FY26 Net sales") == (3, 2026)


@pytest.mark.parametrize("issuer,text,expected,metric,period", [
    ("TXN", TXN_Q3, 0.36 / 4.40, "REVENUE_GUIDANCE", "Q4 2025"),
    ("ADI", ADI_Q4, 0.2 / 3.1, "REVENUE_GUIDANCE", "Q1 FY2026"),
    ("NXPI", NXPI_Q3, 0.2 / 3.3, "REVENUE_GUIDANCE", "Q4 2025"),
    ("WMT", WMT_Q2, 0.01 / 1.0425, "REVENUE_GROWTH_GUIDANCE", "Q3 FY2026"),
    ("TGT", TGT_Q1, 0.02 / 1.01, "COMP_SALES_GUIDANCE", "Q2 2024"),
    ("TGT", "SYNTHETIC FIXTURE. Target Corporation Reports Fourth Quarter and Full-Year 2023 Earnings. March 5, 2024 "
            "Guidance For first quarter 2024, the Company expects a comparable sales decline of 3 to 5 percent.",
     0.02 / 0.96, "COMP_SALES_GUIDANCE", "Q1 2024"),
])
def test_g1_extraction_cited_and_validated(issuer, text, expected, metric, period):
    s = build_store([(f"src-{issuer}", issuer, "earnings_release", "2025-01-01T12:00:00Z", text)])
    t = ResearchTools(s, "2025-01-02T14:30:00Z")
    f, claims = extract_g1(t, issuer)
    assert f.status == "OBSERVED", (f.reason, [c.status for c in claims])
    assert f.value == pytest.approx(expected, abs=1e-6)
    assert f.detail["metric"] == metric and f.detail["period_label"] == period
    best = [c for c in claims if c.claim_id in f.evidence_ids][0]
    doc = t.get_document(f"src-{issuer}")
    assert doc.text[best.span_start:best.span_end] == best.verbatim_span
    assert validate_claim(best, doc.text, doc.content_hash).ok


# ---------------------------------------------------------------- dataclass validators (no pydantic)
def test_claim_validators_reject_bad_input(text):
    with pytest.raises(ValueError):
        _claim(text, span_start=-1)
    with pytest.raises(ValueError):
        _claim(text, metric="NOT_A_METRIC")
    with pytest.raises(ValueError):
        _claim(text, unit="EUR")
    with pytest.raises(ValueError):
        _claim(text, status="MAYBE")
    with pytest.raises(ValueError):
        _claim(text, low="abc")
    with pytest.raises(ValueError):
        _claim(text, fiscal_quarter=4.5)
    with pytest.raises(TypeError):
        Claim(source_version_id="src")  # required fields missing
    with pytest.raises(ValueError):
        _claim(text).model_copy(update={"span_end": -3})  # copies are re-validated


def test_claim_coercion_and_frozen(text):
    c = _claim(text, low="4.22e9", high=4580000000, fiscal_quarter=4.0)
    assert c.low == Decimal("4.22e9") and c.high == Decimal("4580000000") and c.fiscal_quarter == 4
    assert validate_claim(c, text, sha256_text(text), 4, 2025).ok
    with pytest.raises(AttributeError):
        c.status = "REJECTED"  # type: ignore[misc]
    d = c.model_dump()
    assert d["low"] == Decimal("4.22e9") and set(d) == set(Claim.model_fields)
    assert c.with_id().claim_id.startswith("clm-") and c.with_id() == c.with_id()


def test_no_pydantic_or_scipy_imports():
    import pathlib
    root = pathlib.Path(__file__).resolve().parents[2] / "desk" / "research"
    for p in root.glob("*.py"):
        src = p.read_text()
        for line in src.splitlines():
            st = line.strip()
            assert not st.startswith(("import pydantic", "from pydantic", "import scipy", "from scipy")), p.name
            # anthropic only lazily (indented, inside functions)
            if line.startswith(("import anthropic", "from anthropic")):
                raise AssertionError(f"top-level anthropic import in {p.name}")
