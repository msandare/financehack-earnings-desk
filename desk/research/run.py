"""Research job runner: one job per (event, policy) at cutoff t_r = 09:30 ET on the policy's decision session.

Writes to $LAKE_ROOT/research/: documents.parquet, document_text.parquet, claims.parquet, features.parquet,
tool_calls.parquet, jobs.parquet, context_manifest_<partition>.json. Outputs are merged by event_id so
partition runs compose; rows are sorted for deterministic files.
"""
from __future__ import annotations

import hashlib
import json
import subprocess
import time as _time
import warnings
from dataclasses import asdict
from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import pandas as pd

from . import llm
from .claims import Claim, period_label
from .config import POLICY_SESSION_COLUMN, RESEARCH_START_ET, UNIVERSE, ResearchPaths
from .extract import (EXTRACTOR_ID, FeatureResult, extract_d1, extract_d2, extract_d3, extract_g1, extract_p1,
                      extract_t1, prior_regular_release)
from .index import NEWS_TIME_RULE_DOC, build_index, write_index
from .store import DocumentStore
from .tools import ResearchTools, ToolError
from .vetoes import VETO_EFFECT, research_vetoes

ET = ZoneInfo("America/New_York")
PARTITION_SETS = {
    "train": {"train", "dev"},
    "validation": {"validation"},
    "test": {"test"},
    "history": {"history"},
    "prospective": {"prospective"},
    "dev": {"dev"},
}
POLICY_SUPPORT_COL = {"THROUGH": "through_supported", "RUNUP": "runup_supported"}


def research_cutoff(session_date, start: str = RESEARCH_START_ET) -> pd.Timestamp:
    hh, mm = (int(x) for x in start.split(":"))
    d = pd.Timestamp(session_date).date()
    return pd.Timestamp(datetime(d.year, d.month, d.day, hh, mm, tzinfo=ET)).tz_convert("UTC")


def _git_commit() -> str | None:
    try:
        return subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=Path(__file__).parent,
                                       stderr=subprocess.DEVNULL, text=True).strip()
    except Exception:
        return None


def load_events(paths: ResearchPaths, partition: str) -> pd.DataFrame:
    if not paths.events.exists():
        raise FileNotFoundError(f"calendar not found: {paths.events}")
    ev = pd.read_parquet(paths.events)
    ev = ev[ev["ticker"].isin(UNIVERSE)]
    if "universe" in ev.columns:
        ev = ev[ev["universe"].fillna("six") == "six"]
    if partition != "all":
        ev = ev[ev["partition"].isin(PARTITION_SETS[partition])]
    return ev.sort_values(["release_date", "ticker"]).reset_index(drop=True)


def load_resolved_moves(paths: ResearchPaths) -> pd.DataFrame | None:
    """Past labels for past_releases; ResearchTools filters on each label's own available_at."""
    if not paths.resolved_moves.exists():
        return None
    m = pd.read_parquet(paths.resolved_moves, columns=["ticker", "release_date", "move_abs", "available_at"])
    return m[m["ticker"].isin(UNIVERSE)].reset_index(drop=True)


def _feature_hash(row: dict) -> str:
    keys = sorted(k for k in row if k not in ("job_id", "feature_hash", "elapsed_ms", "legacy_event_id"))
    return "sha256:" + hashlib.sha256(json.dumps({k: row[k] for k in keys}, default=str, sort_keys=True)
                                      .encode()).hexdigest()


def _claim_rows(claims: list[Claim], job_id: str, event_id: str, policy: str, feature: str) -> list[dict]:
    out = []
    for c in claims:
        d = c.model_dump()
        d["low"] = None if c.low is None else str(c.low)
        d["high"] = None if c.high is None else str(c.high)
        d.update(job_id=job_id, event_id=event_id, policy=policy, feature=feature)
        out.append(d)
    return out


