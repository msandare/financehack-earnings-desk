"""Trading + forecast scorecards from one run directory (section 18). Writes scorecard.json, scorecard.md and
missingness.csv into the run directory.

ROI contract (18.5, 18.6): percent of C0, unannualized; trading ROI = 100 (ending bid-marked NAV - C0) / C0,
reported only when every mark is complete (otherwise flagged, with open cost basis); economic ROI subtracts the
account's external research cost once (research is billed to the RESEARCH account of each policy; inference cost of
agent forecasts is billed to AGENT_GATED). Accounts are never summed into one portfolio.
"""
from __future__ import annotations

import json
from collections import Counter, defaultdict
from collections.abc import Iterable
from decimal import ROUND_HALF_EVEN, Decimal
from pathlib import Path
from statistics import median

from desk.contracts.canonical import to_jsonable
from desk.contracts.enums import (
    Action,
    Arm,
    ForecastSource,
    ForecastStatus,
    Partition,
    Policy,
    PrimaryReason,
    TimingClass,
    Verdict,
)
from desk.contracts.env import RUN_FILES
from desk.contracts.money import package_return, usd_to_cents
from desk.contracts.types import Label, MoveForecast, OpportunityPlan, PlannedEvent
from desk.evaluation.bootstrap import cluster_bootstrap_ci
from desk.evaluation.forecast_card import forecast_scorecard, usable
from desk.evaluation.rundir import (
    RunData,
    account_parts,
    dec,
    read_run,
    s_or_none,
    to_bool,
    to_dt,
    to_int,
    tup,
    write_csv,
)
from desk.evaluation.seal import is_mismatch, verify_seal
from desk.evaluation.verdict import h5_verdict, sign_stable, trading_rule

Q10 = Decimal("1E-10")
HUNDRED = Decimal(100)
TRIM = Decimal("0.10")

# (policy, arm, comparator, hypothesis label). Point = chronological incremental economic ROI in pp.
COMPARISONS: tuple[tuple[str, str, str, str], ...] = (
    ("RUNUP", "ALWAYS_BUY", "CASH", "H2"),
    ("RUNUP", "PRICE_ONLY", "CASH", "H2 secondary"),
    ("THROUGH", "CHALLENGER", "PRICE_ONLY", "H3"),
    ("RUNUP", "CHALLENGER", "PRICE_ONLY", "H3 (run-up, secondary)"),
    ("RUNUP", "RESEARCH", "CHALLENGER", "Research diagnostic"),
    ("THROUGH", "RESEARCH", "CHALLENGER", "Research diagnostic"),
    ("THROUGH", "ALWAYS_BUY", "CASH", "Always-buy (through-release)"),
    ("THROUGH", "PRICE_ONLY", "CASH", "Price-only (through-release)"),
    ("THROUGH", "AGENT_GATED", "HIST_GATED", "H5 secondary"),
)

FUNNEL_REASON_STAGE = {
    PrimaryReason.NO_ADVANCE_SCHEDULE.value: "schedule_recovered",
    PrimaryReason.VETO_TIMING_UNRESOLVED.value: "timing",
    PrimaryReason.SESSION_UNSUPPORTED.value: "session_supported",
    PrimaryReason.NO_DEFINITION.value: "definitions_standard",
    PrimaryReason.NONSTANDARD_DELIVERABLE.value: "definitions_standard",
    PrimaryReason.NO_EXPIRY.value: "definitions_standard",
    PrimaryReason.NO_SPOT.value: "matched_t0_frame",
    PrimaryReason.NO_MATCHED_FRAME.value: "matched_t0_frame",
    PrimaryReason.EXCESS_SPREAD.value: "spread_ok",
    PrimaryReason.UNAFFORDABLE.value: "affordable",
    PrimaryReason.INSUFFICIENT_SUPPORT.value: "model_supported",
}
FUNNEL_STAGES = ("expected_releases", "schedule_recovered", "timing", "session_supported", "definitions_standard",
                 "matched_t0_frame", "spread_ok", "affordable", "model_supported")


def q10(x: Decimal | None) -> Decimal | None:
    return None if x is None else x.quantize(Q10, rounding=ROUND_HALF_EVEN)


def pct(num: Decimal | int, den: Decimal | int) -> Decimal | None:
    den = Decimal(den)
    return None if den == 0 else q10(HUNDRED * Decimal(num) / den)


def mean(xs: list[Decimal]) -> Decimal | None:
    return q10(sum(xs, Decimal(0)) / len(xs)) if xs else None


def trimmed_mean(pairs: list[tuple[Decimal, str]]) -> Decimal | None:
    """7.3 rule: sort ascending (ties by event_id), drop floor(0.10 n) from each tail (g = 0 for n < 10)."""
    if not pairs:
        return None
    s = sorted(pairs, key=lambda p: (p[0], p[1]))
    g = int(TRIM * len(s))
    kept = s[g:len(s) - g] if g else s
    return mean([v for v, _ in kept])


def _fill(v: object, reason: str) -> str:
    if v is None:
        return f"[unavailable: {reason}]"
    if isinstance(v, Decimal):
        return format(v.normalize(), "f") if v == v.to_integral_value() else format(v, "f").rstrip("0")
    return str(v)


# --------------------------------------------------------------------------- accounts

def _plan_map(plans: Iterable[OpportunityPlan]) -> dict[tuple[str, str], OpportunityPlan]:
    return {(p.event_id, Policy(p.policy).value): p for p in plans}


def _label_map(labels: Iterable[Label]) -> dict[tuple[str, str], Label]:
    return {(lab.event_id, Policy(lab.policy).value): lab for lab in labels}


def _forecast_cost(forecasts: Iterable[MoveForecast], event_ids: set[str]) -> Decimal:
    return sum((f.cost_usd for f in forecasts
                if ForecastSource(f.source) == ForecastSource.AGENT and f.event_id in event_ids), Decimal(0))


