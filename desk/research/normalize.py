"""HTML -> normalized text and hashing.

Normalized text is the coordinate system for claim offsets (spec 9.2): offsets in a claim refer to
the string returned by `normalize_html` for the raw bytes whose sha256 is `original_hash`, and the
claim carries `content_hash = sha256(normalized text)`.
"""
from __future__ import annotations

import hashlib
import re
import unicodedata
import warnings

NORMALIZER_VERSION = "norm-v1"

_WS = re.compile(r"\s+")
_TRANSLATE = str.maketrans({
    "\u00a0": " ", "\u2009": " ", "\u202f": " ", "\u2007": " ",
    "\u2018": "'", "\u2019": "'", "\u201c": '"', "\u201d": '"',
    "\u2013": "-", "\u2014": "-", "\u2212": "-", "\u200b": "",
})


def sha256_bytes(b: bytes) -> str:
    return "sha256:" + hashlib.sha256(b).hexdigest()


def sha256_text(s: str) -> str:
    return sha256_bytes(s.encode("utf-8"))


def normalize_text(s: str) -> str:
    """Deterministic plain-text normalization: NFKC, ASCII punctuation, single spaces."""
    s = unicodedata.normalize("NFKC", s).translate(_TRANSLATE)
    return _WS.sub(" ", s).strip()


def normalize_html(raw: bytes | str) -> str:
    # bs4 + lxml are needed only to (re)build the document index offline on the data machine; they
    # are not CI dependencies, so import lazily. The stored index keeps its hashes either way.
    from bs4 import BeautifulSoup, XMLParsedAsHTMLWarning
    warnings.filterwarnings("ignore", category=XMLParsedAsHTMLWarning)
    if isinstance(raw, bytes):
        raw = raw.decode("utf-8", errors="replace")
    soup = BeautifulSoup(raw, "lxml")
    for t in soup(["script", "style", "head"]):
        t.decompose()
    # Block-level tags become separators so table cells do not glue together.
    return normalize_text(soup.get_text(" "))
