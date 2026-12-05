"""AsOf research tools (spec 9.1). Every call enforces the job cutoff t_r and is logged with the max
available_at it returned. The research agent (deterministic or LLM) sees only these tools.

News providers are pluggable (`NewsProvider`): Finnhub local archive is P0; a You.com adapter (22.4)
can be registered without changing callers.
"""
from __future__ import annotations

import json
import os
import time as _time
from dataclasses import asdict, dataclass, field
from typing import Iterable, Protocol, Sequence

import pandas as pd

from .config import PEER_LOOKBACK_DAYS, PEERS
from .index import is_regular_results
from .store import CutoffViolation, DocumentStore, to_utc
from .timing import release_timing

SOURCE_UNAVAILABLE = "SOURCE_UNAVAILABLE"
NO_MATCH = "NO_MATCH"
OK = "OK"


@dataclass
class ToolCall:
    job_id: str
    tool: str
    args: str
    cutoff: str
    status: str
    n_results: int
    max_available_at: str | None
    elapsed_ms: float


@dataclass(frozen=True)
class DocRef:
    doc_id: str
    issuer: str
    kind: str
    available_at: pd.Timestamp
    content_hash: str
    source_url: str
    title: str
    filing_date: str | None = None
    family_id: str | None = None


@dataclass(frozen=True)
class Document:
    doc_id: str
    issuer: str
    kind: str
    available_at: pd.Timestamp
    content_hash: str
    text: str
    source_url: str


@dataclass(frozen=True)
class SearchHit:
    doc_id: str
    issuer: str
    kind: str
    available_at: pd.Timestamp
    content_hash: str
    span_start: int
    span_end: int
    text: str
    score: float
    family_id: str | None = None


@dataclass(frozen=True)
class ToolError:
    status: str          # SOURCE_UNAVAILABLE
    reason: str


@dataclass
class ToolResult:
    status: str          # OK | NO_MATCH | SOURCE_UNAVAILABLE
    items: list = field(default_factory=list)
    reason: str = ""


class NewsProvider(Protocol):
    name: str

    def search(self, query: str, issuer: str | None, cutoff: pd.Timestamp, limit: int) -> ToolResult: ...


class FinnhubArchiveNews:
    """Finnhub company-news archive in the document store; admits items published strictly before cutoff."""
    name = "finnhub_archive"

    def __init__(self, store: DocumentStore):
        self.store = store

    def search(self, query, issuer, cutoff, limit) -> ToolResult:
        hits = self.store.search(query, cutoff, issuer=issuer, kinds=["news"], top_k=limit * 3, strict=True)
        return ToolResult(OK if hits else NO_MATCH, hits)


class YouComNews:
    """You.com Search adapter placeholder (spec 22.4). Historical mode is P1; without YDC_API_KEY it reports
    SOURCE_UNAVAILABLE so the job falls back to issuer/EDGAR documents (labeled, never silent).

    Admission rule to implement when enabled: freshness range ending the day before the cutoff date,
    page_age treated as date precision (available_at = next session open), reject UPDATED_AFTER_CUTOFF /
    DATE_UNVERIFIED, tag availability_basis=RECONSTRUCTED_WEB, contamination=POSSIBLE.
    """
    name = "youcom"

    def __init__(self, api_key: str | None = None):
        self.api_key = api_key or os.environ.get("YDC_API_KEY") or os.environ.get("YOUCOM_API_KEY")

    def search(self, query, issuer, cutoff, limit) -> ToolResult:
        if not self.api_key:
            return ToolResult(SOURCE_UNAVAILABLE, [], "youcom: no API key configured")
        return ToolResult(SOURCE_UNAVAILABLE, [], "youcom: historical admission not implemented (P1)")


def _ts(x) -> str | None:
    return None if x is None else pd.Timestamp(x).isoformat()