def account_metrics(rd: RunData, cfg, *, labels: Iterable[Label] = (), forecasts: Iterable[MoveForecast] = ()
                    ) -> dict[str, dict]:
    fee_side = cfg.mandate.fee_side_usd
    c0_default = usd_to_cents(cfg.mandate.starting_equity_usd)
    lmap = _label_map(labels)
    pmap = _plan_map(rd.plans)
    fcs = list(forecasts)
    erows_by = defaultdict(dict)
    for r in rd.event_rows:
        erows_by[r["account_id"]][(r.get("event_id"), r.get("policy"))] = r
    out: dict[str, dict] = {}
    for acct in rd.accounts():
        pol, arm = account_parts(acct)
        jr = [r for r in rd.journal if r.get("account_id") == acct]
        opens = [to_int(r.get("cash_delta_cents")) for r in jr if r.get("kind") == "OPEN_ACCOUNT"]
        c0 = sum(opens) if opens else c0_default
        cash = c0 + sum(to_int(r.get("cash_delta_cents")) for r in jr if r.get("kind") != "OPEN_ACCOUNT")
        pos: dict[str, dict] = {}
        for r in jr:
            k = r.get("position_key") or ""
            if r.get("kind") == "ENTRY_FILL":
                p = pos.setdefault(k, {"qty": 0, "exit": 0, "cost": 0, "issuer": r.get("issuer"), "open_ts": None,
                                       "close_ts": None})
                p["qty"] += to_int(r.get("quantity"))
                p["cost"] += -to_int(r.get("cash_delta_cents"))
                p["open_ts"] = p["open_ts"] or to_dt(r.get("ts"))
            elif r.get("kind") == "EXIT_FILL" and k in pos:
                pos[k]["exit"] += to_int(r.get("quantity"))
                pos[k]["close_ts"] = to_dt(r.get("ts"))
        open_cost = sum((p["cost"] * (p["qty"] - p["exit"])) // p["qty"] for p in pos.values()
                        if p["qty"] > p["exit"] and p["qty"] > 0)
        n_open_positions = sum(1 for p in pos.values() if p["qty"] > p["exit"])
        drows = [r for r in rd.decisions if r.get("account_id") == acct]
        nrows = sorted([r for r in rd.nav if r.get("account_id") == acct], key=lambda r: r.get("ts") or "")
        # 18.5: trading ROI uses the ENDING bid-marked NAV. A mark missing only at an intermediate grid point
        # (no lake quotes on another event's decision day) affects drawdown, not the ending NAV.
        incomplete_reasons = []
        intermediate_missing = sum(1 for r in nrows[:-1] if not to_bool(r.get("nav_complete"), True))
        if any(not to_bool(r.get("nav_complete"), True) for r in drows):
            incomplete_reasons.append("a decision row has nav_complete=false (position open without a bid)")
        if n_open_positions:
            if nrows and to_bool(nrows[-1].get("nav_complete"), True):
                nav_end = to_int(nrows[-1].get("nav_cents"))
            else:
                nav_end = cash
                incomplete_reasons.append("open position without a bid mark at the end of the window")
        else:
            nav_end = cash
        complete = not incomplete_reasons
        if arm == Arm.RESEARCH.value:
            ext_usd = sum((dec(r.get("research_cost_usd")) or Decimal(0) for r in drows), Decimal(0))
        elif arm == Arm.AGENT_GATED.value:
            ext_usd = _forecast_cost(fcs, {r.get("event_id") for r in drows})
        else:
            ext_usd = Decimal(0)
        trading_pnl = nav_end - c0
        troi_val = pct(trading_pnl, c0)
        ext_pct = q10(HUNDRED * usd_to_cents(ext_usd) / Decimal(c0)) if c0 else None
        troi = troi_val if complete else None
        eroi = q10(troi - ext_pct) if troi is not None and ext_pct is not None else None
        entry_cost_total = sum(p["cost"] for p in pos.values())
        realized = sum(to_int(r.get("realized_pnl_cents")) for r in drows)
        reasons = Counter(r.get("primary_reason") for r in drows)
        closed_rows = [r for r in drows if r.get("primary_reason") == PrimaryReason.FILLED_CLOSED.value]
        # per-package returns (7.2) for closed positions
        rp: list[tuple[Decimal, str]] = []
        for r in closed_rows:
            er = erows_by[acct].get((r.get("event_id"), r.get("policy")))
            v = dec(er.get("r_pkg")) if er else None
            if v is None:
                lab = lmap.get((r.get("event_id"), r.get("policy")))
                a = dec(r.get("entry_price"))
                if lab is not None and lab.b_exit is not None and a is not None:
                    v = package_return(lab.b_exit, a, fee_side)
            if v is not None:
                rp.append((q10(v), r.get("event_id") or ""))
        vals = [v for v, _ in rp]
        # pass quality: counterfactual r_pkg at A0 from labels, passes vs buys
        cf = {"PASS": [], "BUY": []}
        if arm != Arm.CASH.value:
            for r in drows:
                key = (r.get("event_id"), r.get("policy"))
                plan, lab = pmap.get(key), lmap.get(key)
                if plan is None or lab is None or lab.b_exit is None or plan.a0 is None or plan.legs is None:
                    continue
                act = r.get("action") if r.get("action") in cf else None
                if act:
                    cf[act].append(q10(package_return(lab.b_exit, plan.a0, fee_side)))
        # dollar P&L by issuer and largest event share
        by_issuer: dict[str, int] = defaultdict(int)
        by_event: dict[str, int] = defaultdict(int)
        for r in drows:
            by_issuer[r.get("issuer") or ""] += to_int(r.get("realized_pnl_cents"))
            by_event[r.get("event_id") or ""] += to_int(r.get("realized_pnl_cents"))
        largest = max(by_event.items(), key=lambda kv: (abs(kv[1]), kv[0]), default=None)
        # risk
        losses = [to_int(r.get("realized_pnl_cents")) for r in drows if s_or_none(r.get("entry_price"))]
        navs = [to_int(r.get("nav_cents")) for r in nrows]
        peak, mdd = None, 0
        for v in navs:
            peak = v if peak is None else max(peak, v)
            mdd = max(mdd, peak - v)
        held: dict[str, int] = defaultdict(int)
        maxc = 0
        for r in jr:
            k = r.get("position_key") or ""
            if r.get("kind") == "ENTRY_FILL":
                held[k] += to_int(r.get("quantity"))
            elif r.get("kind") == "EXIT_FILL":
                held[k] -= to_int(r.get("quantity"))
            maxc = max(maxc, sum(1 for v in held.values() if v > 0))
        last_ts = max((to_dt(r.get("ts")) for r in jr), default=None)
        cap_days = Decimal(0)
        for p in pos.values():
            end = p["close_ts"] if p["exit"] >= p["qty"] else last_ts
            if p["open_ts"] and end:
                cap_days += Decimal(p["cost"]) / 100 * Decimal((end - p["open_ts"]).total_seconds()) / 86400
        out[acct] = {
            "account_id": acct, "policy": pol, "arm": arm, "c0_cents": c0, "ending_nav_cents": nav_end,
            "cash_cents": cash, "nav_complete": complete, "incomplete_reasons": incomplete_reasons,
            "intermediate_marks_missing": intermediate_missing,
            "open_positions": n_open_positions, "open_cost_basis_cents": open_cost,
            "trading_pnl_cents": trading_pnl, "trading_roi_pct": troi,
            "trading_roi_pct_if_incomplete": None if complete else troi_val,
            "external_cost_usd": ext_usd, "economic_pnl_cents": trading_pnl - usd_to_cents(ext_usd),
            "economic_roi_pct": eroi,
            "return_on_committed_pct": pct(realized, entry_cost_total) if entry_cost_total else None,
            "rows": len(drows), "buys": sum(1 for r in drows if r.get("action") == Action.BUY.value),
            "passes": sum(1 for r in drows if r.get("action") == Action.PASS.value),
            "filled": sum(1 for r in drows if s_or_none(r.get("entry_price"))),
            "closed": len(closed_rows), "open": reasons.get(PrimaryReason.FILLED_OPEN.value, 0),
            "packages_traded": sum(p["qty"] for p in pos.values()),
            "reasons": dict(sorted((k or "", v) for k, v in reasons.items())),
            "realized_pnl_cents": realized,
            "per_package": {"n": len(vals), "mean": mean(vals),
                            "median": q10(median(sorted(vals))) if vals else None,
                            "trimmed_mean": trimmed_mean(rp),
                            "hit_rate": q10(Decimal(sum(1 for v in vals if v > 0)) / len(vals)) if vals else None},
            "pass_quality": {"passes_n": len(cf["PASS"]), "passes_mean_cf_r_pkg": mean(cf["PASS"]),
                             "buys_n": len(cf["BUY"]), "buys_mean_cf_r_pkg": mean(cf["BUY"]),
                             "basis": "counterfactual r_pkg at A0 with the label B_exit (7.2)"},
            "pnl_by_issuer_cents": dict(sorted(by_issuer.items())),
            "largest_event": None if largest is None else {
                "event_id": largest[0], "pnl_cents": largest[1],
                "share_of_total_pct": pct(largest[1], realized) if realized else None},
            "risk": {"worst_event_loss_cents": min(losses) if losses else None,
                     "max_drawdown_cents": mdd if navs else None,
                     "max_drawdown_pct_of_c0": pct(mdd, c0) if navs else None,
                     "drawdown_grid": "observed valuation grid: decision and exit frames only",
                     "max_concurrent_positions": maxc, "gross_premium_deployed_cents": entry_cost_total,
                     "capital_days_usd": q10(cap_days)},
        }
    return out


