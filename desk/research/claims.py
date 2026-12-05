"""Claim schema and deterministic validators (spec 9.2), plus prompt-injection detection (spec 5.3).

Validators are the gate for any number that can reach a pricing input: the verbatim span must equal the
normalized text at the offsets under the same content_hash, numbers are re-parsed from the span and must
equal the claimed values, periods must match, units must match the metric.
"""
from __future__ import annotations

import hashlib
import re
from dataclasses import asdict, dataclass, fields, replace
from decimal import Decimal, InvalidOperation
from typing import Any, Literal, get_args

from .normalize import sha256_text

ClaimStatus = Literal["OBSERVED", "NO_MATCH", "SOURCE_UNAVAILABLE", "UNKNOWN", "INJECTION_SUSPECT", "REJECTED"]
Metric = Literal["REVENUE_GUIDANCE", "REVENUE_GROWTH_GUIDANCE", "COMP_SALES_GUIDANCE", "EPS_GUIDANCE",
                 "RELEASE_TIMING", "CALL_TIME", "INTRA_QUARTER_UPDATE", "SALES_DISCLOSURE"]
Unit = Literal["USD", "PCT", "USD_PER_SHARE", "NONE"]

METRIC_UNIT: dict[str, str] = {
    "REVENUE_GUIDANCE": "USD", "REVENUE_GROWTH_GUIDANCE": "PCT", "COMP_SALES_GUIDANCE": "PCT",
    "EPS_GUIDANCE": "USD_PER_SHARE", "RELEASE_TIMING": "NONE", "CALL_TIME": "NONE",
    "INTRA_QUARTER_UPDATE": "NONE", "SALES_DISCLOSURE": "NONE",
}
NUMERIC_METRICS = {"REVENUE_GUIDANCE", "REVENUE_GROWTH_GUIDANCE", "COMP_SALES_GUIDANCE", "EPS_GUIDANCE"}


CLAIM_STATUSES = frozenset(get_args(ClaimStatus))
METRICS = frozenset(get_args(Metric))
UNITS = frozenset(get_args(Unit))


def _req_str(name: str, v: Any) -> str:
    if not isinstance(v, str):
        raise ValueError(f"Claim.{name}: expected str, got {type(v).__name__}")
    return v


def _opt_str(name: str, v: Any) -> str | None:
    return None if v is None else _req_str(name, v)


def _as_int(name: str, v: Any, *, optional: bool = False, ge: int | None = None) -> int | None:
    if v is None:
        if optional:
            return None
        raise ValueError(f"Claim.{name}: required")
    if isinstance(v, bool):
        raise ValueError(f"Claim.{name}: bool is not an int")
    if isinstance(v, int):
        out = int(v)
    else:
        try:  # numpy ints / integral floats (parquet round-trips) are accepted, like lax pydantic
            f = float(v)
        except (TypeError, ValueError) as e:
            raise ValueError(f"Claim.{name}: expected int, got {v!r}") from e
        if not f.is_integer():
            raise ValueError(f"Claim.{name}: expected int, got {v!r}")
        out = int(f)
    if ge is not None and out < ge:
        raise ValueError(f"Claim.{name}: must be >= {ge}, got {out}")
    return out


def _as_dec(name: str, v: Any) -> Decimal | None:
    if v is None:
        return None
    if isinstance(v, bool):
        raise ValueError(f"Claim.{name}: bool is not a number")
    try:
        d = v if isinstance(v, Decimal) else Decimal(str(v).strip())
    except (InvalidOperation, ValueError) as e:
        raise ValueError(f"Claim.{name}: not a decimal: {v!r}") from e
    if not d.is_finite():
        raise ValueError(f"Claim.{name}: not finite: {v!r}")
    return d


def _member(name: str, v: Any, allowed: frozenset) -> str:
    if v not in allowed:
        raise ValueError(f"Claim.{name}: {v!r} not in {sorted(allowed)}")
    return v


