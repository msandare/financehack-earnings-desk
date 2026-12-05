"""Fixtures for A3 research tests: an in-memory document store built from synthetic, clearly-labeled docs."""
from __future__ import annotations

import sys
from pathlib import Path

import pandas as pd
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from desk.research.index import DOC_COLUMNS, _headline_family  # noqa: E402
from desk.research.normalize import normalize_text, sha256_text  # noqa: E402
from desk.research.store import DocumentStore  # noqa: E402

TXN_Q3 = ("SYNTHETIC FIXTURE. TI reports Q3 2025 financial results. DALLAS (Oct. 21, 2025) Texas Instruments "
          "Incorporated (TI) today reported third quarter revenue of $4.74 billion. \"TI's fourth quarter outlook is "
          "for revenue in the range of $4.22 billion to $4.58 billion and earnings per share between $1.13 and $1.39.\"")
ADI_Q4 = ("SYNTHETIC FIXTURE. Analog Devices Reports Fourth Quarter and Fiscal 2025 Financial Results. WILMINGTON, Mass., "
          "Nov. 25, 2025 Outlook for the First Quarter of Fiscal Year 2026 For the first quarter of fiscal 2026, we are "
          "forecasting revenue of $3.1 billion, +/- $100 million. At the midpoint of this revenue outlook...")
NXPI_Q3 = ("SYNTHETIC FIXTURE. NXP Semiconductors Reports Third Quarter 2025 Results EINDHOVEN, The Netherlands, October 27, "
           "2025 - NXP reported quarterly revenue of $3.17 billion. Guidance for the Fourth Quarter 2025: ($ millions, "
           "except Per Share data) (1) GAAP Reconciliation non-GAAP Low Mid High Low Mid High Total Revenue $3,200 $3,300 "
           "$3,400 $3,200 $3,300 $3,400 Q-Q 1% 4% 7%")
WMT_Q2 = ("SYNTHETIC FIXTURE. Walmart reports second quarter results. BENTONVILLE, Ark., August 21, 2025 - Looking ahead, "
          "the Company issues guidance for the third quarter with net sales expected to increase 3.75% to 4.75% and "
          "operating income to increase 3.0% to 6.0%.")
TGT_Q1 = ("SYNTHETIC FIXTURE. Target Corporation Reports First Quarter 2024 Earnings. MINNEAPOLIS, May 22, 2024 Guidance "
          "For the second quarter, the Company expects a 0 to 2 percent increase in its comparable sales, and GAAP and "
          "Adjusted EPS of $1.95 to $2.35.")
NO_GUIDE = ("SYNTHETIC FIXTURE. Target Corporation Reports Third Quarter 2025 Earnings. MINNEAPOLIS, November 19, 2025 "
            "Guidance For the fourth quarter of 2025, the Company is maintaining its expectation of a low-single digit "
            "decline in sales.")


def make_doc(doc_id, issuer, kind, available_at, text, **kw):
    text = normalize_text(text)
    row = {c: None for c in DOC_COLUMNS}
    row.update(doc_id=doc_id, issuer=issuer, kind=kind, available_at=pd.Timestamp(available_at, tz="UTC")
               if pd.Timestamp(available_at).tzinfo is None else pd.Timestamp(available_at),
               availability_basis="FIXTURE", timestamp_precision="second", source_url=f"fixture://{doc_id}",
               original_hash=sha256_text(text), content_hash=sha256_text(text), path=f"fixture://{doc_id}",
               title=text[:200], n_chars=len(text), family_id=sha256_text(text), normalizer_version="fixture")
    if kind == "news":
        row["family_id"] = _headline_family(text.split(" | ")[0])
    row.update(kw)
    return row, text


def build_store(docs, corrupt: set[str] = frozenset()) -> DocumentStore:
    rows, texts = [], []
    for d in docs:
        row, text = make_doc(*d) if isinstance(d, tuple) else make_doc(**d)
        rows.append(row)
        texts.append({"doc_id": row["doc_id"], "content_hash": row["content_hash"],
                      "text": text + (" TAMPERED" if row["doc_id"] in corrupt else "")})
    return DocumentStore(pd.DataFrame(rows, columns=DOC_COLUMNS), pd.DataFrame(texts))


@pytest.fixture
def txn_store():
    return build_store([
        ("src-txn-q3", "TXN", "earnings_release", "2025-10-21T20:05:00Z", TXN_Q3),
        ("news-1", "TXN", "news", "2025-10-15T12:00:00Z", "TI to report Q3 results on Oct 21 after the market close | preview"),
    ])