# --------------------------------------------------------------------------- paired comparisons

def _event_values(rd: RunData, acct: str, arm: str) -> tuple[dict[str, int], dict[str, str], str]:
    """Per-event 'one sized position if admitted' P&L net of the arm's external cost (cents)."""
    rows = [r for r in rd.event_rows if r.get("account_id") == acct]
    basis = "event_rows.csv"
    if not rows and not rd.event_rows:
        rows = [r for r in rd.decisions if r.get("account_id") == acct]
        basis = "decisions.csv (fallback: chronological, cash-constrained rows)"
    vals: dict[str, int] = defaultdict(int)
    clusters: dict[str, str] = {}
    for r in rows:
        eid = r.get("event_id") or ""
        pnl = to_int(r.get("pnl_cents") if "pnl_cents" in r else r.get("realized_pnl_cents"))
        cost = 0
        if arm == Arm.RESEARCH.value:
            cost = (to_int(r.get("research_cost_cents")) if "research_cost_cents" in r
                    else usd_to_cents(dec(r.get("research_cost_usd")) or Decimal(0)))
        vals[eid] += pnl - cost
        if s_or_none(r.get("release_date")):
            clusters[eid] = r["release_date"]
    return dict(vals), clusters, basis


def comparison_inputs(rd: RunData, cfg, accts: dict[str, dict], *, events: Iterable[PlannedEvent] = ()
                      ) -> dict[str, dict]:
    ev_rel = {e.event_id: str(e.release_date) for e in events}
    for p in rd.plans:
        ev_rel.setdefault(p.event_id, str(p.t0.date()))
    e = cfg.evaluation
    out = {}
    for pol, arm, comp, hyp in COMPARISONS:
        a_id, c_id = f"{pol}:{arm}", f"{pol}:{comp}"
        if a_id not in accts:
            continue
        a = accts[a_id]
        c = accts.get(c_id)
        if c is None and comp == Arm.CASH.value:
            c = {"economic_roi_pct": Decimal(0), "nav_complete": True, "closed": 0, "c0_cents": a["c0_cents"]}
        if c is None:
            continue
        point = (q10(a["economic_roi_pct"] - c["economic_roi_pct"])
                 if a["economic_roi_pct"] is not None and c["economic_roi_pct"] is not None else None)
        av, acl, basis = _event_values(rd, a_id, arm)
        cv, ccl, _ = _event_values(rd, c_id, comp)
        c0 = Decimal(a["c0_cents"])
        diffs = []
        for eid in sorted(set(av) | set(cv)):
            d = Decimal(av.get(eid, 0) - cv.get(eid, 0))
            diffs.append({"event_id": eid, "pp": HUNDRED * d / c0 if c0 else None,
                          "cluster": acl.get(eid) or ccl.get(eid) or ev_rel.get(eid, eid)})
        dpoint, lo, hi = cluster_bootstrap_ci(diffs, "pp", "cluster", e.resamples, e.seed, e.interval,
                                              statistic="sum")
        out[f"{pol}:{arm}-{comp}"] = {
            "hypothesis": hyp, "policy": pol, "arm": arm, "comparator": comp, "point_pp": point,
            "arm_economic_roi_pct": a["economic_roi_pct"], "comparator_economic_roi_pct": c["economic_roi_pct"],
            "complete": bool(a["nav_complete"] and c["nav_complete"]),
            "closed_arm": a["closed"], "closed_comparator": c["closed"],
            "diagnostic": {"sum_pp": dpoint, "lo": lo, "hi": hi, "interval": e.interval, "events": len(diffs),
                           "clusters": len({d["cluster"] for d in diffs}), "resamples": e.resamples,
                           "seed": e.seed, "basis": basis,
                           "note": "paired event-level diagnostic; not uncertainty of the chronological ROI"},
        }
    return out


