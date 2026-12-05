"""Cutoff-enforcing AsOf tools for the move forecaster (sections 4.3, 4.5, 8.3, 9.1).

Every tool is bound to one cutoff (t_f, or issuance time for prospective events) when the toolbox is
constructed; no tool takes a cutoff argument from the model. Until A3's ``desk.research`` tools land this
module reads the pre-downloaded sources directly:

* EDGAR 8-K filings: ``DATA_ROOT/edgar/docs/<T>/<date>_<acc>/`` with ``_meta.json``;
  available_at = EDGAR ``acceptance_datetime`` (conservative, DATA.md).
* Finnhub news: ``DATA_ROOT/finnhub/news/<T>_<release>.json``; ``datetime`` is UNIX publish time.
  Files contain post-release articles; only articles with datetime < cutoff are admitted.
* Daily closes (Yahoo): a session's close is available at that session's 16:00 ET close.
* Past releases and resolved moves: :class:`MoveStore` filtered by label available_at <= cutoff.

All document text is data; instruction-like text is flagged INJECTION_SUSPECT (section 5.3).
"""
from __future__ import annotations

import functools
import hashlib
import html
import json
import re
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

import pandas as pd

from .config import ForecastConfig
from .data import MoveStore, close_utc

INJECTION_RE = re.compile(r"(ignore (all|any|previous) instructions|you are (an|a) (ai|language model)|"
                          r"system prompt|disregard (the|your) (rules|instructions))", re.I)
MAX_DOC_CHARS = 12000

# Finnhub ``datetime`` is not UTC for every source. Measured on Oct-Nov 2026 releases against EDGAR
# acceptance and Yahoo wire times: Benzinga stamps are US/Eastern wall-clock (EDT, UTC-4) written as UTC,
# so its headlines ("TXN Q3 EPS $2.62 Beats") appear ~4 h *before* the release. Admission therefore uses
# available_at = datetime + shift(source). Yahoo stamps matched wire times (shift 0). Unverified sources
# get the conservative 5 h shift (largest possible ET offset), so they can only become visible later.
NEWS_SOURCE_SHIFT_S = {"Yahoo": 0, "Benzinga": 4 * 3600}
NEWS_DEFAULT_SHIFT_S = 5 * 3600


def news_available_at(article: dict) -> float | None:
    ts = article.get("datetime")
    if not isinstance(ts, (int, float)):
        return None
    return float(ts) + NEWS_SOURCE_SHIFT_S.get(article.get("source") or "", NEWS_DEFAULT_SHIFT_S)


def _strip_html(raw: str) -> str:
    raw = re.sub(r"(?is)<(script|style).*?</\1>", " ", raw)
    raw = re.sub(r"(?s)<[^>]+>", " ", raw)
    raw = html.unescape(raw)
    return re.sub(r"\s+", " ", raw).strip()


@functools.lru_cache(maxsize=4)
def _prices(data_root: str) -> pd.DataFrame:
    parts = []
    for name in ("daily_prices.csv", "daily_prices_extra.csv"):
        p = Path(data_root) / "yahoo" / name
        if p.exists():
            d = pd.read_csv(p, usecols=["date", "ticker", "Close", "Adj Close", "Volume"])
            parts.append(d)
    if not parts:
        return pd.DataFrame(columns=["date", "ticker", "Close", "Adj Close", "Volume"])
    d = pd.concat(parts).drop_duplicates(["date", "ticker"], keep="first")
    d["date"] = pd.to_datetime(d["date"]).dt.date
    return d.sort_values(["ticker", "date"]).reset_index(drop=True)