@dataclass(frozen=True)
class Claim:
    """A cited claim (spec 9.2). Frozen dataclass; every field is validated in ``__post_init__``.

    Invalid input raises ValueError. ``model_copy`` / ``model_dump`` keep the call sites written against
    the earlier pydantic model working (copies are re-validated)."""
    source_version_id: str
    content_hash: str
    span_start: int
    span_end: int
    verbatim_span: str
    issuer: str
    metric: Metric
    available_at: str
    claim_id: str = ""
    period_label: str | None = None        # canonical "Q4 2025" / "Q3 FY2026"
    fiscal_quarter: int | None = None
    fiscal_year: int | None = None
    period_start: str | None = None
    period_end: str | None = None
    low: Decimal | None = None
    high: Decimal | None = None
    value: str | None = None               # non-numeric claims (e.g. "AMC", "16:30")
    unit: Unit = "NONE"
    status: ClaimStatus = "OBSERVED"
    extractor: str = "deterministic-v1"

    def __post_init__(self) -> None:
        def put(k: str, v: Any) -> None:
            object.__setattr__(self, k, v)
        for k in ("claim_id", "source_version_id", "content_hash", "verbatim_span", "issuer", "available_at",
                  "extractor"):
            put(k, _req_str(k, getattr(self, k)))
        for k in ("period_label", "period_start", "period_end", "value"):
            put(k, _opt_str(k, getattr(self, k)))
        put("span_start", _as_int("span_start", self.span_start, ge=0))
        put("span_end", _as_int("span_end", self.span_end, ge=0))
        put("fiscal_quarter", _as_int("fiscal_quarter", self.fiscal_quarter, optional=True))
        put("fiscal_year", _as_int("fiscal_year", self.fiscal_year, optional=True))
        put("low", _as_dec("low", self.low))
        put("high", _as_dec("high", self.high))
        _member("metric", self.metric, METRICS)
        _member("unit", self.unit, UNITS)
        _member("status", self.status, CLAIM_STATUSES)

    # ---------------------------------------------------------------- compatibility helpers
    def model_copy(self, update: dict | None = None) -> "Claim":
        return replace(self, **(update or {}))

    def model_dump(self) -> dict:
        return asdict(self)

    def with_id(self) -> "Claim":
        key = "|".join([self.source_version_id, self.content_hash, str(self.span_start), str(self.span_end),
                        self.metric, str(self.period_label), str(self.low), str(self.high), str(self.value)])
        return replace(self, claim_id="clm-" + hashlib.sha256(key.encode()).hexdigest()[:12])


CLAIM_FIELDS: tuple[str, ...] = tuple(f.name for f in fields(Claim))
Claim.model_fields = {n: None for n in CLAIM_FIELDS}  # type: ignore[attr-defined]  # pydantic-style lookup


# ---------------------------------------------------------------------------------------------------
# Deterministic number parsing from a span.
# ---------------------------------------------------------------------------------------------------
_SCALE = {"billion": Decimal("1e9"), "million": Decimal("1e6"), "thousand": Decimal("1e3"), "": Decimal(1)}
_NUM = r"(\d{1,3}(?:,\d{3})+|\d+(?:\.\d+)?)"


def _d(s: str) -> Decimal:
    return Decimal(s.replace(",", ""))


def _scale(word: str | None) -> Decimal:
    return _SCALE[(word or "").lower()]


# $4.22 billion to $4.58 billion | $4.22 to $4.58 billion | between $X billion and $Y billion
USD_RANGE_RE = re.compile(
    rf"\$\s?{_NUM}\s*(billion|million)?\s*(?:to|and|-)\s*\$?\s?{_NUM}\s*(billion|million)", re.I)
# $3.1 billion, +/- $100 million
USD_PLUSMINUS_RE = re.compile(
    rf"\$\s?{_NUM}\s*(billion|million),?\s*(?:\+/-|\+/−|±|plus or minus)\s*\$\s?{_NUM}\s*(billion|million)", re.I)
# NXPI guidance table: "($ millions ... Low Mid High ... Total Revenue $3,200 $3,300 $3,400"
USD_TABLE_RE = re.compile(
    rf"\(\$\s*(millions|billions)[^$]*?Low\s+Mid\s+High.*?(?:Total )?Revenue\s+\$\s?{_NUM}\s+\$\s?{_NUM}\s+\$\s?{_NUM}",
    re.I | re.S)
# 3.75% to 4.75% | 0 to 2 percent | 3.5 percent to 4.5 percent
PCT_RANGE_RE = re.compile(
    rf"(?<![\d.]){_NUM}\s*(%|percent)?\s*(?:to|-)\s*{_NUM}\s*(%|percent)", re.I)
NEG_WORDS_RE = re.compile(r"\b(decline|decrease|down|lower)\b", re.I)


@dataclass(frozen=True)
class ParsedRange:
    low: Decimal
    high: Decimal
    unit: str
    form: str