def verdict_inputs(run_dir: str | Path, cfg, *, labels: Iterable[Label] = (),
                   forecasts: Iterable[MoveForecast] = (), events: Iterable[PlannedEvent] = ()) -> dict:
    """Per-comparison verdict inputs of one run directory (used for the base case and every stress variant)."""
    rd = read_run(run_dir)
    accts = account_metrics(rd, cfg, labels=labels, forecasts=forecasts)
    return {"comparisons": comparison_inputs(rd, cfg, accts, events=events),
            "accounts": {k: {"economic_roi_pct": v["economic_roi_pct"], "trading_roi_pct": v["trading_roi_pct"],
                             "closed": v["closed"], "nav_complete": v["nav_complete"]} for k, v in accts.items()}}


def _verdicts(comps: dict[str, dict], cfg, stress: dict | None) -> None:
    run_variants = [v for v in (stress or {}).get("variants", []) if v.get("status") == "RUN"]
    for key, c in comps.items():
        pts = []
        for v in run_variants:
            vc = (v.get("verdict_inputs") or {}).get("comparisons", {}).get(key)
            pts.append(dec(vc.get("point_pp")) if vc else None)
        stable = sign_stable(c["point_pp"], pts)
        c["stress"] = {"variants_run": len(run_variants), "sign_stable": stable,
                       "note": None if run_variants else "stress set not run: rules 4-5 cannot match"}
        verdict, rule, why = trading_rule(
            complete=c["complete"], closed_arm=c["closed_arm"], closed_comparator=c["closed_comparator"],
            point=c["point_pp"], lo=c["diagnostic"]["lo"], hi=c["diagnostic"]["hi"], delta=cfg.evaluation.delta_pp,
            arm_economic_roi=c["arm_economic_roi_pct"], sign_stable=stable, comparator=c["comparator"])
        c["verdict"], c["rule"], c["rule_reason"] = verdict.value, rule, why


# --------------------------------------------------------------------------- funnel

def _timing(plan: OpportunityPlan, ev: dict[str, PlannedEvent]) -> TimingClass:
    e = ev.get(plan.event_id)
    if e is not None:
        return TimingClass(e.timing_class)
    if plan.snapshot is not None:
        return TimingClass(plan.snapshot.timing_class)
    if "INFERRED_TIMING" in {str(f) for f in plan.flags}:
        return TimingClass.INFERRED
    return TimingClass.UNCONFIRMED


def primary_timing_classes(cfg=None) -> set[TimingClass]:
    raw = cfg.get("evaluation.primary_timing_classes") if cfg is not None else None
    return {TimingClass(x) for x in (raw or ["CONFIRMED"])}


def population_funnel(rd: RunData, events: Iterable[PlannedEvent] = (), cfg=None) -> dict:
    ev = {e.event_id: e for e in events}
    primary_set = primary_timing_classes(cfg)
    out = {}
    for pol in Policy:
        plans = [p for p in rd.plans if Policy(p.policy) == pol]
        drows = [r for r in rd.decisions if r.get("policy") == pol.value]
        if not plans and not drows:
            out[pol.value] = {"note": f"no {pol.value} opportunities planned in this run", "primary": None,
                              "sensitivity": None}
            continue
        run_parts = {str(p.partition) for p in plans}
        expected = sorted({p.event_id for p in plans} | {r.get("event_id") for r in drows}
                          | {e.event_id for e in ev.values() if str(e.partition) in run_parts})
        pmap = {p.event_id: p for p in plans}
        res = {}
        for name, allowed in (("primary", primary_set), ("confirmed_only", {TimingClass.CONFIRMED}),
                              ("sensitivity", {TimingClass.CONFIRMED, TimingClass.INFERRED})):
            alive = set(expected)
            stages = []
            prev = len(alive)
            for st in FUNNEL_STAGES:
                if st == "expected_releases":
                    stages.append({"stage": st, "count": len(alive), "denominator": None})
                    continue
                drop = set()
                for eid in alive:
                    p = pmap.get(eid)
                    if p is None:
                        if st == "schedule_recovered":
                            drop.add(eid)
                        continue
                    reason = str(p.eligibility_reason) if p.eligibility_reason else None
                    if st == "timing" and _timing(p, ev) not in allowed:
                        drop.add(eid)
                    elif reason and FUNNEL_REASON_STAGE.get(reason) == st:
                        drop.add(eid)
                alive -= drop
                label = st if st != "timing" else {
                    "primary": "timing_" + "_or_".join(sorted(c.value.lower() for c in primary_set)),
                    "confirmed_only": "timing_confirmed"}.get(name, "timing_confirmed_or_inferred")
                stages.append({"stage": label, "count": len(alive), "denominator": prev})
                prev = len(alive)
            per_acct = {}
            for r in drows:
                if r.get("event_id") not in alive:
                    continue
                a = per_acct.setdefault(r["account_id"], {"eligible": 0, "affordable": 0, "model_supported": 0,
                                                          "buy": 0, "pass": 0, "filled": 0, "closed": 0, "open": 0})
                a["eligible"] += 1
                rs = r.get("primary_reason")
                if rs != PrimaryReason.UNAFFORDABLE.value:
                    a["affordable"] += 1
                    if rs != PrimaryReason.INSUFFICIENT_SUPPORT.value:
                        a["model_supported"] += 1
                a["buy" if r.get("action") == Action.BUY.value else "pass"] += 1
                if s_or_none(r.get("entry_price")):
                    a["filled"] += 1
                a["closed"] += rs == PrimaryReason.FILLED_CLOSED.value
                a["open"] += rs == PrimaryReason.FILLED_OPEN.value
            res[name] = {"stages": stages, "counts": {s["stage"]: s["count"] for s in stages},
                         "accounts": dict(sorted(per_acct.items()))}
        res["eligibility_reasons"] = dict(Counter(str(p.eligibility_reason) for p in plans if p.eligibility_reason))
        out[pol.value] = res
    return out


# --------------------------------------------------------------------------- other sections

