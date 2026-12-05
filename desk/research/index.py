"""Document index: EDGAR 8-K documents + Finnhub news -> source versions with available_at.

Every row is a *source version* (spec 4.3): doc_id, issuer, kind, available_at (UTC), availability_basis,
timestamp_precision, source_url, original_hash (raw bytes), content_hash (normalized text), path.
Historical reconstruction: retrieved_at is never used for availability.
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass
from pathlib import Path

import pandas as pd

from .config import UNIVERSE, ResearchPaths
from .normalize import NORMALIZER_VERSION, normalize_html, normalize_text, sha256_bytes, sha256_text

KINDS = ("earnings_release", "eight_k", "eight_k_exhibit", "advance_notice", "monthly_sales_release", "news")

DOC_COLUMNS = [
    "doc_id", "issuer", "kind", "available_at", "availability_basis", "timestamp_precision",
    "source_url", "original_hash", "content_hash", "path", "filing_date", "accession", "items",
    "exhibit_type", "filename", "title", "n_chars", "family_id", "news_source", "normalizer_version",
    "provider_time_raw",
]

# Finnhub `datetime` is not UTC for every source (A6 finding, verified on TXN/WMT/AMD/DAL Oct-Nov 2026):
# Benzinga stamps US/Eastern wall-clock as if it were UTC. Rule (shared with desk/forecast):
#   Benzinga -> reinterpret the stamp as America/New_York local time (= +4 h EDT, +5 h EST)
#   Yahoo    -> +0 (verified UTC)
#   other    -> +5 h (unverified; conservative upper bound on the ET-as-UTC error)
NEWS_TIME_RULE = {
    "Benzinga": "ET_WALLCLOCK_AS_UTC",
    "Yahoo": "UTC",
}
NEWS_UNVERIFIED_DELAY = pd.Timedelta(hours=5)
NEWS_TIME_RULE_DOC = ("Finnhub datetime: Benzinga reinterpreted as America/New_York wall-clock (+4h EDT/+5h EST); "
                      "Yahoo as UTC (+0); all other sources +5h conservative")


def news_available_at(source: str | None, unix_ts: int) -> tuple[pd.Timestamp, str]:
    raw = pd.Timestamp(int(unix_ts), unit="s")  # naive wall-clock as stamped
    rule = NEWS_TIME_RULE.get(source or "")
    if rule == "UTC":
        return raw.tz_localize("UTC"), "PROVIDER_PUBLISH_TIME_UTC"
    if rule == "ET_WALLCLOCK_AS_UTC":
        return (raw.tz_localize("America/New_York", ambiguous=False, nonexistent="shift_forward").tz_convert("UTC"),
                "PROVIDER_PUBLISH_TIME_ET_CORRECTED")
    return raw.tz_localize("UTC") + NEWS_UNVERIFIED_DELAY, "PROVIDER_PUBLISH_TIME_UNVERIFIED_PLUS5H"

_DOC_RE = re.compile(
    r"&lt;TYPE&gt;([^\n<]+)\n&lt;SEQUENCE&gt;(\d+)\n&lt;FILENAME&gt;([^\n<]+)(?:\n&lt;DESCRIPTION&gt;([^\n<]*))?"
)
_REGULAR_RESULTS_RE = re.compile(
    r"(first|second|third|fourth|1st|2nd|3rd|4th)[- ]quarter|\bQ[1-4]\b|quarter(ly)? (results|earnings)|fiscal (year )?\d{4} results",
    re.I,
)
_ADVANCE_NOTICE_RE = re.compile(
    r"(will|to) (report|release|announce|host)[^.]{0,160}(results|conference call|earnings)", re.I
)
_MONTHLY_SALES_RE = re.compile(r"net sales of \$[\d.,]+ (billion|million) for the (retail month|[\w-]+ weeks?)", re.I)


@dataclass
class IndexedDoc:
    row: dict
    text: str


def _parse_index_headers(folder: Path) -> list[tuple[str, int, str, str]]:
    idx = sorted(folder.glob("*index-headers.html"))
    if not idx:
        return []
    raw = idx[0].read_text(errors="replace")
    out = []
    for ty, seq, fn, desc in _DOC_RE.findall(raw):
        out.append((ty.strip(), int(seq), fn.strip(), (desc or "").strip()))
    return out


def _title(text: str) -> str:
    return text[:200]


def _pick_earnings_release(cands: list[tuple[str, int, str, str, str]]) -> str | None:
    """cands: (type, seq, filename, desc, text). Return filename of the press release exhibit."""
    if not cands:
        return None

    def score(c):
        ty, seq, fn, desc, text = c
        low = fn.lower()
        bad = any(k in low for k in ("dividend", "presentation", "transfer"))
        good_name = any(k in low for k in ("earnings", "ex99", "exhibit991", "ex-99", "991"))
        head = text[:3000].lower()
        results = ("results" in head) or ("reports" in head)
        return (not bad, results, good_name, len(text) > 3000, -seq)

    return max(cands, key=score)[2]


def index_edgar(paths: ResearchPaths, issuers=UNIVERSE) -> list[IndexedDoc]:
    docs: list[IndexedDoc] = []
    for issuer in issuers:
        base = paths.edgar_docs / issuer
        if not base.exists():
            continue
        for folder in sorted(p for p in base.iterdir() if p.is_dir()):
            meta_p = folder / "_meta.json"
            if not meta_p.exists():
                continue
            meta = json.loads(meta_p.read_text())
            acc = meta["accession"]
            items = meta.get("items", "")
            available_at = pd.Timestamp(meta["acceptance_datetime"]).tz_convert("UTC")
            listing = _parse_index_headers(folder)
            listed = {fn: (ty, seq, desc) for ty, seq, fn, desc in listing}
            files = [f for f in sorted(folder.iterdir()) if f.suffix.lower() in (".htm", ".html", ".txt")
                     and "index-headers" not in f.name]
            parsed = []
            for f in files:
                ty, seq, desc = listed.get(f.name, ("8-K" if f.name == meta.get("primary_doc") else "UNKNOWN", 0, ""))
                if not (ty.startswith("EX-99") or ty == "8-K"):
                    continue
                raw = f.read_bytes()
                text = normalize_html(raw)
                parsed.append((ty, seq, f, desc, raw, text))
            er_fn = None
            if "2.02" in items:
                er_fn = _pick_earnings_release([(ty, seq, f.name, desc, text) for ty, seq, f, desc, raw, text in parsed
                                                if ty.startswith("EX-99")])
            for ty, seq, f, desc, raw, text in parsed:
                if ty == "8-K":
                    kind = "eight_k"
                elif f.name == er_fn:
                    kind = "earnings_release"
                elif "2.02" not in items and _ADVANCE_NOTICE_RE.search(text[:4000]):
                    kind = "advance_notice"
                elif _MONTHLY_SALES_RE.search(text[:4000]):
                    kind = "monthly_sales_release"
                else:
                    kind = "eight_k_exhibit"
                content_hash = sha256_text(text)
                row = dict(
                    doc_id=f"edgar-{issuer.lower()}-{acc}-{seq:02d}",
                    issuer=issuer, kind=kind, available_at=available_at,
                    availability_basis="RECONSTRUCTED_EDGAR_ACCEPTANCE", timestamp_precision="second",
                    source_url=meta.get("source_url", "") + f.name, original_hash=sha256_bytes(raw),
                    content_hash=content_hash, path=str(f), filing_date=meta.get("filing_date"),
                    accession=acc, items=items, exhibit_type=ty, filename=f.name, title=_title(text),
                    n_chars=len(text), family_id=content_hash, news_source=None,
                    normalizer_version=NORMALIZER_VERSION, provider_time_raw=None,
                )
                docs.append(IndexedDoc(row, text))
    return docs


def _headline_family(headline: str) -> str:
    key = re.sub(r"[^a-z0-9 ]", "", headline.lower())
    key = re.sub(r"\s+", " ", key).strip()
    return sha256_text(key)


def index_news(paths: ResearchPaths, issuers=UNIVERSE) -> list[IndexedDoc]:
    seen: set[tuple[str, int]] = set()
    docs: list[IndexedDoc] = []
    if not paths.finnhub_news.exists():
        return docs
    for f in sorted(paths.finnhub_news.glob("*.json")):
        issuer = f.name.split("_")[0]
        if issuer not in issuers:
            continue
        raw_all = json.loads(f.read_text())
        for art in raw_all:
            nid = int(art.get("id", 0))
            if (issuer, nid) in seen or not art.get("datetime"):
                continue
            seen.add((issuer, nid))
            headline = normalize_text(art.get("headline") or "")
            summary = normalize_text(art.get("summary") or "")
            text = (headline + " | " + summary).strip(" |")
            raw = json.dumps(art, sort_keys=True).encode()
            avail, basis = news_available_at(art.get("source"), art["datetime"])
            row = dict(
                doc_id=f"news-{issuer.lower()}-{nid}", issuer=issuer, kind="news",
                available_at=avail, provider_time_raw=int(art["datetime"]),
                availability_basis=basis, timestamp_precision="second",
                source_url=art.get("url", ""), original_hash=sha256_bytes(raw), content_hash=sha256_text(text),
                path=f"{f}#id={nid}", filing_date=None, accession=None, items=None, exhibit_type=None,
                filename=f.name, title=headline[:200], n_chars=len(text), family_id=_headline_family(headline),
                news_source=art.get("source"), normalizer_version=NORMALIZER_VERSION,
            )
            docs.append(IndexedDoc(row, text))
    return docs


def build_index(paths: ResearchPaths | None = None, issuers=UNIVERSE) -> tuple[pd.DataFrame, pd.DataFrame]:
    paths = paths or ResearchPaths()
    docs = index_edgar(paths, issuers) + index_news(paths, issuers)
    meta = pd.DataFrame([d.row for d in docs], columns=DOC_COLUMNS)
    texts = pd.DataFrame({"doc_id": [d.row["doc_id"] for d in docs],
                          "content_hash": [d.row["content_hash"] for d in docs],
                          "text": [d.text for d in docs]})
    if not meta.empty:
        meta["available_at"] = pd.to_datetime(meta["available_at"], utc=True)
        meta = meta.sort_values(["issuer", "available_at", "doc_id"]).reset_index(drop=True)
        assert meta["doc_id"].is_unique, "duplicate doc_id"
    return meta, texts


def write_index(meta: pd.DataFrame, texts: pd.DataFrame, out_dir: Path) -> None:
    out_dir.mkdir(parents=True, exist_ok=True)
    meta.to_parquet(out_dir / "documents.parquet", index=False)
    texts.to_parquet(out_dir / "document_text.parquet", index=False)


def load_index(out_dir: Path) -> tuple[pd.DataFrame, pd.DataFrame]:
    meta = pd.read_parquet(out_dir / "documents.parquet")
    texts = pd.read_parquet(out_dir / "document_text.parquet")
    meta["available_at"] = pd.to_datetime(meta["available_at"], utc=True)
    return meta, texts


def is_regular_results(text: str) -> bool:
    """True if a press release reads like a regular quarterly results release (not an off-cycle item)."""
    head = text[:1500]
    return bool(_REGULAR_RESULTS_RE.search(head)) and bool(re.search(r"results|earnings|reports", head, re.I))
