"""DEMO text embedding and evidence indexing for Atlas Vector Search (A7, sections 22.3.1, 9.1).

THIS IS A DEMO EMBEDDING, NOT A LANGUAGE MODEL. ``embed_text`` is a deterministic, local "hashing trick" vector:
lower-cased word unigrams (weight 1.0) and adjacent-word bigrams (weight 0.5) are hashed with blake2b into
``dims`` signed buckets, then L2-normalized. It makes no network call, needs no key and gives the same vector
for the same text on every machine, so the evidence index can be filled and queried offline. Its similarity is
lexical overlap only (no synonyms, no semantics). The model name recorded on every chunk
(``EMBEDDING_MODEL`` + dims) says so; replace it with a real embedding model by writing chunks with a different
``embedding_model`` (chunk ids include the model, so both can coexist).

``index_documents`` chunks each document (about 800 characters, cut at whitespace, offsets into the normalized
text kept as span_start/span_end), embeds every chunk and writes it with ``evidence_index.put_chunk`` using the
document's own ``available_at`` and ``availability_basis`` (the point-in-time boundary of 22.3.1), then calls
``evidence_index.ensure_evidence_index``. ``load_documents`` reads EDGAR-style folders: ``*.htm``/``*.html``/
``*.txt`` files with a sibling ``_meta.json`` (``acceptance_datetime``, optional ``issuer``/``ticker``,
``accession``); the issuer otherwise comes from the parent folder name (``<dir>/<ISSUER>/<accession>/``).
"""
from __future__ import annotations

import hashlib
import html
import json
import math
import re
from collections.abc import Iterable, Sequence
from datetime import UTC, datetime
from itertools import pairwise
from pathlib import Path
from typing import Any

from desk.contracts.canonical import sha256_hex
from desk.state import evidence_index

DEFAULT_DIMS = 256
CHUNK_CHARS = 800
EMBEDDING_MODEL = "demo-hashed-bow-bigram-v1"   # + f"-d{dims}" on each chunk
EDGAR_BASIS = "RECONSTRUCTED_EDGAR_ACCEPTANCE"
DOC_SUFFIXES = (".htm", ".html", ".txt")
_WORD = re.compile(r"[a-z0-9]+(?:[.'][a-z0-9]+)*")
_BIGRAM_WEIGHT = 0.5

__all__ = ["CHUNK_CHARS", "DEFAULT_DIMS", "EMBEDDING_MODEL", "chunk_text", "embed_text", "embedding_model",
           "index_documents", "load_documents", "normalize_text"]


def embedding_model(dims: int = DEFAULT_DIMS) -> str:
    return f"{EMBEDDING_MODEL}-d{int(dims)}"


def _tokens(text: str) -> list[str]:
    return _WORD.findall((text or "").lower())


def _bucket(feature: str, dims: int) -> tuple[int, float]:
    h = int.from_bytes(hashlib.blake2b(feature.encode("utf-8"), digest_size=8).digest(), "big")
    return h % dims, (1.0 if (h >> 63) & 1 == 0 else -1.0)


def embed_text(text: str, dims: int = DEFAULT_DIMS) -> list[float]:
    """Deterministic demo embedding (see module docstring): hashed unigrams + bigrams, L2-normalized.

    Text without a single word gives the zero vector (callers skip such chunks).
    """
    dims = int(dims)
    if dims <= 0:
        raise ValueError("dims must be positive")
    vec = [0.0] * dims
    toks = _tokens(text)
    for t in toks:
        i, s = _bucket("u:" + t, dims)
        vec[i] += s
    for a, b in pairwise(toks):
        i, s = _bucket(f"b:{a} {b}", dims)
        vec[i] += s * _BIGRAM_WEIGHT
    norm = math.sqrt(sum(x * x for x in vec))
    return [x / norm for x in vec] if norm > 0 else vec