def research_section(rd: RunData, accts: dict[str, dict]) -> dict:
    out = {}
    dmap = {(r.get("account_id"), r.get("event_id")): r for r in rd.decisions}
    for pol in Policy:
        ra, ca = f"{pol.value}:RESEARCH", f"{pol.value}:CHALLENGER"
        if ra not in accts or ca not in accts:
            continue
        changed = []
        researched = 0
        cost = Decimal(0)
        for r in rd.decisions:
            if r.get("account_id") != ra:
                continue
            c = dmap.get((ca, r.get("event_id")))
            rc = dec(r.get("research_cost_usd")) or Decimal(0)
            cost += rc
            researched += rc > 0
            if c is None:
                continue
            if (r.get("action"), r.get("limit"), r.get("authorized_quantity")) != (
                    c.get("action"), c.get("limit"), c.get("authorized_quantity")):
                changed.append({"event_id": r.get("event_id"), "research_action": r.get("action"),
                                "challenger_action": c.get("action"), "research_reason": r.get("primary_reason"),
                                "flags": list(tup(r.get("flags"))),
                                "pnl_difference_cents": to_int(r.get("realized_pnl_cents"))
                                - to_int(c.get("realized_pnl_cents"))})
        pre_cost = accts[ra]["trading_pnl_cents"] - accts[ca]["trading_pnl_cents"]
        out[pol.value] = {
            "decisions_changed": len(changed), "changed": changed,
            "pnl_of_changed_cents": sum(c["pnl_difference_cents"] for c in changed),
            "research_cost_usd": cost, "researched_events": researched,
            "research_cost_per_event_usd": q10(cost / accts[ra]["rows"]) if accts[ra]["rows"] else None,
            "break_even_research_cost_usd": q10(Decimal(pre_cost) / 100 / researched) if researched else None,
            "note": None if changed else "research changed no decisions; see feature coverage and support counts",
        }
    ext = rd.extraction_eval
    if ext:
        cols = set(ext[0])
        out["claims"] = {"rows": len(ext), **{c: sum(1 for r in ext if to_bool(r.get(c))) for c in
                                              ("supported", "adjudicable", "wrong_period", "unresolved",
                                               "injection_suspect") if c in cols}}
    else:
        out["claims"] = {"note": "extraction_eval.csv absent: claim accuracy unavailable"}
    return out


def reliability(rd: RunData) -> dict:
    fills_ids = Counter(r.get("broker_event_id") for r in rd.fills if r.get("broker_event_id"))
    j_ids = Counter((r.get("account_id"), r.get("event_id")) for r in rd.journal if r.get("event_id"))
    dup = sum(n - 1 for n in fills_ids.values() if n > 1) + sum(n - 1 for n in j_ids.values() if n > 1)
    bal_diff, bal_n, inv = 0, 0, 0
    run: dict[str, list[int]] = {}
    for r in rd.journal:
        st = run.setdefault(r.get("account_id"), [0, 0])
        st[0] += to_int(r.get("cash_delta_cents"))
        st[1] += to_int(r.get("reserved_delta_cents"))
        ca, ra = s_or_none(r.get("cash_after_cents")), s_or_none(r.get("reserved_after_cents"))
        if ca is not None and (to_int(ca) != st[0] or (ra is not None and to_int(ra) != st[1])):
            bal_n += 1
            bal_diff += abs(to_int(ca) - st[0])
        if st[0] < 0 or st[0] - st[1] < 0:
            inv += 1
    pmap = _plan_map(rd.plans)
    leaks = 0
    for r in rd.decisions:
        p = pmap.get((r.get("event_id"), r.get("policy")))
        ef = to_dt(r.get("entry_frame"))
        if p is not None and ef is not None and ef <= p.t0:
            leaks += 1
    for p in rd.plans:
        if p.snapshot is not None and p.snapshot.t0 > p.t0:
            leaks += 1
    return {"duplicate_fills": dup, "balance_difference_rows": bal_n, "balance_difference_cents": bal_diff,
            "clock_leaks": leaks, "invariant_failures": inv,
            "failed_jobs": None, "retries": None, "recovery_time_s": None,
            "note": "failed jobs/retries/recovery are recorded by the coordinator, not in the run directory",
            "p0_acceptance": dup == 0 and bal_n == 0 and leaks == 0 and inv == 0}


def shadow_section(rd: RunData, forecasts: Iterable[MoveForecast]) -> dict:
    """Q25: shadow selection accounts reconcile (same events; AGENT_GATED skips abstained/invalid events)."""
    rows = defaultdict(list)
    for r in rd.decisions:
        if r.get("arm") in (Arm.ALWAYS_BUY_SHARED.value, Arm.HIST_GATED.value, Arm.AGENT_GATED.value):
            rows[r["arm"]].append(r)
    if not rows:
        return {"note": "no shadow selection accounts in this run"}
    agent = {}
    for f in sorted(forecasts, key=lambda f: (f.event_id, f.issued_at, f.forecast_id)):
        if ForecastSource(f.source) == ForecastSource.AGENT:
            agent.setdefault(f.event_id, f)
    out = {}
    sets = {}
    for arm in (Arm.ALWAYS_BUY_SHARED.value, Arm.HIST_GATED.value, Arm.AGENT_GATED.value):
        rs = rows.get(arm, [])
        sets[arm] = {r.get("event_id") for r in rs}
        out[arm] = {"events": len(sets[arm]), "buys": sum(1 for r in rs if r.get("action") == Action.BUY.value),
                    "passes": sum(1 for r in rs if r.get("action") == Action.PASS.value),
                    "closed": sum(1 for r in rs if r.get("primary_reason") == PrimaryReason.FILLED_CLOSED.value)}
    abstained = {eid for eid in sets[Arm.ALWAYS_BUY_SHARED.value] if not usable(agent.get(eid))}
    ag = rows.get(Arm.AGENT_GATED.value, [])
    skipped = {r.get("event_id") for r in ag if r.get("event_id") in abstained and r.get("action") == Action.PASS.value}
    bought_abstained = {r.get("event_id") for r in ag
                        if r.get("event_id") in abstained and r.get("action") == Action.BUY.value}
    out[Arm.AGENT_GATED.value]["skipped_abstained_or_invalid"] = len(skipped)
    out["agent_abstained_or_invalid_events"] = len(abstained)
    out["agent_abstentions"] = sum(1 for eid in abstained if agent.get(eid) is not None
                                   and ForecastStatus(agent[eid].status) == ForecastStatus.ABSTAIN)
    same = len({frozenset(s) for s in sets.values()}) == 1
    out["reconciles"] = bool(same and not bought_abstained and len(skipped) == len(abstained)
                             and all(out[a]["buys"] + out[a]["passes"] == out[a]["events"] for a in sets))
    return out


