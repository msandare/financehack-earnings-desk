"""Integration checks against the real lake outputs (skipped when the lake is absent)."""
from decimal import Decimal

import pandas as pd
import pytest

from desk.research.claims import CLAIM_FIELDS, Claim, validate_claim
from desk.research.config import ResearchPaths
from desk.research.extract import extract_g1
from desk.research.run import research_cutoff
from desk.research.store import DocumentStore
from desk.research.tools import ResearchTools

P = ResearchPaths()
need_index = pytest.mark.skipif(not (P.out_dir / "documents.parquet").exists(), reason="lake index absent")
need_out = pytest.mark.skipif(not (P.out_dir / "features.parquet").exists(), reason="research outputs absent")


@pytest.fixture(scope="module")
def store():
    return DocumentStore.load(P.out_dir)


@need_index
def test_txn_q4_2026_guidance_matches_spec_example(store):
    t = ResearchTools(store, research_cutoff("2027-01-26"))
    f, claims = extract_g1(t, "TXN")
    assert f.status == "OBSERVED" and f.detail["period_label"] == "Q4 2026"
    assert (Decimal(f.detail["low"]), Decimal(f.detail["high"])) == (Decimal("5.80e9"), Decimal("6.30e9"))
    assert f.value == pytest.approx(0.5 / 6.05, abs=1e-6)


@need_index
def test_own_release_never_visible_at_t_r(store):
    # TXN releases AMC 2026-10-21 (accepted 16:04 ET); THROUGH t_r = 09:30 ET same day
    t = ResearchTools(store, research_cutoff("2026-10-21"))
    f, _ = extract_g1(t, "TXN")
    assert f.detail["period_label"] == "Q3 2026"


@need_out
def test_outputs_leak_audit_and_claims_validate(store):
    feats = pd.read_parquet(P.out_dir / "features.parquet")
    claims = pd.read_parquet(P.out_dir / "claims.parquet")
    calls = pd.read_parquet(P.out_dir / "tool_calls.parquet")
    cut = feats.set_index("job_id")["cutoff_utc"]
    # no tool call ever returned an item later than its cutoff
    mx = pd.to_datetime(calls["max_available_at"], utc=True)
    assert (mx.isna() | (mx <= pd.to_datetime(calls["cutoff"], utc=True))).all()
    # every claim is from a source available at its job cutoff
    assert (pd.to_datetime(claims["available_at"], utc=True) <= claims["job_id"].map(cut)).all()
    # every G1 value is backed by an OBSERVED claim that re-validates against the stored text
    g1 = feats[feats["G1_status"] == "OBSERVED"]
    by_id = claims.drop_duplicates("claim_id").set_index("claim_id")
    for _, r in g1.head(40).iterrows():
        c = by_id.loc[list(r["G1_evidence_ids"])[0]]
        assert c["status"] == "OBSERVED"
        got = store.text(c["source_version_id"], r["cutoff_utc"])
        cl = Claim(**{k: (None if (isinstance(v, float) and pd.isna(v)) else v) for k, v in c.items()
                      if k in CLAIM_FIELDS and k != "claim_id"})
        assert validate_claim(cl, got[0], got[1], check_injection=False).ok
    # COST is UNKNOWN by rule
    assert (feats.loc[feats["ticker"] == "COST", "G1_status"] == "UNKNOWN").all()