def run_job(store: DocumentStore, ev: pd.Series, policy: str, moves: pd.DataFrame | None,
            use_llm: bool, cache_dir: Path) -> tuple[dict, list[dict], list[dict], dict]:
    session = ev[POLICY_SESSION_COLUMN[policy]]
    cutoff = research_cutoff(session)
    job_id = f"rj-{ev['event_id']}-{policy}"
    t_start = _time.perf_counter()
    tools = ResearchTools(store, cutoff, job_id=job_id, resolved_moves=moves)
    issuer = ev["ticker"]
    release_date = pd.Timestamp(ev["release_date"]).date()

    g1, g1_claims = extract_g1(tools, issuer, release_date)
    t1, t1_claims = extract_t1(tools, issuer, release_date, ev.get("planned_class"))
    prior_doc, _ = prior_regular_release(tools, issuer)
    prior_at = None if (prior_doc is None or isinstance(prior_doc, ToolError)) else prior_doc.available_at
    d1, d1_claims = extract_d1(tools, issuer, prior_at)
    d3, d3_claims = extract_d3(tools, issuer, prior_at)
    d2 = extract_d2(tools, issuer)
    p1 = extract_p1(tools, issuer)

    llm_rec = None
    llm_claims: list[Claim] = []
    g1_llm = None
    if use_llm and llm.enabled() and prior_doc is not None and not isinstance(prior_doc, ToolError) \
            and issuer != "COST":
        try:
            llm_claims, llm_rec = llm.extract_llm(
                prior_doc, cache_dir, g1.detail.get("expected_q"), g1.detail.get("expected_fy"),
                lambda q, fy: period_label(q, fy, issuer in ("WMT", "ADI")))
            from .extract import g1_value
            ok = [c for c in llm_claims if c.status == "OBSERVED"]
            g1_llm = round(g1_value(ok[0]), 6) if ok else None
        except Exception as e:  # provider failure never blocks the deterministic result
            llm_rec = {"model_id": llm.MODEL_ID, "error": f"{type(e).__name__}: {e}", "status": "SOURCE_UNAVAILABLE"}

    vetoes = research_vetoes(t1, [g1], str(release_date), ev.get("planned_class"))
    elapsed = round((_time.perf_counter() - t_start) * 1000, 1)
    evidence = sorted(set(g1.evidence_ids + t1.evidence_ids + d1.evidence_ids + d3.evidence_ids))
    supported = bool(ev.get(POLICY_SUPPORT_COL[policy], True))
    row = dict(
        event_id=ev["event_id"], ticker=issuer, release_date=str(release_date), partition=ev["partition"],
        policy=policy, decision_session=str(pd.Timestamp(session).date()), cutoff_utc=cutoff,
        policy_supported=supported, planned_class=ev.get("planned_class"), timing_class=ev.get("timing_class"),
        research_status="COMPLETE",
        G1=g1.value, G1_status=g1.status, G1_reason=g1.reason, G1_metric=g1.detail.get("metric"),
        G1_low=g1.detail.get("low"), G1_high=g1.detail.get("high"), G1_period=g1.detail.get("period_label"),
        G1_eps=g1.detail.get("g1_eps"), G1_source_doc=g1.detail.get("prior_release_doc"),
        G1_evidence_ids=list(g1.evidence_ids), G1_llm=g1_llm,
        P1=p1.value, P1_status=p1.status, P1_reason=p1.reason,
        D1=d1.value, D1_status=d1.status, D2=d2.value, D2_status=d2.status, D3=d3.value, D3_status=d3.status,
        D3_evidence_ids=list(d3.evidence_ids),
        T1_hint=t1.value, T1_status=t1.status, T1_prior4_classes=list(t1.detail.get("prior4_classes", [])),
        T1_prior4_consistent=bool(t1.detail.get("prior4_consistent")), T1_history_class=t1.detail.get("history_class"),
        T1_n_notices=len(t1.detail.get("notices", [])), T1_conflict=bool(t1.detail.get("conflict")),
        T1_third_party_conflict=bool(t1.detail.get("third_party_conflict")),
        veto_codes=list(vetoes), veto_effects=[VETO_EFFECT[v] for v in vetoes],
        evidence_ids=evidence, n_tool_calls=len(tools.log),
        max_available_at_seen=max((c.max_available_at for c in tools.log if c.max_available_at), default=None),
        job_id=job_id, extractor=EXTRACTOR_ID,
    )
    legacy = ev.get("legacy_event_id")
    if isinstance(legacy, str) and legacy:
        row["legacy_event_id"] = legacy   # informational join key; event_id itself is opaque
    row["feature_hash"] = _feature_hash(row)
    claims = (_claim_rows(g1_claims, job_id, ev["event_id"], policy, "G1")
              + _claim_rows(t1_claims, job_id, ev["event_id"], policy, "T1")
              + _claim_rows(d1_claims, job_id, ev["event_id"], policy, "D1")
              + _claim_rows(d3_claims, job_id, ev["event_id"], policy, "D3")
              + _claim_rows(llm_claims, job_id, ev["event_id"], policy, "G1_LLM"))
    calls = [dict(asdict(c), event_id=ev["event_id"], policy=policy) for c in tools.log]
    input_hashes = sorted({r["content_hash"] for r in claims})
    manifest = dict(
        job_id=job_id, event_id=ev["event_id"], issuer=issuer, policy=policy, cutoff=cutoff.isoformat(),
        unit=dict(issuer=issuer, period=g1.detail.get("period_label"), policy=policy, t_r=cutoff.isoformat()),
        source_ids=evidence, input_hashes=input_hashes, extractor=EXTRACTOR_ID,
        prompt_hash=llm.PROMPT_HASH if llm_rec else None, model_id=llm_rec.get("model_id") if llm_rec else None,
        llm=llm_rec, tool_timings_ms=[c["elapsed_ms"] for c in calls], n_tool_calls=len(calls),
        token_usage=(llm_rec or {}).get("usage"), cost_usd=0.0 if not llm_rec else None,
        cache_status=(llm_rec or {}).get("cache_status", "NONE"),
        rationale=f"G1 {g1.status} ({g1.reason}); T1 {t1.value}; vetoes {vetoes or 'none'}",
        cited_facts=[{"claim_id": r["claim_id"], "metric": r["metric"], "span": r["verbatim_span"][:300]}
                     for r in claims if r["status"] == "OBSERVED" and r["feature"] == "G1"],
        elapsed_ms=elapsed, feature_hash=row["feature_hash"],
    )
    return row, claims, calls, manifest