def exit_mae(rd: RunData, labels: Iterable[Label]) -> dict:
    """7.5 held-out MAE of V - B_exit (USD/share) for PRICE_ONLY, PREMIUM_ONLY, CHALLENGER from snapshots."""
    lmap = _label_map(labels)
    errs = defaultdict(list)
    for p in rd.plans:
        if p.snapshot is None or Partition(p.partition) == Partition.TRAIN:
            continue
        lab = lmap.get((p.event_id, Policy(p.policy).value))
        if lab is None or lab.b_exit is None:
            continue
        for arm in ("PRICE_ONLY", "PREMIUM_ONLY", "CHALLENGER"):
            v = dec((p.snapshot.forecasts or {}).get(arm))
            if v is not None:
                errs[arm].append(abs(v - lab.b_exit))
    res = {arm: {"n": len(errs[arm]), "mae_usd_per_share": mean(errs[arm])}
           for arm in ("PRICE_ONLY", "PREMIUM_ONLY", "CHALLENGER")}
    ch, pr = res["CHALLENGER"]["mae_usd_per_share"], res["PREMIUM_ONLY"]["mae_usd_per_share"]
    if ch is None:
        res["history_signal_credited"], res["note"] = False, "no held-out CHALLENGER predictions with labels"
    elif pr is None:
        res["history_signal_credited"], res["note"] = False, "PREMIUM_ONLY comparator unavailable: not credited"
    else:
        res["history_signal_credited"] = ch < pr
        res["note"] = None if ch < pr else "PREMIUM_ONLY matches CHALLENGER: history signal not credited"
    return res


def missingness_rows(rd: RunData, labels: list[Label], forecasts: list[MoveForecast]) -> list[dict]:
    c = Counter()
    for r in rd.decisions:
        c[("decision", r.get("partition") or "", r.get("policy") or "", r.get("primary_reason") or "")] += 1
    for p in rd.plans:
        if p.eligibility_reason:
            c[("opportunity", str(p.partition), str(p.policy), str(p.eligibility_reason))] += 1
    for lab in labels:
        for f in lab.flags:
            c[("label", str(lab.partition), str(lab.policy), str(f))] += 1
        if lab.y is None:
            c[("label", str(lab.partition), str(lab.policy), "Y_MISSING")] += 1
        if lab.m is None:
            c[("label", str(lab.partition), str(lab.policy), "M_MISSING")] += 1
    for f in forecasts:
        if ForecastStatus(f.status) != ForecastStatus.OK or not usable(f):
            st = ForecastStatus(f.status).value if ForecastStatus(f.status) != ForecastStatus.OK else "INVALID"
            c[("forecast", "", str(f.source), st)] += 1
    return [{"scope": k[0], "partition": k[1], "policy": k[2], "reason": k[3], "count": n}
            for k, n in sorted(c.items())]


# --------------------------------------------------------------------------- conclusion + markdown

def conclusion(rd: RunData, accts: dict, comps: dict, fc: dict, labels: list[Label], cfg,
               events: list[PlannedEvent]) -> str:
    run_parts = {str(p.partition) for p in rd.plans}
    events = [e for e in events if not run_parts or str(e.partition) in run_parts]
    ev_ids = {e.event_id for e in events} | {p.event_id for p in rd.plans}
    n_runup = sum(1 for p in rd.plans if Policy(p.policy) == Policy.RUNUP)
    n_through = sum(1 for p in rd.plans if Policy(p.policy) == Policy.THROUGH)
    evmap = {e.event_id: e for e in events}
    confirmed = None
    if ev_ids:
        tc = {}
        for p in rd.plans:
            tc.setdefault(p.event_id, _timing(p, evmap))
        for e in events:
            tc[e.event_id] = TimingClass(e.timing_class)
        confirmed = sum(1 for v in tc.values() if v == TimingClass.CONFIRMED)
        inferred = sum(1 for v in tc.values() if v == TimingClass.INFERRED)
    else:
        inferred = None
    priced = len({lab.event_id for lab in labels if lab.y is not None}) if labels else None

    def a(acct, field, why=None):
        v = accts.get(acct, {}).get(field)
        if acct not in accts:
            return _fill(None, f"no {acct} account in this run")
        return _fill(v, why or f"{acct} marks incomplete")
    h3 = comps.get("THROUGH:CHALLENGER-PRICE_ONLY")
    h3d = (h3 or {}).get("diagnostic", {})
    hist = fc.get("HIST_BASELINE", {})
    agent = fc.get("AGENT_deployable", {})
    le = accts.get("THROUGH:CHALLENGER", {}).get("largest_event")
    clusters = {r.get("release_date") for r in rd.event_rows if s_or_none(r.get("release_date"))}
    fee = cfg.mandate.fee_per_contract_side_usd
    quotes = ("OPRA consolidated minute quotes" if rd.mode != "FIXTURE"
              else "synthetic fixture minute quotes (FIXTURE mode: mechanics only)")
    return (
        f"Across {_fill(len(ev_ids) if ev_ids else None, 'no events or plans in this run')} expected releases "
        f"({n_runup} run-up and {n_through} through-release opportunities), "
        f"{_fill(confirmed, 'no timing evidence available')} had confirmed and "
        f"{_fill(inferred, 'no timing evidence available')} had inferred timing (primary timing classes: "
        f"{'+'.join(sorted(c.value for c in primary_timing_classes(cfg)))}) and {_fill(priced, 'no labels supplied to the evaluator')} had priced exits. "
        f"The price-only account traded {a('RUNUP:PRICE_ONLY', 'packages_traded')} packages (run-up) and "
        f"{a('THROUGH:PRICE_ONLY', 'packages_traded')} (through-release); the challenger traded "
        f"{a('RUNUP:CHALLENGER', 'packages_traded')} and {a('THROUGH:CHALLENGER', 'packages_traded')}. "
        f"Economic ROI was {a('RUNUP:PRICE_ONLY', 'economic_roi_pct')}% (run-up, price-only) and "
        f"{a('THROUGH:CHALLENGER', 'economic_roi_pct')}% (through-release, challenger), versus "
        f"{a('RUNUP:ALWAYS_BUY', 'economic_roi_pct')}% (run-up) and {a('THROUGH:ALWAYS_BUY', 'economic_roi_pct')}% "
        f"(through-release) for always-buy. The challenger's incremental ROI over price-only was "
        f"{_fill((h3 or {}).get('point_pp'), 'comparison unavailable or marks incomplete')} percentage points "
        f"({_fill(cfg.evaluation.interval * 100, 'n/a')}% interval "
        f"{_fill(h3d.get('lo'), 'no paired event rows')} to {_fill(h3d.get('hi'), 'no paired event rows')}): "
        f"verdict {_fill((h3 or {}).get('verdict'), 'comparison unavailable')}. Agent move forecasts scored a mean "
        f"WIS of {_fill(agent.get('mean_wis'), 'no scored agent forecasts')} versus "
        f"{_fill(hist.get('mean_wis'), 'no scored baseline forecasts')} for the historical baseline on "
        f"{fc.get('scored_events', 0)} events: verdict {fc.get('h4_verdict', 'INCONCLUSIVE')}. The largest single "
        f"event contributed {_fill((le or {}).get('share_of_total_pct'), 'no realized P&L in THROUGH:CHALLENGER')}% "
        f"of P&L. Results use {quotes}, full-spread fills, USD {fee:.2f} per contract per side, and "
        f"{_fill(len(clusters) if clusters else None, 'no event rows')} release dates as independent clusters."
    )