def chunk_text(text: str, size: int = CHUNK_CHARS) -> list[tuple[int, int, str]]:
    """(span_start, span_end, text[span_start:span_end]) chunks of at most `size` chars, cut at whitespace."""
    size = int(size)
    if size <= 0:
        raise ValueError("size must be positive")
    out: list[tuple[int, int, str]] = []
    n, i = len(text), 0
    while i < n:
        while i < n and text[i].isspace():
            i += 1
        if i >= n:
            break
        end = min(n, i + size)
        if end < n:
            cut = max(text.rfind(c, i + size // 2, end) for c in (" ", "\n", "\t"))
            if cut > i:
                end = cut
        piece = text[i:end]
        stripped = piece.rstrip()
        if stripped:
            out.append((i, i + len(stripped), stripped))
        i = end
    return out


_TAG = re.compile(r"<[^>]+>")
_DROP = re.compile(r"<(script|style|head)\b.*?</\1\s*>", re.IGNORECASE | re.DOTALL)
_BLOCK = re.compile(r"</?(p|div|br|tr|li|h[1-6]|table)\b[^>]*>", re.IGNORECASE)


def normalize_text(raw: str, *, is_html: bool) -> str:
    """HTML -> plain text (tags removed, entities unescaped), whitespace collapsed; plain text: whitespace only."""
    t = raw
    if is_html:
        t = _DROP.sub(" ", t)
        t = _BLOCK.sub("\n", t)
        t = html.unescape(_TAG.sub(" ", t))
    t = t.replace("\xa0", " ")
    lines = [re.sub(r"[ \t\r\f\v]+", " ", ln).strip() for ln in t.split("\n")]
    return "\n".join(ln for ln in lines if ln)


def _parse_available_at(v: Any) -> datetime:
    if isinstance(v, datetime):
        dt = v
    else:
        dt = datetime.fromisoformat(str(v).strip())
    if dt.tzinfo is None:
        raise ValueError(f"available_at {v!r} has no timezone; refusing to guess one (4.6)")
    return dt.astimezone(UTC)


def index_documents(db: Any, docs: Iterable[dict], *, dims: int = DEFAULT_DIMS, chunk_chars: int = CHUNK_CHARS,
                    collection: str = evidence_index.EVIDENCE_COLLECTION, ensure_index: bool = True) -> dict:
    """Chunk, embed and store `docs` in evidence_chunks; then ensure the `evidence_vs` vector index.

    Each doc: {text, issuer, available_at (tz-aware datetime or ISO string), availability_basis,
    source_version_id, content_hash (optional; sha256 of text)}. Idempotent: re-indexing writes nothing new.
    Returns counts plus index_status (PASS/WARN) and index_note; an index that cannot be created (for example on
    mongomock, or a cluster without Vector Search) is a WARN, the chunks stay usable by the lexical fallback.
    """
    model = embedding_model(dims)
    coll = db[collection]
    written = unchanged = chunks = n_docs = 0
    for d in docs:
        text = d["text"]
        avail = _parse_available_at(d["available_at"])
        chash = d.get("content_hash") or sha256_hex(text)
        n_docs += 1
        for start, end, piece in chunk_text(text, chunk_chars):
            vec = embed_text(piece, dims)
            if not any(vec):
                continue
            cid = evidence_index.chunk_id(d["source_version_id"], start, end, model)
            existed = coll.find_one({"_id": cid}, {"_id": 1}) is not None
            evidence_index.put_chunk(db, issuer=d["issuer"], source_version_id=d["source_version_id"],
                                     content_hash=chash, span_start=start, span_end=end, text=piece,
                                     available_at=avail, availability_basis=d["availability_basis"],
                                     embedding=vec, embedding_model=model, collection=collection, chunk_key=cid)
            chunks += 1
            unchanged += existed
            written += not existed
    status, note = "PASS", ""
    if ensure_index:
        try:
            name = evidence_index.ensure_evidence_index(db, int(dims), collection=collection)
            note = f"vector index {name} requested ({int(dims)} dims, filter fields " \
                   f"{', '.join(evidence_index.FILTER_FIELDS)})"
        except Exception as e:  # noqa: BLE001 - mongomock / no Vector Search: chunks still usable lexically
            status, note = "WARN", f"vector index not created ({type(e).__name__}); lexical fallback only"
    else:
        note = "index not requested"
    return {"documents": n_docs, "chunks": chunks, "written": written, "unchanged": unchanged,
            "embedding_model": model, "dims": int(dims), "index_status": status, "index_note": note}


def _find_meta(f: Path) -> Path | None:
    for cand in (f.with_name(f.stem + "_meta.json"), f.with_name(f.name + "_meta.json"),
                 f.with_name("_meta.json")):
        if cand.is_file():
            return cand
    return None


def load_documents(root: str | Path, *, issuer: str | None = None,
                   suffixes: Sequence[str] = DOC_SUFFIXES) -> tuple[list[dict], list[str]]:
    """Documents under `root` that have a sibling _meta.json with acceptance_datetime; plus skip notes."""
    base = Path(root)
    if not base.is_dir():
        raise FileNotFoundError(f"evidence directory {base} not found")
    docs: list[dict] = []
    problems: list[str] = []
    for f in sorted(p for p in base.rglob("*") if p.is_file() and p.suffix.lower() in suffixes):
        if "index-headers" in f.name:
            continue
        meta_p = _find_meta(f)
        rel = f.relative_to(base).as_posix()
        if meta_p is None:
            problems.append(f"{rel}: no sibling _meta.json")
            continue
        meta = json.loads(meta_p.read_text(encoding="utf-8"))
        when = meta.get("available_at") or meta.get("acceptance_datetime")
        if not when:
            problems.append(f"{rel}: _meta.json has no acceptance_datetime")
            continue
        try:
            avail = _parse_available_at(when)
        except ValueError as e:
            problems.append(f"{rel}: {e}")
            continue
        iss = issuer or meta.get("issuer") or meta.get("ticker") or (
            f.parent.parent.name if f.parent != base else None)
        if not iss:
            problems.append(f"{rel}: no issuer (set issuer/ticker in _meta.json or pass --issuer)")
            continue
        text = normalize_text(f.read_text(encoding="utf-8", errors="replace"),
                              is_html=f.suffix.lower() in (".htm", ".html"))
        if not text:
            problems.append(f"{rel}: no text")
            continue
        acc = meta.get("accession") or f.parent.name
        docs.append({"text": text, "issuer": str(iss).upper(), "available_at": avail,
                     "availability_basis": meta.get("availability_basis") or EDGAR_BASIS,
                     "source_version_id": f"edgar:{acc}:{f.name}", "content_hash": sha256_hex(text),
                     "path": rel})
    return docs, problems