@dataclass
class Toolbox:
    cfg: ForecastConfig
    ticker: str
    event_id: str
    cutoff: datetime
    store: MoveStore
    baseline_payload: dict
    im_payload: dict
    extra_tools: dict = field(default_factory=dict)   # name -> (schema, callable) e.g. You.com (22.4)
    seen_ids: set = field(default_factory=set)
    log: list = field(default_factory=list)

    # ------------------------------------------------------------------ documents (EDGAR)
    def _doc_index(self) -> list[dict]:
        root = self.cfg.data_root / "edgar" / "docs" / self.ticker
        out = []
        if not root.exists():
            return out
        for d in sorted(root.iterdir()):
            mp = d / "_meta.json"
            if not mp.exists():
                continue
            meta = json.loads(mp.read_text())
            acc = pd.Timestamp(meta.get("acceptance_datetime"))
            if pd.isna(acc):
                continue  # undated: unavailable to strict runs (4.3)
            if acc.tzinfo is None:
                acc = acc.tz_localize("UTC")
            if acc > pd.Timestamp(self.cutoff):
                continue
            for f in sorted(d.iterdir()):
                if f.suffix.lower() not in (".htm", ".html", ".txt") or "index-headers" in f.name:
                    continue
                out.append({"doc_id": f"edgar:{meta['accession']}:{f.name}", "path": str(f),
                            "form": meta.get("form"), "items": meta.get("items"),
                            "filing_date": meta.get("filing_date"), "available_at": acc.isoformat(),
                            "is_primary": f.name == meta.get("primary_doc")})
        return out

    def list_documents(self, limit: int = 20) -> dict:
        idx = self._doc_index()
        idx = sorted(idx, key=lambda r: (r["available_at"], r["doc_id"]), reverse=True)[:max(1, min(limit, 50))]
        for r in idx:
            self.seen_ids.add(r["doc_id"])
        return {"cutoff": self.cutoff.isoformat(), "documents": [{k: v for k, v in r.items() if k != "path"} for r in idx]}

    def get_document(self, doc_id: str, offset: int = 0) -> dict:
        idx = {r["doc_id"]: r for r in self._doc_index()}
        if doc_id not in idx:
            return {"error": "NOT_AVAILABLE_AT_CUTOFF_OR_UNKNOWN", "doc_id": doc_id}
        text = _strip_html(Path(idx[doc_id]["path"]).read_text(errors="replace"))
        offset = max(0, int(offset))
        chunk = text[offset: offset + MAX_DOC_CHARS]
        self.seen_ids.add(doc_id)
        res = {"doc_id": doc_id, "available_at": idx[doc_id]["available_at"],
               "content_hash": "sha256:" + hashlib.sha256(text.encode()).hexdigest(),
               "offset": offset, "total_chars": len(text), "text": chunk,
               "next_offset": offset + len(chunk) if offset + len(chunk) < len(text) else None}
        if INJECTION_RE.search(chunk):
            res["flag"] = "INJECTION_SUSPECT"
        return res

    def search_documents(self, query: str, limit: int = 8) -> dict:
        terms = [t.lower() for t in re.findall(r"\w+", query) if len(t) > 2]
        hits = []
        for r in self._doc_index():
            text = _strip_html(Path(r["path"]).read_text(errors="replace"))
            low = text.lower()
            score = sum(low.count(t) for t in terms)
            if score == 0:
                continue
            pos = min((low.find(t) for t in terms if low.find(t) >= 0), default=0)
            hits.append((score, r["doc_id"], r["available_at"], text[max(0, pos - 300): pos + 700]))
        hits.sort(key=lambda h: (-h[0], h[1]))
        for h in hits[:limit]:
            self.seen_ids.add(h[1])
        return {"query": query, "results": [{"doc_id": h[1], "available_at": h[2], "score": h[0], "passage": h[3]}
                                             for h in hits[:limit]]}

    # ------------------------------------------------------------------ news (Finnhub)
    def search_news(self, query: str = "", limit: int = 25) -> dict:
        root = self.cfg.data_root / "finnhub" / "news"
        cut = self.cutoff.timestamp()
        arts, seen_head = [], set()
        for p in sorted(root.glob(f"{self.ticker}_*.json")):
            for a in json.loads(p.read_text()):
                av = news_available_at(a)
                if av is None or av >= cut:
                    continue  # post-cutoff (or undated) articles are never admitted
                a = {**a, "_available_at": av}
                key = (a.get("headline") or "").strip().lower()
                if key in seen_head:
                    continue  # one syndicated story = one evidence family (9.2)
                seen_head.add(key)
                arts.append(a)
        terms = [t.lower() for t in re.findall(r"\w+", query or "") if len(t) > 2]
        if terms:
            arts = [a for a in arts if any(t in ((a.get("headline") or "") + " " + (a.get("summary") or "")).lower()
                                           for t in terms)]
        arts.sort(key=lambda a: (-a["_available_at"], a.get("id", 0)))
        out = []
        for a in arts[:max(1, min(limit, 50))]:
            nid = f"news:{a.get('id')}"
            self.seen_ids.add(nid)
            item = {"news_id": nid, "available_at": datetime.fromtimestamp(a["_available_at"], timezone.utc).isoformat(),
                    "source": a.get("source"), "headline": a.get("headline"), "summary": (a.get("summary") or "")[:600]}
            if INJECTION_RE.search(item["headline"] + " " + item["summary"]):
                item["flag"] = "INJECTION_SUSPECT"
            out.append(item)
        return {"cutoff": self.cutoff.isoformat(), "n": len(out), "articles": out}

    # ------------------------------------------------------------------ prices
    def get_prices(self, ticker: str | None = None, sessions: int = 30) -> dict:
        tk = (ticker or self.ticker).upper()
        px = _prices(str(self.cfg.data_root))
        d = px[px["ticker"] == tk]
        if d.empty:
            return {"ticker": tk, "error": "NO_PRICE_DATA"}
        avail = [close_utc(x) <= self.cutoff for x in d["date"]]
        d = d[avail].tail(max(2, min(int(sessions), 260)))
        eid = f"prices:{tk}:{d['date'].iloc[0]}:{d['date'].iloc[-1]}" if len(d) else f"prices:{tk}:none"
        self.seen_ids.add(eid)
        return {"evidence_id": eid, "ticker": tk, "note": "daily closes visible at cutoff (unadjusted Close, Adj Close)",
                "rows": [{"date": r.date.isoformat(), "close": round(float(r.Close), 4),
                          "adj_close": round(float(r._4), 4), "volume": int(r.Volume)} for r in d.itertuples()]}

    # ------------------------------------------------------------------ past releases
    def past_releases(self, ticker: str | None = None, limit: int = 16) -> dict:
        tk = (ticker or self.ticker).upper()
        d = self.store.resolved_before(self.cutoff, tk).sort_values("release_date", ascending=False).head(limit)
        eid = f"moves:{tk}:{self.store.basis}"
        self.seen_ids.add(eid)
        return {"evidence_id": eid, "ticker": tk, "basis": self.store.basis,
                "note": "m = |close(N)/close(S) - 1|, decimal; only labels available at or before the cutoff",
                "releases": [{"release_date": r.release_date.isoformat(), "move_abs": round(float(r.move_abs), 6)}
                             for r in d.itertuples()]}

    def baseline_quantiles(self) -> dict:
        self.seen_ids.add(self.baseline_payload.get("evidence_id", "baseline"))
        return self.baseline_payload

    def implied_move(self) -> dict:
        self.seen_ids.add(self.im_payload.get("evidence_id", "im_f"))
        return self.im_payload

    # ------------------------------------------------------------------ dispatch
    def dispatch(self, name: str, args: dict) -> dict:
        fn = {"list_documents": self.list_documents, "get_document": self.get_document,
              "search_documents": self.search_documents, "search_news": self.search_news,
              "get_prices": self.get_prices, "past_releases": self.past_releases,
              "baseline_quantiles": self.baseline_quantiles, "implied_move": self.implied_move}.get(name)
        if fn is None and name in self.extra_tools:
            fn = self.extra_tools[name][1]
        if fn is None:
            return {"error": f"UNKNOWN_TOOL:{name}"}
        try:
            res = fn(**(args or {}))
        except TypeError as exc:
            res = {"error": f"BAD_ARGUMENTS:{exc}"}
        self.log.append({"tool": name, "args": args})
        return res