class ResearchTools:
    """Tools bound to one research job (issuer, period, policy, t_r). The cutoff cannot be changed."""

    def __init__(self, store: DocumentStore, cutoff, job_id: str = "job",
                 resolved_moves: pd.DataFrame | None = None,
                 news_providers: Sequence[NewsProvider] | None = None):
        self.__cutoff = to_utc(cutoff)
        self.store = store
        self.job_id = job_id
        self._moves = resolved_moves
        self.news_providers = list(news_providers) if news_providers is not None else [FinnhubArchiveNews(store)]
        self.log: list[ToolCall] = []

    @property
    def cutoff(self) -> pd.Timestamp:
        return self.__cutoff

    # ---- logging + bound re-check ------------------------------------------------------------
    def _record(self, tool, args, status, items, t0, strict=False):
        ts = [getattr(i, "available_at", None) if not isinstance(i, dict) else i.get("available_at") for i in items]
        ts = [pd.Timestamp(t) for t in ts if t is not None and not pd.isna(t)]
        mx = max(ts) if ts else None
        if mx is not None and (mx > self.cutoff or (strict and mx >= self.cutoff)):
            raise CutoffViolation(f"{tool} returned {mx} after cutoff {self.cutoff}")
        self.log.append(ToolCall(self.job_id, tool, json.dumps(args, default=str, sort_keys=True),
                                 self.cutoff.isoformat(), status, len(items), _ts(mx),
                                 round((_time.perf_counter() - t0) * 1000, 2)))

    @staticmethod
    def _ref(r) -> DocRef:
        return DocRef(r["doc_id"], r["issuer"], r["kind"], r["available_at"], r["content_hash"],
                      r["source_url"], r["title"], r.get("filing_date"), r.get("family_id"))

    # ---- tools ---------------------------------------------------------------------------------
    def list_documents(self, issuer: str, kinds: Iterable[str] | None = None) -> list[DocRef]:
        t0 = _time.perf_counter()
        rows = self.store.eligible(self.cutoff, issuer, list(kinds) if kinds else None)
        out = [self._ref(r) for _, r in rows.iterrows()]
        self._record("list_documents", {"issuer": issuer, "kinds": list(kinds or [])}, OK if out else NO_MATCH, out, t0)
        return out

    def get_document(self, source_version_id: str) -> Document | ToolError:
        t0 = _time.perf_counter()
        r = self.store.row(source_version_id, self.cutoff)
        got = self.store.text(source_version_id, self.cutoff) if r is not None else None
        if r is None or got is None:
            self._record("get_document", {"id": source_version_id}, SOURCE_UNAVAILABLE, [], t0)
            return ToolError(SOURCE_UNAVAILABLE, "not available at cutoff or failed integrity check")
        text, h = got
        doc = Document(r["doc_id"], r["issuer"], r["kind"], r["available_at"], h, text, r["source_url"])
        self._record("get_document", {"id": source_version_id}, OK, [doc], t0)
        return doc

    def search_documents(self, query: str, issuer: str | None = None, kinds: Iterable[str] | None = None,
                         top_k: int = 8) -> ToolResult:
        t0 = _time.perf_counter()
        kinds = [k for k in (kinds or []) if k != "news"] or None
        hits = self.store.search(query, self.cutoff, issuer, kinds or
                                 ["earnings_release", "eight_k", "eight_k_exhibit", "advance_notice",
                                  "monthly_sales_release"], top_k)
        out = []
        for p, s in hits:
            r = self.store.row(p.doc_id, self.cutoff)
            out.append(SearchHit(p.doc_id, r["issuer"], r["kind"], r["available_at"], r["content_hash"],
                                 p.span_start, p.span_end, p.text, round(s, 4), r["family_id"]))
        res = ToolResult(OK if out else NO_MATCH, out)
        self._record("search_documents", {"query": query, "issuer": issuer, "kinds": kinds}, res.status, out, t0)
        return res

    def search_news(self, query: str, issuer: str | None = None, limit: int = 8) -> ToolResult:
        """News published strictly before the cutoff; syndicated copies collapse into one evidence family."""
        t0 = _time.perf_counter()
        items: list[SearchHit] = []
        statuses = []
        for prov in self.news_providers:
            r = prov.search(query, issuer, self.cutoff, limit)
            statuses.append(r.status)
            for p, s in (r.items or []):
                row = self.store.row(p.doc_id, self.cutoff)
                if row is None or row["available_at"] >= self.cutoff:
                    continue
                items.append(SearchHit(p.doc_id, row["issuer"], "news", row["available_at"], row["content_hash"],
                                       p.span_start, p.span_end, p.text, round(s, 4), row["family_id"]))
        fams: dict[str, SearchHit] = {}
        for h in items:  # earliest copy of each family is kept
            k = h.family_id or h.doc_id
            if k not in fams or h.available_at < fams[k].available_at:
                fams[k] = h
        out = sorted(fams.values(), key=lambda h: (-h.score, h.doc_id))[:limit]
        if out:
            status = OK
        elif statuses and all(s == SOURCE_UNAVAILABLE for s in statuses):
            status = SOURCE_UNAVAILABLE
        else:
            status = NO_MATCH
        self._record("search_news", {"query": query, "issuer": issuer}, status, out, t0, strict=True)
        return ToolResult(status, out)

    def _releases(self, issuer: str) -> list[dict]:
        rows = self.store.eligible(self.cutoff, issuer, ["earnings_release"])
        out = []
        for _, r in rows.iterrows():
            got = self.store.text(r["doc_id"], self.cutoff)
            if got is None:
                continue
            text = got[0]
            if not is_regular_results(text):
                continue
            rt = release_timing(r["available_at"], text)
            out.append(dict(issuer=issuer, release_date=rt.release_date.isoformat(), release_class=rt.release_class,
                            class_basis=rt.basis, doc_id=r["doc_id"], available_at=r["available_at"]))
        return out

    def _moves_for(self, issuer: str) -> dict[str, dict]:
        if self._moves is None or self._moves.empty:
            return {}
        m = self._moves[self._moves["ticker"] == issuer].copy()
        m["available_at"] = pd.to_datetime(m["available_at"], utc=True)
        m = m[m["available_at"] <= self.cutoff]  # label availability rule (4.6)
        return {str(pd.Timestamp(r["release_date"]).date()): dict(move_abs=float(r["move_abs"]),
                                                                  move_available_at=r["available_at"])
                for _, r in m.iterrows()}

    def past_releases(self, issuer: str) -> list[dict]:
        """Prior releases with class from their own timestamps; reaction moves only if resolved before cutoff."""
        t0 = _time.perf_counter()
        rel = self._releases(issuer)
        mv = self._moves_for(issuer)
        for r in rel:
            m = mv.get(r["release_date"])
            r["move_abs"] = m["move_abs"] if m else None
            r["move_available_at"] = m["move_available_at"] if m else None
        items = [{**r, "available_at": max([x for x in (r["available_at"], r["move_available_at"]) if x is not None])}
                 for r in rel]
        self._record("past_releases", {"issuer": issuer}, OK if rel else NO_MATCH, items, t0)
        return rel

    def peer_releases(self, target: str, lookback_days: int = PEER_LOOKBACK_DAYS) -> list[dict]:
        """Earlier same-period releases by configured peers (peer map is configuration)."""
        t0 = _time.perf_counter()
        lo = self.cutoff - pd.Timedelta(days=lookback_days)
        out = []
        for peer in PEERS.get(target, ()):
            mv = self._moves_for(peer)
            for r in self._releases(peer):
                if r["available_at"] >= lo:
                    m = mv.get(r["release_date"])
                    r["move_abs"] = m["move_abs"] if m else None
                    r["move_available_at"] = m["move_available_at"] if m else None
                    out.append(r)
        out.sort(key=lambda r: r["available_at"])
        self._record("peer_releases", {"target": target, "lookback_days": lookback_days},
                     OK if out else NO_MATCH, out, t0)
        return out

    def log_records(self) -> list[dict]:
        return [asdict(c) for c in self.log]


class ResearchAsOfView:
    """Partial AsOfView (desk.contracts) for research consumers: documents and resolved_events only.
    spot/chain belong to the market-data provider and are deliberately absent from research."""

    def __init__(self, tools: ResearchTools):
        self._tools = tools

    @property
    def cutoff(self) -> pd.Timestamp:
        return self._tools.cutoff

    def documents(self, issuer: str, kinds: Sequence[str]) -> list:
        return self._tools.list_documents(issuer, kinds)

    def resolved_events(self, issuer: str | None) -> list:
        return self._tools.past_releases(issuer) if issuer else []

    def spot(self, issuer: str):
        raise NotImplementedError("research has no market-data access")

    def chain(self, issuer: str) -> list:
        raise NotImplementedError("research has no market-data access")