def _md(card: dict) -> str:
    L = [f"# Scorecard: {card['run_id']} ({card['mode']})", ""]
    if card["mode"] == "FIXTURE":
        L += ["**FIXTURE mode: synthetic data; mechanics only. Historical simulation language rules (19.5) apply.**",
              ""]
    L += [f"Seal: {card['seal']['status']}", "", "## Conclusion", "", card["conclusion"], "", "## Accounts", "",
          "| Account | Rows | Buys | Closed | Open | Trading ROI % | Economic ROI % | Complete | Open cost basis ¢ |",
          "|---|---|---|---|---|---|---|---|---|"]
    for k, a in card["accounts"].items():
        L.append(f"| {k} | {a['rows']} | {a['buys']} | {a['closed']} | {a['open']} | "
                 f"{_fill(a['trading_roi_pct'], 'incomplete')} | {_fill(a['economic_roi_pct'], 'incomplete')} | "
                 f"{a['nav_complete']} | {a['open_cost_basis_cents']} |")
    L += ["", "Accounts are never summed into one portfolio.", "", "## Hypotheses", "",
          "| ID | Comparison | Point (pp) | Diagnostic interval | Closed | Verdict |", "|---|---|---|---|---|---|"]
    for h in card["hypotheses"]:
        d = h.get("diagnostic") or {}
        L.append(f"| {h['id']} | {h['comparison']} | {_fill(h.get('point'), 'n/a')} | "
                 f"{_fill(d.get('lo'), 'n/a')} to {_fill(d.get('hi'), 'n/a')} | {h.get('closed', '')} | "
                 f"{h['verdict']} |")
    fc = card["forecast"]
    L += ["", "## Forecast scorecard", "", f"Scored events: {fc['scored_events']}", "",
          "| Source | n | Mean WIS | Median abs err Q0.50 | Cov 50 | Cov 80 |", "|---|---|---|---|---|---|"]
    for name in ("HIST_BASELINE", "AGENT_deployable", "AGENT_when_answered"):
        s = fc[name]
        L.append(f"| {name} | {s['n']} | {_fill(s['mean_wis'], 'none')} | {_fill(s['median_abs_error_q50'], 'none')} "
                 f"| {_fill(s['coverage_50'], 'none')} | {_fill(s['coverage_80'], 'none')} |")
    pd = fc["paired_deployable"]
    L += ["", f"Paired WIS difference (agent − baseline, deployable): {_fill(pd['mean_diff'], 'no paired events')} "
              f"[{_fill(pd['lo'], 'n/a')}, {_fill(pd['hi'], 'n/a')}] → {pd['verdict']}", "", "## Funnel", ""]
    for pol, f in card["funnel"].items():
        if not f.get("primary"):
            L.append(f"- {pol}: {f.get('note')}")
            continue
        L.append(f"- {pol} (primary, timing {'+'.join(card.get('primary_timing_classes', ['CONFIRMED']))}): " + " → ".join(
            f"{s['stage']} {s['count']}" + (f"/{s['denominator']}" if s["denominator"] is not None else "")
            for s in f["primary"]["stages"]))
    r = card["reliability"]
    L += ["", "## Reliability", "", f"duplicate fills {r['duplicate_fills']}, balance differences "
          f"{r['balance_difference_cents']}¢, clock leaks {r['clock_leaks']}, invariant failures "
          f"{r['invariant_failures']}", ""]
    return "\n".join(L) + "\n"


# --------------------------------------------------------------------------- entry point

def _load_stress(run_dir: Path, stress) -> dict | None:
    if isinstance(stress, dict):
        return stress
    p = Path(stress) if stress else run_dir / RUN_FILES["stress"]
    return json.loads(p.read_text(encoding="utf-8")) if p.exists() else None