def _obj(props: dict, required: list[str]) -> dict:
    return {"type": "object", "properties": props, "required": required, "additionalProperties": False}


TOOL_SCHEMAS = [
    {"name": "list_documents", "description": "List the issuer's SEC 8-K filing documents (press releases, exhibits) available at the forecast cutoff, newest first.",
     "input_schema": _obj({"limit": {"type": "integer"}}, ["limit"])},
    {"name": "get_document", "description": "Read normalized text of one document by doc_id (paged by offset; 12,000 characters per page).",
     "input_schema": _obj({"doc_id": {"type": "string"}, "offset": {"type": "integer"}}, ["doc_id", "offset"])},
    {"name": "search_documents", "description": "Lexical search over the issuer's documents available at the cutoff; returns passages.",
     "input_schema": _obj({"query": {"type": "string"}, "limit": {"type": "integer"}}, ["query", "limit"])},
    {"name": "search_news", "description": "Company news published strictly before the cutoff (headline + summary). Empty query returns the latest.",
     "input_schema": _obj({"query": {"type": "string"}, "limit": {"type": "integer"}}, ["query", "limit"])},
    {"name": "get_prices", "description": "Daily closes visible at the cutoff for a ticker (default: the issuer; 'SPY' for the market).",
     "input_schema": _obj({"ticker": {"type": "string"}, "sessions": {"type": "integer"}}, ["ticker", "sessions"])},
    {"name": "past_releases", "description": "The issuer's (or another ticker's) prior earnings releases and their realized absolute reaction moves, only those resolved before the cutoff.",
     "input_schema": _obj({"ticker": {"type": "string"}, "limit": {"type": "integer"}}, ["ticker", "limit"])},
    {"name": "baseline_quantiles", "description": "The HIST_BASELINE quantile forecast for this event and its inputs.",
     "input_schema": _obj({}, [])},
    {"name": "implied_move", "description": "The option-implied move benchmark IM_f (straddle mid / spot) at the cutoff, or the reason it is missing.",
     "input_schema": _obj({}, [])},
]
for _t in TOOL_SCHEMAS:
    _t["strict"] = True
