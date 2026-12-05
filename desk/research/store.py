"""Point-in-time document store. The storage layer re-checks every query bound (spec 4.5).

The store is the only object that holds document rows. Every query takes a cutoff and returns only
source versions with available_at <= cutoff; `_check` re-verifies the bound on every result set and
raises CutoffViolation if anything later slipped through (defense in depth for Q07).
"""
from __future__ import annotations

import math
import re
from collections import Counter
from dataclasses import dataclass
from pathlib import Path

import pandas as pd

from .normalize import sha256_text


class CutoffViolation(AssertionError):
    """A result later than the cutoff reached a decision-side caller. Always a bug."""


_TOKEN = re.compile(r"[a-z0-9]+(?:\.[0-9]+)?")
PASSAGE_CHARS = 700
PASSAGE_STRIDE = 500


def tokenize(s: str) -> list[str]:
    return _TOKEN.findall(s.lower())


@dataclass(frozen=True)
class Passage:
    doc_id: str
    span_start: int
    span_end: int
    text: str


def to_utc(ts) -> pd.Timestamp:
    t = pd.Timestamp(ts)
    return t.tz_localize("UTC") if t.tzinfo is None else t.tz_convert("UTC")


class DocumentStore:
    def __init__(self, meta: pd.DataFrame, texts: pd.DataFrame):
        meta = meta.copy()
        meta["available_at"] = pd.to_datetime(meta["available_at"], utc=True)
        self._meta = meta.set_index("doc_id", drop=False)
        self._meta.index.name = None
        self._text = dict(zip(texts["doc_id"], texts["text"]))
        self._passages: dict[str, list[tuple[Passage, Counter, int]]] = {}

    @classmethod
    def load(cls, out_dir: Path) -> "DocumentStore":
        from .index import load_index
        return cls(*load_index(out_dir))

    # ---- bound enforcement -------------------------------------------------------------------
    @staticmethod
    def _check(rows: pd.DataFrame, cutoff: pd.Timestamp, strict: bool = False) -> pd.DataFrame:
        if len(rows):
            bad = rows["available_at"] >= cutoff if strict else rows["available_at"] > cutoff
            if bad.any():
                raise CutoffViolation(f"{int(bad.sum())} rows after cutoff {cutoff}")
        return rows

    def eligible(self, cutoff, issuer: str | None = None, kinds=None, strict: bool = False) -> pd.DataFrame:
        cutoff = to_utc(cutoff)
        m = self._meta
        mask = (m["available_at"] < cutoff) if strict else (m["available_at"] <= cutoff)
        if issuer is not None:
            mask &= m["issuer"] == issuer
        if kinds:
            mask &= m["kind"].isin(list(kinds))
        rows = m[mask].sort_values(["available_at", "doc_id"])
        return self._check(rows, cutoff, strict)

    def row(self, doc_id: str, cutoff) -> pd.Series | None:
        cutoff = to_utc(cutoff)
        if doc_id not in self._meta.index:
            return None
        r = self._meta.loc[doc_id]
        if r["available_at"] > cutoff:
            return None  # indistinguishable from "does not exist" for the caller
        return r

    def text(self, doc_id: str, cutoff) -> tuple[str, str] | None:
        """(normalized text, content_hash) after verifying the hash; None if unavailable."""
        r = self.row(doc_id, cutoff)
        if r is None:
            return None
        t = self._text.get(doc_id)
        if t is None or sha256_text(t) != r["content_hash"]:
            return None
        return t, r["content_hash"]

    # ---- lexical search (BM25 over passages of eligible documents only) ---------------------
    def _doc_passages(self, doc_id: str):
        if doc_id not in self._passages:
            t = self._text.get(doc_id, "")
            out = []
            start = 0
            while start < max(len(t), 1):
                end = min(len(t), start + PASSAGE_CHARS)
                p = Passage(doc_id, start, end, t[start:end])
                toks = tokenize(p.text)
                out.append((p, Counter(toks), len(toks)))
                if end >= len(t):
                    break
                start += PASSAGE_STRIDE
            self._passages[doc_id] = out
        return self._passages[doc_id]

    def search(self, query: str, cutoff, issuer=None, kinds=None, top_k: int = 8, strict: bool = False,
               k1: float = 1.2, b: float = 0.75) -> list[tuple[Passage, float]]:
        rows = self.eligible(cutoff, issuer, kinds, strict)  # mandatory availability pre-filter
        q = list(dict.fromkeys(tokenize(query)))
        if not q or rows.empty:
            return []
        corpus = [x for d in rows["doc_id"] for x in self._doc_passages(d)]
        n = len(corpus)
        avgdl = sum(x[2] for x in corpus) / max(n, 1) or 1.0
        df = {t: sum(1 for x in corpus if t in x[1]) for t in q}
        scored = []
        for p, tf, dl in corpus:
            s = 0.0
            for t in q:
                f = tf.get(t, 0)
                if not f:
                    continue
                idf = math.log(1 + (n - df[t] + 0.5) / (df[t] + 0.5))
                s += idf * f * (k1 + 1) / (f + k1 * (1 - b + b * dl / avgdl))
            if s > 0:
                scored.append((p, s))
        scored.sort(key=lambda x: (-x[1], x[0].doc_id, x[0].span_start))
        return scored[:top_k]