def evaluate_run(run_dir: str | Path, cfg, *, labels: Iterable[Label] = (), forecasts: Iterable[MoveForecast] = (),
                 events: Iterable[PlannedEvent] = (), stress: dict | str | Path | None = None,
                 current_hashes: dict | None = None, seal_path: str | Path | None = None) -> dict:
    """Score one run directory; write scorecard.json, scorecard.md and missingness.csv; return the card.

    If `current_hashes` is given and differs from the run's seal, scoring is refused (RuntimeError, 18.2).
    """
    run_dir = Path(run_dir)
    labels, forecasts, events = list(labels), list(forecasts), list(events)
    seal_problems = verify_seal(run_dir, current_hashes or {}, seal_path=seal_path)
    if current_hashes is not None and is_mismatch(seal_problems):
        raise RuntimeError("refusing to score: sealed hashes differ: " + "; ".join(seal_problems))
    seal_status = ("UNSEALED (development data)" if any(p.startswith("NO_SEAL") for p in seal_problems)
                   else "SEALED_OK" if current_hashes is not None else "SEALED (hashes not checked)")
    rd = read_run(run_dir)
    st = _load_stress(run_dir, stress)
    accts = account_metrics(rd, cfg, labels=labels, forecasts=forecasts)
    comps = comparison_inputs(rd, cfg, accts, events=events)
    _verdicts(comps, cfg, st)
    fc = forecast_scorecard(forecasts, labels, cfg, events=events)
    shadow = shadow_section(rd, forecasts)
    mae = exit_mae(rd, labels)
    research = research_section(rd, accts)

    def hyp(hid, key, extra=None):
        c = comps.get(key)
        if c is None:
            return {"id": hid, "comparison": key, "point": None, "verdict": Verdict.INCONCLUSIVE.value,
                    "note": "accounts not present in this run", **(extra or {})}
        return {"id": hid, "comparison": key, "point": c["point_pp"], "diagnostic": c["diagnostic"],
                "closed": f"{c['closed_arm']}/{c['closed_comparator']}", "verdict": c["verdict"], "rule": c["rule"],
                "rule_reason": c["rule_reason"], **(extra or {})}
    h2_acct = accts.get("RUNUP:ALWAYS_BUY", {})
    ag, hg = accts.get("THROUGH:AGENT_GATED"), accts.get("THROUGH:HIST_GATED")
    pa = fc["paired_when_answered"]
    hypotheses = [
        hyp("H2", "RUNUP:ALWAYS_BUY-CASH", {"mean_per_package_return": (h2_acct.get("per_package") or {}).get("mean"),
                                            "secondary": comps.get("RUNUP:PRICE_ONLY-CASH", {}).get("point_pp")}),
        hyp("H3", "THROUGH:CHALLENGER-PRICE_ONLY", {"secondary_exit_mae": mae}),
        {"id": "H4", "comparison": "AGENT - HIST_BASELINE mean paired WIS (deployable)",
         "point": fc["paired_deployable"]["mean_diff"], "diagnostic": {"lo": fc["paired_deployable"]["lo"],
                                                                      "hi": fc["paired_deployable"]["hi"]},
         "closed": None, "verdict": fc["h4_verdict"], "n": fc["paired_deployable"]["n"]},
        {"id": "H5", "comparison": "promotion criteria 1-3 (8.5)", "point": None, "verdict": h5_verdict().value,
         "criteria": {
             "1_paired_wis_upper_below_zero_30_answered": bool(pa["hi"] is not None and pa["hi"] < 0
                                                               and pa["n"] >= 30),
             "2_direct_exit_bid_test": "not run: requires agent Q0.50/IM_f exit-bid model (not in run dir)",
             "3_agent_gated_roi_ge_hist_gated": (None if not ag or not hg or ag["economic_roi_pct"] is None
                                                 or hg["economic_roi_pct"] is None
                                                 else ag["economic_roi_pct"] >= hg["economic_roi_pct"]),
             "4_prospective_10_events": "cannot be met on Saturday"},
         "note": "NOT PROMOTED by construction on Saturday (8.5)"},
    ]
    for pol in ("RUNUP", "THROUGH"):
        k = f"{pol}:RESEARCH-CHALLENGER"
        if k in comps:
            hypotheses.append(hyp(f"Research diagnostic ({pol})", k,
                                  {"decisions_changed": research.get(pol, {}).get("decisions_changed")}))
    attribution = [
        {"component": "Deterministic ratio challenger", "comparison": "CHALLENGER minus PRICE_ONLY ROI; MAE vs "
         "PREMIUM_ONLY", "result": comps.get("THROUGH:CHALLENGER-PRICE_ONLY", {}).get("point_pp"),
         "verdict": comps.get("THROUGH:CHALLENGER-PRICE_ONLY", {}).get("verdict"),
         "history_signal_credited": mae["history_signal_credited"]},
        {"component": "Research agent: evidence and vetoes", "comparison": "RESEARCH decisions that differ from "
         "CHALLENGER", "result": {p: research.get(p, {}).get("changed") for p in ("RUNUP", "THROUGH")
                                  if p in research}},
        {"component": "Move-forecasting agent", "comparison": "paired WIS vs HIST_BASELINE (H4)",
         "result": fc["paired_deployable"]["mean_diff"], "verdict": fc["h4_verdict"]},
        {"component": "Research arm overall", "comparison": "RESEARCH minus CHALLENGER economic ROI",
         "result": {p: comps.get(f"{p}:RESEARCH-CHALLENGER", {}).get("point_pp") for p in ("RUNUP", "THROUGH")}},
        {"component": "Agent selection", "comparison": "AGENT_GATED minus HIST_GATED shadow ROI",
         "result": comps.get("THROUGH:AGENT_GATED-HIST_GATED", {}).get("point_pp")},
        {"component": "Agent forecast as a pricing input", "comparison": "direct held-out exit-bid MAE (8.5 #2)",
         "result": None, "note": "not satisfied by the shadow accounts; not run on Saturday"},
    ]
    card = {
        "run_id": rd.run_id, "mode": rd.mode, "config_hash": cfg.hash,
        "seal": {"status": seal_status, "problems": seal_problems},
        "evidence_level": "Engineering (FIXTURE: mechanics only)" if rd.mode == "FIXTURE"
        else "Forecast and trading evaluation (historical simulation)",
        "funnel": population_funnel(rd, events, cfg),
        "primary_timing_classes": sorted(c.value for c in primary_timing_classes(cfg)),
        "accounts": accts,
        "comparisons": comps,
        "hypotheses": hypotheses,
        "forecast": fc,
        "shadow": shadow,
        "research": research,
        "reliability": reliability(rd),
        "attribution": attribution,
        "stress": {"present": st is not None,
                   "base": {k: c["point_pp"] for k, c in comps.items()},
                   "variants": [{"name": v.get("name"), "status": v.get("status"), "error": v.get("error"),
                                 "points_pp": {k: c.get("point_pp") for k, c in
                                               ((v.get("verdict_inputs") or {}).get("comparisons") or {}).items()}}
                                for v in (st or {}).get("variants", [])]},
        "labels": {"n": len(labels), "priced_exits": sum(1 for lab in labels if lab.y is not None),
                   "missing_exit": sum(1 for lab in labels if "MISSING_EXIT" in {str(f) for f in lab.flags}),
                   "zero_leg": sum(1 for lab in labels if "LABEL_ZERO_LEG" in {str(f) for f in lab.flags})},
    }
    card["conclusion"] = conclusion(rd, accts, comps, fc, labels, cfg, events)
    card = to_jsonable(card)
    (run_dir / RUN_FILES["scorecard_json"]).write_text(json.dumps(card, indent=1, sort_keys=True,
                                                                  ensure_ascii=False) + "\n", encoding="utf-8")
    (run_dir / RUN_FILES["scorecard_md"]).write_text(_md(card), encoding="utf-8")
    write_csv(run_dir / RUN_FILES["missingness"], ["scope", "partition", "policy", "reason", "count"],
              missingness_rows(rd, labels, forecasts))
    return card
