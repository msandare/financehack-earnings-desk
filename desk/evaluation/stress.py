"""Stress set (section 18.9): re-run the full account ledgers per variant on the same events.

Every variant is logged (stress/stress_log.jsonl), including those not shown. Variants the replay cannot express
from the sealed plans (INFERRED rows, 0.25 spread filter) are recorded as "requires decision-provider rerun".
"""
from __future__ import annotations

import json
import logging
import re
from collections.abc import Sequence
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path

from desk.contracts.canonical import canonical_json, to_jsonable
from desk.contracts.enums import TimingClass
from desk.contracts.env import RUN_FILES
from desk.contracts.types import OpportunityPlan
from desk.evaluation.rundir import read_run, to_int

log = logging.getLogger("desk.evaluation.stress")
REQUIRES_RERUN = "requires decision-provider rerun"


@dataclass(frozen=True)
class _VariantSpec:   # same fields as desk.execution.engine.StressVariant (used only if A8 is absent)
    fill_delay_frames: int = 0
    half_spread_widen: Decimal = Decimal(0)
    fee_multiplier: Decimal = Decimal(1)
    exclude_event_ids: tuple[str, ...] = ()
    exclude_issuers: tuple[str, ...] = ()
    research_cost_multiplier: Decimal = Decimal(1)
    name: str = "base"


def _variant_cls():
    try:
        from desk.execution.engine import StressVariant  # lazy: A8 owns the replay engine
        return StressVariant
    except ImportError:
        return _VariantSpec


def largest_winners(run_dir: str | Path) -> dict[str, str]:
    """Largest winning event (max realized P&L > 0) per account from decisions.csv."""
    best: dict[str, tuple[int, str]] = {}
    for r in read_run(run_dir).decisions:
        pnl = to_int(r.get("realized_pnl_cents"))
        if pnl <= 0:
            continue
        a, e = r.get("account_id"), r.get("event_id") or ""
        if a not in best or (pnl, e) > best[a]:
            best[a] = (pnl, e)
    return {a: e for a, (_, e) in sorted(best.items())}


def default_variants(plans: Sequence[OpportunityPlan], *, largest_winners: dict[str, str] | None = None) -> list:
    """18.9 variants runnable by the replay engine on the sealed plans."""
    SV = _variant_cls()
    out = [
        SV(fill_delay_frames=1, name="fill_delay_1"),
        SV(fill_delay_frames=2, name="fill_delay_2"),
        SV(half_spread_widen=Decimal("0.25"), name="spread_widen_25"),
        SV(half_spread_widen=Decimal("0.50"), name="spread_widen_50"),
        SV(fee_multiplier=Decimal(2), name="fees_x2"),
    ]
    for eid in sorted(set((largest_winners or {}).values())):
        out.append(SV(exclude_event_ids=(eid,), name=f"largest_winner_removed:{eid}"))
    for iss in sorted({p.issuer for p in plans}):
        out.append(SV(exclude_issuers=(iss,), name=f"leave_out_issuer:{iss}"))
    out.append(SV(research_cost_multiplier=Decimal(2), name="research_cost_x2"))
    return out


def unrunnable_variants(plans: Sequence[OpportunityPlan], cfg) -> list[dict]:
    inferred = sum(1 for p in plans if p.snapshot is not None
                   and TimingClass(p.snapshot.timing_class) == TimingClass.INFERRED)
    funded = Decimal(str(cfg.get("selection.funded_max_spread", "0.08")))
    wide = sum(1 for p in plans if p.s0 is not None and funded < p.s0 <= Decimal("0.25"))
    return [
        {"name": "timing_add_inferred", "status": REQUIRES_RERUN,
         "detail": f"plans carry {inferred} INFERRED-timing opportunities; adding INFERRED rows needs A5 plans"},
        {"name": "spread_filter_0.25", "status": REQUIRES_RERUN,
         "detail": f"{wide} plans have {funded} < s0 <= 0.25; funded decisions for them need A5 plans"},
    ]


def _safe(name: str) -> str:
    return re.sub(r"[^A-Za-z0-9_.-]+", "_", name)


def run_stress(plans: Sequence[OpportunityPlan], quotes, cfg, run_dir: str | Path, *, labels=(), forecasts=(),
               events=(), variants: list | None = None) -> dict:
    """Run every variant through run_replay, write stress/<variant>/ outputs and stress.json beside the base."""
    from desk.evaluation.scorecard import verdict_inputs
    from desk.execution.engine import run_replay  # lazy: A8
    from desk.execution.outputs import write_replay_outputs

    run_dir = Path(run_dir)
    rd = read_run(run_dir)
    base_id, mode = rd.run_id, rd.mode
    variants = variants if variants is not None else default_variants(plans,
                                                                     largest_winners=largest_winners(run_dir))
    sdir = run_dir / "stress"
    sdir.mkdir(parents=True, exist_ok=True)
    log_path = sdir / "stress_log.jsonl"
    kw = {"labels": list(labels), "forecasts": list(forecasts), "events": list(events)}
    doc = {"run_id": base_id, "base": {"name": "base", "status": "RUN",
                                       "verdict_inputs": verdict_inputs(run_dir, cfg, **kw)}, "variants": []}
    with open(log_path, "a", encoding="utf-8") as lg:
        for v in variants:
            name = getattr(v, "name", "variant")
            entry = {"name": name, "spec": to_jsonable({k: getattr(v, k) for k in (
                "fill_delay_frames", "half_spread_widen", "fee_multiplier", "exclude_event_ids", "exclude_issuers",
                "research_cost_multiplier") if hasattr(v, k)})}
            try:
                res = run_replay(list(plans), quotes, cfg, run_id=f"{base_id}-stress-{_safe(name)}", mode=mode,
                                 stress=v)
                vdir = sdir / _safe(name)
                write_replay_outputs(res, vdir)
                entry.update(status="RUN", run_dir=str(vdir), journal_hash=getattr(res, "journal_hash", None),
                             verdict_inputs=verdict_inputs(vdir, cfg, **kw))
            except Exception as exc:  # every variant is logged, including failures
                entry.update(status="FAILED", error=f"{type(exc).__name__}: {exc}")
            log.info("stress variant %s: %s", name, entry["status"])
            lg.write(canonical_json({"name": name, "status": entry["status"], "error": entry.get("error")}) + "\n")
            doc["variants"].append(entry)
        for u in unrunnable_variants(plans, cfg):
            log.info("stress variant %s: %s", u["name"], u["status"])
            lg.write(canonical_json(u) + "\n")
            doc["variants"].append(u)
    doc = to_jsonable(doc)
    (run_dir / RUN_FILES["stress"]).write_text(json.dumps(doc, indent=1, sort_keys=True) + "\n", encoding="utf-8")
    return doc
