"""Research-arm vetoes (spec 9.6) and the narrow schedule refresh at t0 - 60 s (spec 3.6, Q28)."""
from __future__ import annotations

from datetime import date

import pandas as pd

from .claims import detect_injection
from .extract import FeatureResult
from .store import DocumentStore, to_utc
from .timing import DATELINE_RE, TIME_PHRASE_RE, classify_time_phrase

SCHEDULE_REVISED = "SCHEDULE_REVISED"
TIMING_UNRESOLVED = "TIMING_UNRESOLVED"
INJECTION_SUSPECT = "INJECTION_SUSPECT"

VETO_EFFECT = {
    SCHEDULE_REVISED: "BLOCK_ENTRY",       # filled positions keep their predeclared exit
    TIMING_UNRESOLVED: "BLOCK_ENTRY",
    INJECTION_SUSPECT: "DROP_FEATURE",     # entry allowed on challenger value
}
SCHEDULE_KINDS = ("advance_notice", "eight_k", "eight_k_exhibit")


def _notice_facts(text: str) -> tuple[str | None, str | None]:
    d = None
    m = DATELINE_RE.search(text, 200) or DATELINE_RE.search(text)
    # the stated *event* date is the last date mentioned with a results/call phrase; take the last date overall
    dates = list(DATELINE_RE.finditer(text))
    if dates:
        m = dates[-1]
        try:
            d = pd.Timestamp(f"{m.group(1)[:3]} {m.group(2)} {m.group(3)}").date().isoformat()
        except ValueError:
            d = None
    p = TIME_PHRASE_RE.search(text)
    return d, (classify_time_phrase(p.group(0)) if p else None)


def schedule_revised(notices: list[dict], planned_date: str | None = None, planned_class: str | None = None) -> bool:
    """notices: issuer notices sorted by available_at with keys stated_date, phrase_class.
    True if a later verified notice changes date or class relative to an earlier one (or to the plan)."""
    issuer_notices = [n for n in notices if n.get("basis", "ISSUER") == "ISSUER"]
    issuer_notices.sort(key=lambda n: str(n.get("available_at")))
    prev_date, prev_cls = planned_date, planned_class
    for n in issuer_notices:
        d, c = n.get("stated_date"), n.get("phrase_class")
        if prev_date and d and d != prev_date:
            return True
        if prev_cls in ("AMC", "BMO") and c in ("AMC", "BMO") and c != prev_cls:
            return True
        prev_date, prev_cls = d or prev_date, c or prev_cls
    return False


def research_vetoes(t1: FeatureResult, features: list[FeatureResult], planned_date: str | None = None,
                    planned_class: str | None = None) -> list[str]:
    codes = []
    if schedule_revised(t1.detail.get("notices", []), planned_date, planned_class):
        codes.append(SCHEDULE_REVISED)
    if t1.detail.get("conflict"):
        codes.append(TIMING_UNRESOLVED)
    if any(f.status == INJECTION_SUSPECT for f in features) or any(
            n.get("injection") and n.get("basis") == "ISSUER" for n in t1.detail.get("notices", [])):
        codes.append(INJECTION_SUSPECT)
    return codes


def schedule_refresh(store: DocumentStore, issuer: str, since, t0, planned_date: str,
                     planned_class: str | None) -> list[str]:
    """Narrow t0 - 60 s check (cutoff = t0): issuer schedule documents published after the planning
    notice. Reads only schedule documents and cannot change features. Returns ['SCHEDULE_REVISED'] or []."""
    rows = store.eligible(t0, issuer, list(SCHEDULE_KINDS))
    rows = rows[rows["available_at"] > to_utc(since)]
    notices = []
    for _, r in rows.iterrows():
        got = store.text(r["doc_id"], t0)
        if got is None:
            continue
        text = got[0]
        if not _schedule_like(text):
            continue
        d, c = _notice_facts(text)
        notices.append({"basis": "ISSUER", "available_at": r["available_at"], "stated_date": d, "phrase_class": c,
                        "injection": bool(detect_injection(text))})
    return [SCHEDULE_REVISED] if schedule_revised(notices, planned_date, planned_class) else []


def _schedule_like(text: str) -> bool:
    import re
    return bool(re.search(r"(postpone|reschedul|will (now )?(report|release|announce)|conference call)", text, re.I)) \
        and bool(re.search(r"results|earnings", text, re.I))