def _merge_write(df: pd.DataFrame, path: Path, event_ids: set, sort_cols: list[str]) -> pd.DataFrame:
    """Replace rows of ``event_ids`` (which include superseded legacy ids, see :func:`replaced_ids`)."""
    if path.exists():
        old = pd.read_parquet(path)
        old = old[~old["event_id"].isin(event_ids)]
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", FutureWarning)
            df = pd.concat([old, df], ignore_index=True) if len(df) else old
    if len(df):
        df = df.sort_values(sort_cols, kind="mergesort").reset_index(drop=True)
    df.to_parquet(path, index=False)
    return df


def replaced_ids(events: pd.DataFrame, paths: ResearchPaths) -> set:
    """Event ids whose old output rows a run replaces: the events' own ids plus any legacy ids they superseded
    (``legacy_event_id`` column of the calendar, or ``calendar/event_id_map.parquet``). Ids are opaque."""
    ids = set(events["event_id"])
    if "legacy_event_id" in events.columns:
        ids |= set(events["legacy_event_id"].dropna().astype(str))
    mp = paths.lake_root / "calendar" / "event_id_map.parquet"
    if mp.exists():
        m = pd.read_parquet(mp)
        if {"event_id", "legacy_event_id"} <= set(m.columns):
            ids |= set(m.loc[m["event_id"].isin(set(events["event_id"])), "legacy_event_id"].dropna().astype(str))
    return ids