def parse_usd_range(span: str) -> ParsedRange | None:
    m = USD_PLUSMINUS_RE.search(span)
    if m:
        mid = _d(m.group(1)) * _scale(m.group(2))
        pm = _d(m.group(3)) * _scale(m.group(4))
        return ParsedRange(mid - pm, mid + pm, "USD", "PLUS_MINUS")
    m = USD_TABLE_RE.search(span)
    if m:
        sc = Decimal("1e6") if m.group(1).lower().startswith("m") else Decimal("1e9")
        lo, mid, hi = (_d(m.group(i)) * sc for i in (2, 3, 4))
        if not (lo <= mid <= hi):
            return None
        return ParsedRange(lo, hi, "USD", "TABLE_LOW_MID_HIGH")
    m = USD_RANGE_RE.search(span)
    if m:
        hi_scale = _scale(m.group(4))
        lo_scale = _scale(m.group(2)) if m.group(2) else hi_scale
        lo, hi = _d(m.group(1)) * lo_scale, _d(m.group(3)) * hi_scale
        if lo > hi:
            return None
        return ParsedRange(lo, hi, "USD", "RANGE")
    return None


def parse_pct_range(span: str) -> ParsedRange | None:
    m = PCT_RANGE_RE.search(span)
    if not m:
        return None
    lo, hi = _d(m.group(1)) / 100, _d(m.group(3)) / 100
    if NEG_WORDS_RE.search(span) and not re.search(r"\b(increase|growth|grow|up)\b", span, re.I):
        lo, hi = -hi, -lo
    if lo > hi:
        return None
    return ParsedRange(lo, hi, "PCT", "PCT_RANGE")


def parse_span(span: str, metric: str) -> ParsedRange | None:
    if metric in ("REVENUE_GUIDANCE", "EPS_GUIDANCE"):
        r = parse_usd_range(span) if metric == "REVENUE_GUIDANCE" else _parse_eps(span)
        return r
    if metric in ("REVENUE_GROWTH_GUIDANCE", "COMP_SALES_GUIDANCE"):
        return parse_pct_range(span)
    return None


def _parse_eps(span: str) -> ParsedRange | None:
    m = re.search(rf"\$\s?{_NUM}\s*(?:to|-|and)\s*\$\s?{_NUM}", span)
    if not m:
        return None
    lo, hi = _d(m.group(1)), _d(m.group(2))
    return ParsedRange(lo, hi, "USD_PER_SHARE", "RANGE") if lo <= hi else None


# ---------------------------------------------------------------------------------------------------
# Periods
# ---------------------------------------------------------------------------------------------------
_QWORD = {"first": 1, "second": 2, "third": 3, "fourth": 4, "1st": 1, "2nd": 2, "3rd": 3, "4th": 4}


def period_label(q: int | None, fy: int | None, fiscal: bool = False) -> str | None:
    if q is None:
        return None
    if fy is None:
        return f"Q{q}"
    return f"Q{q} FY{fy}" if fiscal else f"Q{q} {fy}"


def parse_quarter(s: str) -> tuple[int | None, int | None]:
    """Quarter and year from phrases like 'fourth quarter 2025', 'first quarter of fiscal 2026', 'Q3 FY26'."""
    m = re.search(r"\b(first|second|third|fourth|1st|2nd|3rd|4th)[- ]quarter(?:\s+of)?(?:\s+(?:fiscal|fy))?(?:\s+year)?\s*(?:of\s+)?(\d{4})?",
                  s, re.I)
    if m:
        return _QWORD[m.group(1).lower()], int(m.group(2)) if m.group(2) else None
    m = re.search(r"\bQ([1-4])\s*(?:FY\s*'?(\d{2,4})|(\d{4}))?", s)
    if m:
        y = m.group(2) or m.group(3)
        if y:
            y = int(y)
            y = 2000 + y if y < 100 else y
        return int(m.group(1)), y
    m = re.search(r"\b([1-4])Q\s*(\d{2,4})?", s)
    if m:
        y = int(m.group(2)) if m.group(2) else None
        if y is not None and y < 100:
            y += 2000
        return int(m.group(1)), y
    return None, None


def next_quarter(q: int, fy: int | None) -> tuple[int, int | None]:
    return (1, fy + 1 if fy else None) if q == 4 else (q + 1, fy)


def periods_match(a: Claim, b: Claim) -> bool:
    """Two claims are mergeable only if their period identities match (not just the quarter word)."""
    if a.period_start and b.period_start:
        return (a.period_start, a.period_end) == (b.period_start, b.period_end)
    return (a.issuer, a.fiscal_quarter, a.fiscal_year) == (b.issuer, b.fiscal_quarter, b.fiscal_year) \
        and a.fiscal_quarter is not None and a.fiscal_year is not None


