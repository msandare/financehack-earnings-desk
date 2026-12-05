"""Deterministic research extractors (P0): G1 guidance width, T1 timing evidence, D1/D3 display flags.

Each extractor only uses ResearchTools (cutoff-bound) and emits cited Claims with verbatim spans in the
normalized text, validated by `claims.validate_claim` before any value reaches a feature.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal

import pandas as pd

from .claims import (USD_PLUSMINUS_RE, USD_RANGE_RE, USD_TABLE_RE, Claim, detect_injection, next_quarter,
                     parse_quarter, parse_span, period_label, validate_claim)
from .config import G1_ISSUERS, PEERS
from .index import is_regular_results
from .timing import (parse_dateline, CALL_TIME_RE, DATELINE_RE, TIME_PHRASE_RE, call_class, call_time_et, classify_time_phrase)
from .tools import NO_MATCH, OK, SOURCE_UNAVAILABLE, Document, ResearchTools, ToolError

EXTRACTOR_ID = "deterministic-v1"
MAX_PRIOR_RELEASE_AGE_DAYS = 125  # a prior release older than this cannot be "the prior release" of the event

_FISCAL_ISSUERS = {"WMT", "ADI", "COST"}  # fiscal year != calendar year


@dataclass
class FeatureResult:
    name: str
    value: float | int | str | None
    status: str                 # OBSERVED | UNKNOWN | NO_MATCH | SOURCE_UNAVAILABLE | INJECTION_SUSPECT | NOT_IMPLEMENTED
    reason: str = ""
    evidence_ids: list[str] = field(default_factory=list)
    detail: dict = field(default_factory=dict)


# ---------------------------------------------------------------------------------------------------
# Reported period of a release
# ---------------------------------------------------------------------------------------------------
def reported_period(text: str, filename: str = "", issuer: str = "", dateline: date | None = None) -> tuple[int | None, int | None]:
    head = text[:1500]
    m = re.search(r"fy(\d{2})q([1-4])", filename, re.I)
    if m:
        return int(m.group(2)), 2000 + int(m.group(1))
    m = re.search(r"(first|second|third|fourth)[- ]quarter(?: and (?:full[- ])?(?:fiscal )?(?:year )?)?"
                  r"(?:\s+(?:of\s+)?(?:fiscal\s+)?(?:year\s+)?(\d{4}))?", head, re.I)
    q, y = parse_quarter(head)
    if m:
        q2, y2 = parse_quarter(m.group(0))
        q = q2 or q
        y = y2 or y
    if y is None:
        m2 = re.search(r"\bQ[1-4]\s*FY\s*'?(\d{2,4})", head)
        if m2:
            yy = int(m2.group(1))
            y = 2000 + yy if yy < 100 else yy
    if y is None and q is not None:
        m3 = re.search(r"(first|second|third|fourth)[- ]quarter[^.]{0,60}?\b(20\d\d)\b", head, re.I)
        if m3:
            y = int(m3.group(2))
    if y is None and q is not None and dateline is not None:
        y = _fy_from_dateline(issuer, q, dateline)
    return q, y


def _fy_from_dateline(issuer: str, q: int, d: date) -> int:
    """Fiscal year of the reported quarter from the release date (issuer fiscal calendars)."""
    if issuer == "WMT":            # FY ends Jan 31: Q1-Q3 released in May/Aug/Nov of FY-1, Q4 in Feb of FY
        return d.year if q == 4 else d.year + 1
    if issuer in ("ADI", "COST"):  # FY ends ~Nov 1 (ADI) / ~Sep 1 (COST): Q4 released in Nov/Sep of FY
        return d.year + 1 if (issuer == "COST" and q == 1 and d.month == 12) or (issuer == "ADI" and q == 1 and d.month >= 11) else d.year
    return d.year - 1 if q == 4 and d.month <= 3 else d.year


# ---------------------------------------------------------------------------------------------------
# G1 candidate finders over normalized release text
# ---------------------------------------------------------------------------------------------------
@dataclass(frozen=True)
class Candidate:
    start: int
    end: int
    metric: str
    q: int | None
    fy: int | None
    form: str


_QTR_RX = re.compile(r"(first|second|third|fourth)[- ]quarter(?:\s+of)?(?:\s+(?:fiscal|fy))?(?:\s+year)?\s*(\d{4})?"
                     r"|\bQ([1-4])\b(?:\s*FY\s*'?(\d{2,4}))?", re.I)
_FY_RX = re.compile(r"fiscal year|full[- ]year|for the year|annual|fiscal 20\d\d (?:guidance|outlook)", re.I)


def _nearest_quarter_before(text: str, pos: int, window: int = 400) -> tuple[int | None, int | None, int]:
    lo = max(0, pos - window)
    best = None
    for m in _QTR_RX.finditer(text, lo, pos):
        best = m
    if not best:
        return None, None, -1
    q, y = parse_quarter(best.group(0))
    return q, y, best.start()


def _is_full_year(text: str, qpos: int, pos: int) -> bool:
    """A full-year marker between the quarter mention and the numbers means the range is not quarterly."""
    seg = text[qpos:pos] if qpos >= 0 else text[max(0, pos - 200):pos]
    return bool(_FY_RX.search(seg))


def find_g1_candidates(text: str) -> list[Candidate]:
    out: list[Candidate] = []
    # (a) USD ranges and +/- forms preceded by "revenue"
    for rx, form in ((USD_PLUSMINUS_RE, "PLUS_MINUS"), (USD_RANGE_RE, "RANGE")):
        for m in rx.finditer(text):
            pre = text[max(0, m.start() - 120):m.start()]
            rv = list(re.finditer(r"\b(revenue|net sales|sales)\b", pre, re.I))
            if not rv:
                continue
            start = m.start() - len(pre) + rv[-1].start()
            ctx = text[max(0, m.start() - 500):m.start()]
            if not re.search(r"outlook|guidance|expect|forecast|anticipat", ctx, re.I):
                continue
            q, y, qpos = _nearest_quarter_before(text, start)
            if q is None or _is_full_year(text, qpos, start):
                continue
            out.append(Candidate(start, m.end(), "REVENUE_GUIDANCE", q, y, form))
    # (b) NXPI-style guidance table
    for m in re.finditer(r"Guidance for the (first|second|third|fourth) quarter(?:\s+of)?\s*(\d{4})?", text, re.I):
        t = USD_TABLE_RE.search(text, m.end(), m.end() + 600)
        if t:
            q, y = parse_quarter(m.group(0))
            out.append(Candidate(m.start(), t.end(), "REVENUE_GUIDANCE", q, y, "TABLE_LOW_MID_HIGH"))
    # (c) quarterly net-sales growth ranges (WMT)
    for m in re.finditer(r"(?:(?:first|second|third|fourth) quarter|\bQ[1-4]\b)[^%$]{0,90}?net sales[^%$]{0,40}?"
                         r"(?:increase|grow\w*|up)\D{0,25}?\d+(?:\.\d+)?\s*%?\s*(?:to|-)\s*\d+(?:\.\d+)?\s*%", text, re.I):
        span = m.group(0)
        if _FY_RX.search(span):
            continue
        q, y = parse_quarter(span)
        out.append(Candidate(m.start(), m.end(), "REVENUE_GROWTH_GUIDANCE", q, y, "PCT_RANGE"))
    # (d) quarterly comparable-sales ranges (TGT)
    for m in re.finditer(r"(?:first|second|third|fourth) quarter[^.%]{0,80}?expects?\D{0,30}?"
                         r"\d+(?:\.\d+)?\s*(?:%|percent)?\s*(?:to|-)\s*\d+(?:\.\d+)?\s*(?:%|percent)[^.]{0,40}?comparable sales",
                         text, re.I):
        span = m.group(0)
        if _FY_RX.search(span):
            continue
        q, y = parse_quarter(span)
        out.append(Candidate(m.start(), m.end(), "COMP_SALES_GUIDANCE", q, y, "PCT_RANGE"))
    for m in re.finditer(r"(?:first|second|third|fourth) quarter[^.%]{0,60}?expects?\s+(?:a\s+|an\s+)?comparable sales\s+"
                         r"(?:decline|decrease|increase|growth|change)?\s*(?:of|in the range of|in a range of)\s+"
                         r"\d+(?:\.\d+)?\s*(?:%|percent)?\s*(?:to|-)\s*\d+(?:\.\d+)?\s*(?:%|percent)", text, re.I):
        span = m.group(0)
        if _FY_RX.search(span):
            continue
        q, y = parse_quarter(span)
        out.append(Candidate(m.start(), m.end(), "COMP_SALES_GUIDANCE", q, y, "PCT_RANGE"))
    # (e) quarterly EPS ranges (supplemental metric; reported as G1_EPS, never mixed into G1)
    for m in re.finditer(r"(?:first|second|third|fourth) quarter[^.]{0,160}?EPS\s*(?:\d\s+)?(?:of|to be|is expected to be)?\s*"
                         r"(?:approximately\s+|~)?\$\s?\d+\.\d+\s*(?:to|-)\s*\$\s?\d+\.\d+", text, re.I):
        span = m.group(0)
        if _FY_RX.search(span):
            continue
        q, y = parse_quarter(span)
        out.append(Candidate(m.start(), m.end(), "EPS_GUIDANCE", q, y, "RANGE"))
    out.sort(key=lambda c: c.start)
    return out


_METRIC_PRIORITY = {"REVENUE_GUIDANCE": 0, "REVENUE_GROWTH_GUIDANCE": 1, "COMP_SALES_GUIDANCE": 2}
G1_METRICS = set(_METRIC_PRIORITY)


def g1_value(c: Claim) -> float:
    lo, hi = Decimal(c.low), Decimal(c.high)
    if c.unit in ("USD", "USD_PER_SHARE"):
        mid = (lo + hi) / 2
        return float((hi - lo) / mid)
    # growth range -> implied revenue range: base cancels; width = (h - l) / (1 + (h + l) / 2)
    return float((hi - lo) / (1 + (lo + hi) / 2))


def _claim_from_candidate(doc: Document, c: Candidate, fallback_fy: int | None, fiscal: bool) -> Claim | None:
    span = doc.text[c.start:c.end]
    parsed = parse_span(span, c.metric)
    if parsed is None:
        return None
    fy = c.fy if c.fy is not None else fallback_fy
    return Claim(
        source_version_id=doc.doc_id, content_hash=doc.content_hash, span_start=c.start, span_end=c.end,
        verbatim_span=span, issuer=doc.issuer, metric=c.metric, period_label=period_label(c.q, fy, fiscal),
        fiscal_quarter=c.q, fiscal_year=fy, low=parsed.low, high=parsed.high, unit=parsed.unit,
        status="OBSERVED", available_at=pd.Timestamp(doc.available_at).isoformat(), extractor=EXTRACTOR_ID,
    ).with_id()


def prior_regular_release(tools: ResearchTools, issuer: str) -> tuple[Document | ToolError | None, list]:
    refs = tools.list_documents(issuer, ["earnings_release"])
    for ref in reversed(refs):
        doc = tools.get_document(ref.doc_id)
        if isinstance(doc, ToolError):
            return doc, refs
        if is_regular_results(doc.text):
            return doc, refs
    return None, refs


def extract_g1(tools: ResearchTools, issuer: str, release_date: date | None = None) -> tuple[FeatureResult, list[Claim]]:
    if issuer not in G1_ISSUERS:
        return FeatureResult("G1", None, "UNKNOWN", "NO_QUARTERLY_GUIDANCE"), []
    doc, refs = prior_regular_release(tools, issuer)
    if isinstance(doc, ToolError):
        return FeatureResult("G1", None, SOURCE_UNAVAILABLE, doc.reason), []
    if doc is None:
        if not refs:  # nothing archived for this issuer before the cutoff: the source is unavailable to us
            return FeatureResult("G1", None, SOURCE_UNAVAILABLE, "NO_ARCHIVED_RELEASE (EDGAR archive starts 2022-01)"), []
        return FeatureResult("G1", None, NO_MATCH, "no prior regular release before cutoff",
                             [r.doc_id for r in refs]), []
    if release_date is not None:
        age = (pd.Timestamp(release_date).date() - pd.Timestamp(doc.available_at).date()).days
        if age > MAX_PRIOR_RELEASE_AGE_DAYS:
            return FeatureResult("G1", None, "UNKNOWN", f"STALE_PRIOR_RELEASE age={age}d", [doc.doc_id]), []
    rq, ry = reported_period(doc.text, getattr(doc, "source_url", "").rsplit("/", 1)[-1], issuer, parse_dateline(doc.text))
    exp_q, exp_fy = next_quarter(rq, ry) if rq else (None, None)
    fiscal = issuer in _FISCAL_ISSUERS
    inj = detect_injection(doc.text)
    claims: list[Claim] = []
    for c in find_g1_candidates(doc.text):
        cl = _claim_from_candidate(doc, c, exp_fy, fiscal)
        if cl is None:
            continue
        v = validate_claim(cl, doc.text, doc.content_hash, exp_q, exp_fy, check_injection=False)
        if not v.ok:
            cl = cl.model_copy(update={"status": "REJECTED"})
        claims.append(cl)
    eps = [c for c in claims if c.status == "OBSERVED" and c.metric == "EPS_GUIDANCE"]
    good = [c for c in claims if c.status == "OBSERVED" and c.metric in G1_METRICS]
    detail = {"prior_release_doc": doc.doc_id, "reported_q": rq, "reported_fy": ry, "expected_q": exp_q,
              "expected_fy": exp_fy}
    if eps:
        e = sorted(eps, key=lambda c: c.span_start)[0]
        detail.update({"g1_eps": round(g1_value(e), 6), "g1_eps_claim": e.claim_id})
    if inj:
        claims = [c.model_copy(update={"status": "INJECTION_SUSPECT"}) for c in claims]
        return FeatureResult("G1", None, "INJECTION_SUSPECT", f"{len(inj)} instruction-like spans in source",
                             [doc.doc_id] + [c.claim_id for c in claims],
                             {**detail, "injection": [h.text for h in inj[:3]]}), claims
    if not good:
        return FeatureResult("G1", None, NO_MATCH, "release read; no qualifying next-quarter guidance range",
                             [doc.doc_id], detail), claims
    good.sort(key=lambda c: (_METRIC_PRIORITY[c.metric], c.span_start))
    best = good[0]
    # conflicting same-metric, same-period values -> UNKNOWN (spec 9.2)
    same = [c for c in good if c.metric == best.metric and (c.low, c.high) != (best.low, best.high)]
    if same:
        return FeatureResult("G1", None, "UNKNOWN", "CONFLICTING_GUIDANCE",
                             [c.claim_id for c in [best] + same], detail), claims
    return FeatureResult("G1", round(g1_value(best), 6), "OBSERVED", best.metric, [best.claim_id],
                         {**detail, "metric": best.metric, "low": str(best.low), "high": str(best.high),
                          "period_label": best.period_label}), claims


# ---------------------------------------------------------------------------------------------------
# T1 timing evidence
# ---------------------------------------------------------------------------------------------------
_NOTICE_RX = re.compile(r"(to|will) (report|release|announce|post|host)[^.|]{0,140}?(results|earnings|conference call)"
                        r"|earnings (date|call)|(conference call|webcast)[^.|]{0,40}?(scheduled|on)", re.I)


def _short_claim(doc_id, issuer, content_hash, text, m_start, m_end, metric, value, available_at) -> Claim:
    return Claim(source_version_id=doc_id, content_hash=content_hash, span_start=m_start, span_end=m_end,
                 verbatim_span=text[m_start:m_end], issuer=issuer, metric=metric, value=value, unit="NONE",
                 status="OBSERVED", available_at=pd.Timestamp(available_at).isoformat(),
                 extractor=EXTRACTOR_ID).with_id()


def extract_t1(tools: ResearchTools, issuer: str, release_date: date | None,
               planned_class: str | None = None) -> tuple[FeatureResult, list[Claim]]:
    """Collect release-timing evidence available at the cutoff. A1 owns the timing class; this reports the
    evidence, the four-prior-release class history (3.4 INFERRED rule), and conflicts."""
    claims: list[Claim] = []
    notices = []
    lookback = tools.cutoff - pd.Timedelta(days=45)
    # issuer-side notices (EDGAR advance notices) and third-party news
    refs = [r for r in tools.list_documents(issuer, ["advance_notice"]) if r.available_at >= lookback]
    sources = [("ISSUER", r.doc_id) for r in refs]
    news = tools.search_news("earnings report date results conference call after market close before open", issuer, 8)
    for h in news.items if news.status == OK else []:
        if h.available_at >= lookback:
            sources.append(("THIRD_PARTY", h.doc_id))
    for basis, doc_id in sources:
        doc = tools.get_document(doc_id)
        if isinstance(doc, ToolError):
            continue
        t = doc.text
        if not _NOTICE_RX.search(t):
            continue
        rec = {"doc_id": doc_id, "basis": basis, "available_at": doc.available_at}
        if detect_injection(t):
            rec["injection"] = True
        m = TIME_PHRASE_RE.search(t)
        if m:
            cls = classify_time_phrase(m.group(0))
            rec["time_phrase"], rec["phrase_class"] = m.group(0), cls
            claims.append(_short_claim(doc_id, issuer, doc.content_hash, t, m.start(), m.end(), "RELEASE_TIMING",
                                       cls, doc.available_at))
        m = CALL_TIME_RE.search(t)
        if m:
            ct = call_time_et(m)
            if ct:
                rec["call_time_et"], rec["call_class"] = ct.strftime("%H:%M"), call_class(ct)
                claims.append(_short_claim(doc_id, issuer, doc.content_hash, t, m.start(), m.end(), "CALL_TIME",
                                           ct.strftime("%H:%M"), doc.available_at))
        dm = DATELINE_RE.search(t)
        if dm:
            try:
                rec["stated_date"] = pd.Timestamp(f"{dm.group(1)} {dm.group(2)} {dm.group(3)}").date().isoformat()
            except ValueError:
                pass
        if len(rec) > 3:
            notices.append(rec)
    past = tools.past_releases(issuer)
    prior = [p for p in past if release_date is None or p["release_date"] < pd.Timestamp(release_date).date().isoformat()]
    last4 = [p["release_class"] for p in prior[-4:]]
    consistent = len(last4) == 4 and len(set(last4)) == 1
    issuer_phrase = sorted({n["phrase_class"] for n in notices if n["basis"] == "ISSUER" and n.get("phrase_class")})
    any_phrase = sorted({n["phrase_class"] for n in notices if n.get("phrase_class")})
    conflict = len(issuer_phrase) > 1 or (planned_class in ("AMC", "BMO") and issuer_phrase and planned_class not in issuer_phrase)
    third_conflict = len(any_phrase) > 1
    hint = "CONFIRMED" if len(issuer_phrase) == 1 and not conflict else (
        "INFERRED" if consistent and any(n.get("call_class") for n in notices if n["basis"] == "ISSUER") else "UNCONFIRMED")
    detail = {"prior4_classes": last4, "prior4_consistent": consistent,
              "history_class": last4[0] if consistent else None, "notices": [
                  {k: (v.isoformat() if isinstance(v, pd.Timestamp) else v) for k, v in n.items()} for n in notices],
              "issuer_phrase_classes": issuer_phrase, "third_party_phrase_classes": any_phrase,
              "conflict": bool(conflict), "third_party_conflict": bool(third_conflict),
              "planned_class": planned_class}
    status = "OBSERVED" if (notices or last4) else NO_MATCH
    return FeatureResult("T1", hint, status, "evidence class hint; A1 calendar owns timing_class",
                         [c.claim_id for c in claims] + [p["doc_id"] for p in prior[-4:]], detail), claims


# ---------------------------------------------------------------------------------------------------
# D1, D3 (displayed only), D2 and P1 placeholders
# ---------------------------------------------------------------------------------------------------
# Full fiscal quarter disclosed: a quarter-length or quarter-end cumulative sales figure (COST: 12/16-week
# quarters; cumulative 12/24/36/52/53 weeks ends on a quarter boundary).
_SALES_DISCLOSURE_RX = re.compile(r"(net sales|sales) (for|of) the (twelve|sixteen|seventeen|thirteen|first (12|24|36|52|53))[- ]weeks?"
                                  r"|(twelve|sixteen)[- ]week (period|quarter)[^.|]{0,60}net sales", re.I)
_UPDATE_RX = re.compile(r"(preliminary|pre-announce|updates?|reaffirms?|raises|lowers|cuts|withdraws)\s+(its\s+)?"
                        r"(fiscal\s+\w+\s+)?(quarter\w*\s+)?(guidance|outlook|forecast|results)", re.I)


def extract_d1(tools: ResearchTools, issuer: str, prior_release_at: pd.Timestamp | None) -> tuple[FeatureResult, list[Claim]]:
    lo = prior_release_at or (tools.cutoff - pd.Timedelta(days=100))
    claims = []
    for ref in tools.list_documents(issuer, ["monthly_sales_release", "eight_k_exhibit"]):
        if ref.available_at <= lo:
            continue
        doc = tools.get_document(ref.doc_id)
        if isinstance(doc, ToolError):
            continue
        m = _SALES_DISCLOSURE_RX.search(doc.text)
        if m and re.search(r"net sales", doc.text, re.I):
            claims.append(_short_claim(doc.doc_id, issuer, doc.content_hash, doc.text, m.start(), m.end(),
                                       "SALES_DISCLOSURE", "1", doc.available_at))
    news = tools.search_news("net sales results weeks ended comparable sales monthly", issuer, 8)
    for h in news.items if news.status == OK else []:
        if h.available_at <= lo:
            continue
        m = _SALES_DISCLOSURE_RX.search(h.text)
        if m and "sales" in h.text.lower():
            claims.append(_short_claim(h.doc_id, issuer, h.content_hash, h.text, m.start(), m.end(),
                                       "SALES_DISCLOSURE", "1", h.available_at))
    if claims:
        return FeatureResult("D1", 1, "OBSERVED", "displayed only", [c.claim_id for c in claims]), claims
    return FeatureResult("D1", 0, NO_MATCH, "displayed only; no quarter sales disclosure found in archive "
                         "(COST monthly sales releases are mostly not filed on EDGAR)"), claims


def extract_d3(tools: ResearchTools, issuer: str, prior_release_at: pd.Timestamp | None) -> tuple[FeatureResult, list[Claim]]:
    lo = prior_release_at or (tools.cutoff - pd.Timedelta(days=100))
    claims = []
    for ref in tools.list_documents(issuer, ["earnings_release", "eight_k_exhibit", "eight_k"]):
        if ref.available_at <= lo:
            continue
        doc = tools.get_document(ref.doc_id)
        if isinstance(doc, ToolError):
            continue
        if ref.kind == "earnings_release" and not is_regular_results(doc.text):
            claims.append(_short_claim(doc.doc_id, issuer, doc.content_hash, doc.text, 0, min(200, len(doc.text)),
                                       "INTRA_QUARTER_UPDATE", "OFF_CYCLE_2.02", doc.available_at))
            continue
        m = _UPDATE_RX.search(doc.text)
        if m and ref.kind != "eight_k":
            claims.append(_short_claim(doc.doc_id, issuer, doc.content_hash, doc.text, m.start(), m.end(),
                                       "INTRA_QUARTER_UPDATE", m.group(0), doc.available_at))
    v = 1 if claims else 0
    return FeatureResult("D3", v, "OBSERVED", "displayed; triggers review flag",
                         [c.claim_id for c in claims]), claims


def extract_d2(tools: ResearchTools, issuer: str) -> FeatureResult:
    if issuer not in ("NXPI", "ADI"):
        return FeatureResult("D2", None, "UNKNOWN", "NOT_APPLICABLE")
    peers = tools.peer_releases(issuer)
    return FeatureResult("D2", None, "NOT_IMPLEMENTED", "P1: exposure-materiality check not implemented",
                         [p["doc_id"] for p in peers])


def extract_p1(tools: ResearchTools, issuer: str) -> FeatureResult:
    if issuer not in ("NXPI", "ADI"):
        return FeatureResult("P1", None, "UNKNOWN", "NO_EARLIER_PEER" if issuer == "TXN" else "NOT_APPLICABLE")
    peers = [p for p in tools.peer_releases(issuer) if p["issuer"] in PEERS[issuer]]
    if not peers:
        return FeatureResult("P1", None, NO_MATCH, "no earlier same-period peer release")
    with_move = [p for p in peers if p.get("move_abs") is not None]
    return FeatureResult("P1", None, "UNKNOWN", "PEER_IM_UNAVAILABLE (peer IM at S 15:30 not provided to research)",
                         [p["doc_id"] for p in peers],
                         {"peer_moves": [{"issuer": p["issuer"], "release_date": p["release_date"],
                                          "move_abs": p["move_abs"]} for p in with_move]})