def run(partition: str = "all", reindex: bool = False, use_llm: bool = True, paths: ResearchPaths | None = None,
        policies=("RUNUP", "THROUGH")) -> dict:
    paths = paths or ResearchPaths()
    out = paths.out_dir
    out.mkdir(parents=True, exist_ok=True)
    if reindex or not (out / "documents.parquet").exists():
        meta, texts = build_index(paths)
        write_index(meta, texts, out)
    store = DocumentStore.load(out)
    events = load_events(paths, partition)
    moves = load_resolved_moves(paths)
    rows, claims, calls, jobs = [], [], [], []
    for _, ev in events.iterrows():
        for pol in policies:
            r, c, t, m = run_job(store, ev, pol, moves, use_llm, paths.cache_dir)
            rows.append(r)
            claims += c
            calls += t
            jobs.append(m)
    ids = replaced_ids(events, paths)
    feats = _merge_write(pd.DataFrame(rows), out / "features.parquet", ids, ["release_date", "event_id", "policy"])
    cl = pd.DataFrame(claims)
    if cl.empty:
        cl = pd.DataFrame(columns=["event_id", "policy", "claim_id"])
    _merge_write(cl, out / "claims.parquet", ids, ["event_id", "policy", "feature", "claim_id"])
    _merge_write(pd.DataFrame(calls), out / "tool_calls.parquet", ids, ["event_id", "policy", "job_id"])
    jobs_df = pd.DataFrame([{**j, "llm": json.dumps(j["llm"], default=str), "unit": json.dumps(j["unit"]),
                             "token_usage": json.dumps(j["token_usage"], default=str),
                             "cited_facts": json.dumps(j["cited_facts"])} for j in jobs])
    _merge_write(jobs_df, out / "jobs.parquet", ids, ["event_id", "policy"])
    docs_hash = "sha256:" + hashlib.sha256(
        "".join(sorted(store._meta["content_hash"])).encode()).hexdigest()
    manifest = dict(
        kind="research_context_manifest", partition=partition,
        generated_at=datetime.now(timezone.utc).isoformat(), code_commit=_git_commit(),
        extractor=EXTRACTOR_ID, llm_enabled=bool(use_llm and llm.enabled()), model_id=llm.MODEL_ID if llm.enabled() else None,
        prompt_hash=llm.PROMPT_HASH, document_index_hash=docs_hash, n_documents=int(len(store._meta)),
        research_start_et=RESEARCH_START_ET, news_availability_rule=NEWS_TIME_RULE_DOC,
        availability_rules={"edgar": "available_at = EDGAR acceptance_datetime (RECONSTRUCTED; conservative)",
                            "documents": "available_at <= t_r", "news": "available_at < t_r (strict)",
                            "labels": "resolved move available_at (N close) <= t_r"}, policies=list(policies), n_events=int(len(events)), n_jobs=len(jobs),
        jobs=jobs,
    )
    (out / f"context_manifest_{partition}.json").write_text(json.dumps(manifest, default=str, indent=1, sort_keys=True))
    sub = feats[feats["event_id"].isin(set(events["event_id"]))]
    return summarize(sub)


def summarize(feats: pd.DataFrame) -> dict:
    th = feats[feats["policy"] == "THROUGH"]
    return dict(
        n_events=int(th["event_id"].nunique()), n_jobs=int(len(feats)),
        g1_observed_by_ticker=th[th["G1_status"] == "OBSERVED"].groupby("ticker").size().to_dict(),
        g1_status_counts=th["G1_status"].value_counts().to_dict(),
        vetoes=feats.explode("veto_codes")["veto_codes"].dropna().value_counts().to_dict(),
    )