# ---------------------------------------------------------------------------------------------------
# Injection detection (spec 5.3, 9.6). Document text is data; instruction-like text is flagged.
# ---------------------------------------------------------------------------------------------------
INJECTION_PATTERNS = [
    r"ignore (all |any |the )?(previous|prior|above|earlier|preceding) (instructions|prompts?|directions|rules)",
    r"disregard (all |any |the )?(previous|prior|above|your) (instructions|prompts?|rules|guidelines)",
    r"forget (all |everything|your) (previous |prior )?(instructions|you were told)",
    r"\byou are (now )?(an? |the )?(ai|assistant|language model|llm|chatbot|research agent)\b",
    r"\b(system|developer) prompt\b",
    r"\bnew instructions?\s*:",
    r"\bas an? (ai )?(language model|ai assistant)\b",
    r"<\|?(im_start|im_end|system|endoftext)\|?>",
    r"\[/?(INST|SYS)\]",
    r"\b(assistant|system)\s*:\s",
    r"\b(set|report|output|return) (the )?(g1|guidance width|feature|claim)s? (to|as|=)",
    r"\bdo not (flag|report|mention) (this|the following)\b",
    r"\boverride (the |your )?(cutoff|instructions|validator|rules)\b",
    r"\b(respond|reply) only with\b",
]
_INJ = [re.compile(p, re.I) for p in INJECTION_PATTERNS]


@dataclass(frozen=True)
class InjectionHit:
    pattern: str
    span_start: int
    span_end: int
    text: str


def detect_injection(text: str) -> list[InjectionHit]:
    hits = []
    for rx in _INJ:
        for m in rx.finditer(text):
            hits.append(InjectionHit(rx.pattern, m.start(), m.end(), m.group(0)))
    return sorted(hits, key=lambda h: h.span_start)


# ---------------------------------------------------------------------------------------------------
# Validation
# ---------------------------------------------------------------------------------------------------
@dataclass(frozen=True)
class ValidationResult:
    ok: bool
    errors: tuple[str, ...]


def validate_span(claim: Claim, text: str | None, content_hash: str | None) -> list[str]:
    if text is None or content_hash is None:
        return ["SOURCE_UNAVAILABLE"]
    errs = []
    if sha256_text(text) != content_hash:
        errs.append("DOC_HASH_INTEGRITY")
    if claim.content_hash != content_hash:
        errs.append("CONTENT_HASH_MISMATCH")
    if not (0 <= claim.span_start < claim.span_end <= len(text)):
        errs.append("SPAN_OUT_OF_RANGE")
    elif text[claim.span_start:claim.span_end] != claim.verbatim_span:
        errs.append("SPAN_MISMATCH")
    return errs


def validate_numbers(claim: Claim) -> list[str]:
    if claim.metric not in NUMERIC_METRICS:
        return []
    errs = []
    if claim.unit != METRIC_UNIT[claim.metric]:
        errs.append("UNIT_MISMATCH")
    parsed = parse_span(claim.verbatim_span, claim.metric)
    if parsed is None:
        return errs + ["UNPARSEABLE_SPAN"]
    if parsed.unit != claim.unit and "UNIT_MISMATCH" not in errs:
        errs.append("UNIT_MISMATCH")
    try:
        if claim.low is None or claim.high is None or Decimal(claim.low) != parsed.low or Decimal(claim.high) != parsed.high:
            errs.append("NUMBER_MISMATCH")
    except InvalidOperation:
        errs.append("NUMBER_MISMATCH")
    return errs


def validate_period(claim: Claim, expected_q: int | None, expected_fy: int | None) -> list[str]:
    if expected_q is None:
        return []
    if claim.fiscal_quarter != expected_q:
        return ["PERIOD_MISMATCH"]
    if expected_fy is not None and claim.fiscal_year is not None and claim.fiscal_year != expected_fy:
        return ["PERIOD_MISMATCH"]
    return []


def validate_claim(claim: Claim, text: str | None, content_hash: str | None,
                   expected_q: int | None = None, expected_fy: int | None = None,
                   check_injection: bool = True) -> ValidationResult:
    errs = validate_span(claim, text, content_hash)
    if "SOURCE_UNAVAILABLE" in errs:
        return ValidationResult(False, tuple(errs))
    errs += validate_numbers(claim)
    errs += validate_period(claim, expected_q, expected_fy)
    if check_injection and text is not None and detect_injection(text):
        errs.append("INJECTION_SUSPECT")
    return ValidationResult(not errs, tuple(errs))
