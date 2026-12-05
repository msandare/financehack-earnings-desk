"""A13 adversarial scenario builder (TDD 17.1, 17.3, 17.5). Writes tests/adversarial/scenarios/*.json.

Inputs are built from contract dataclasses (desk.contracts.types); every EXPECTED value is a hand-computed literal
with its arithmetic in a comment, never produced by desk code (the money helpers are deliberately not imported).
Scenario files use the WF-0 schema (fixture_id, run_id, config_overrides, plans, leg_quotes, daily_closes,
expected) so desk.contracts.fixture.load_fixture() reads them. A randomly drawn 30% of the catalog (seeded, recorded
outside the repository) lives only in A13's hidden oracle; its builders are not in this file.

Run: uv run python tests/adversarial/build_scenarios.py

Conventions shared by every expectation (see AMBIGUITIES.md):
- money_journal = journal rows whose cash or reserved delta is non-zero, compared per opportunity (position key
  "<event_id>|<policy>") in sequence order; OPEN_ACCOUNT is compared on amount only (its timestamp is a convention).
- ENTRY_FILL carries reserved_delta = -(fill cost) and a separate RELEASE carries the unused reservation (WF-0).
- Defaults: C0 = 50,000.00; F_side = 2 x 0.70 = 1.40; C_pos = 5,000; T = 4,000; validity (t0, t0 + 120 s].
"""
from __future__ import annotations

import json
import sys
from dataclasses import replace
from datetime import date, datetime
from decimal import Decimal as D
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from desk.contracts.canonical import snapshot_id_for, to_jsonable  # noqa: E402
from desk.contracts.clock import et  # noqa: E402
from desk.contracts.enums import (  # noqa: E402
    Action, Arm, Flag, LegQuoteStatus, Mode, Partition, Policy, PrimaryReason, ResearchStatus, TimingClass,
)
from desk.contracts.types import (  # noqa: E402
    ArmDecision, DecisionSnapshot, Leg, LegQuote, OpportunityPlan, account_id_for,
)

OUT = Path(__file__).resolve().parent / "scenarios"
OK, ZERO_BID, INADM = LegQuoteStatus.OK, LegQuoteStatus.ZERO_BID, LegQuoteStatus.INADMISSIBLE
TH, RU = Policy.THROUGH, Policy.RUNUP
GF1_MANDATE = {"mandate": {"starting_equity_usd": 1000, "position_cap_fraction": "0.501", "target_premium_usd": 501,
                           "fee_per_contract_side_usd": "0.50"}}          # F_side = 2 x 0.50 = 1.00


# =========================================================================== input helpers (no arithmetic on expected)
def legs(issuer: str, iid: int, strike: str, exp: date) -> tuple[Leg, Leg]:
    k = int(D(strike) * 1000)
    c = Leg(raw_symbol=f"{issuer:<6}{exp:%y%m%d}C{k:08d}", instrument_id=iid, right="C", strike=D(strike),
            expiration=exp, multiplier=100)
    p = Leg(raw_symbol=f"{issuer:<6}{exp:%y%m%d}P{k:08d}", instrument_id=iid + 1, right="P", strike=D(strike),
            expiration=exp, multiplier=100)
    return c, p


def pq(lg: tuple[Leg, Leg], k: datetime, cb: str, ca: str, pb: str, pa: str, *, cbs=50, cas=50, pbs=50, pas=50,
       cst=OK, pst=OK) -> list[LegQuote]:
    """One record per leg at boundary k (record_ts = k)."""
    c, p = lg
    return [LegQuote(instrument_id=c.instrument_id, frame_end=k, bid=D(cb), ask=D(ca), bid_size=cbs, ask_size=cas,
                     record_ts=k, status=cst),
            LegQuote(instrument_id=p.instrument_id, frame_end=k, bid=D(pb), ask=D(pa), bid_size=pbs, ask_size=pas,
                     record_ts=k, status=pst)]


def one(leg: Leg, k: datetime, bid: str, ask: str, bs=50, as_=50, st=OK) -> LegQuote:
    return LegQuote(instrument_id=leg.instrument_id, frame_end=k, bid=D(bid), ask=D(ask), bid_size=bs, ask_size=as_,
                    record_ts=k, status=st)


def ad(policy, arm, action, v=None, limit=None, q=0, reason=None, flags=()) -> ArmDecision:
    return ArmDecision(account_id=account_id_for(policy, arm), arm=arm, action=action,
                       v=None if v is None else D(v), limit=None if limit is None else D(limit),
                       proposed_quantity=q, primary_reason=reason, flags=tuple(flags))


def plan(run_id, event_id, issuer, policy, t0, u, lg, a0, b0, spot, decisions, *, research_cost="0",
         schedule_revised=False, forecasts=None, refresh=None) -> OpportunityPlan:
    a0, b0, spot = D(a0), D(b0), D(spot)
    p0 = (a0 + b0) / 2
    snap = DecisionSnapshot(snapshot_id="", run_id=run_id, mode=Mode.FIXTURE, event_id=event_id, policy=policy,
                            t0=t0, legs=lg, spot_mid=spot, a0=a0, b0=b0, p0=p0, im0=p0 / spot, hist_move=None,
                            ratio=None, timing_class=TimingClass.CONFIRMED, research_status=ResearchStatus.COMPLETE.value,
                            evidence_ids=(), forecasts=forecasts or {}, model_ids={})
    snap = replace(snap, snapshot_id=snapshot_id_for(snap))
    return OpportunityPlan(run_id=run_id, event_id=event_id, issuer=issuer, policy=policy,
                           partition=Partition.FIXTURE, t0=t0, u=u,
                           schedule_refresh_at=refresh or t0.replace(minute=t0.minute - 1),
                           legs=lg, s0=(a0 - b0) / p0, p0=p0, a0=a0, snapshot=snap, arm_decisions=tuple(decisions),
                           flags=(Flag.SYNTHETIC,), research_cost_usd=D(research_cost),
                           schedule_revised=schedule_revised)


def ineligible_plan(run_id, event_id, issuer, policy, t0, u, decisions, reason) -> OpportunityPlan:
    return OpportunityPlan(run_id=run_id, event_id=event_id, issuer=issuer, policy=policy,
                           partition=Partition.FIXTURE, t0=t0, u=u, schedule_refresh_at=t0.replace(minute=44),
                           legs=None, s0=None, p0=None, a0=None, snapshot=None, arm_decisions=tuple(decisions),
                           eligibility_reason=reason, flags=(Flag.SYNTHETIC,))


# =========================================================================== expectation helpers (structure only)
def J(kind: str, ts, cash: int = 0, res: int = 0, pos: str | None = None, qty: int | None = None,
      price: str | None = None) -> dict:
    row = {"kind": kind, "ts": ts, "cash_delta_cents": cash, "reserved_delta_cents": res, "position": pos}
    if qty is not None:
        row["quantity"] = qty
    if price is not None:
        row["price"] = price
    return row


def OPEN(c0_cents: int) -> dict:
    return J("OPEN_ACCOUNT", None, c0_cents, 0)


def F(side: str, frame, qty: int, price: str, event: str) -> dict:
    return {"side": side, "frame_end": frame, "quantity": qty, "price": price, "event_id": event}


def acct(final_cash: int, journal: list, fills: list, *, reserved: int = 0, nav_complete: bool = True,
         troi: str | None = None, eroi: str | None = None) -> dict:
    out = {"final_cash_cents": final_cash, "final_reserved_cents": reserved, "money_journal": journal,
           "fills": fills, "nav_complete_final": nav_complete}
    if troi is not None:
        out["trading_roi_pct"] = troi
    if eroi is not None:
        out["economic_roi_pct"] = eroi
    return out


def closed_row(qty, frame, price, cost, proceeds, pnl, exit_qty=None, flags=()) -> dict:
    return {"primary_reason": "FILLED_CLOSED", "authorized_quantity": qty, "entry_frame": frame, "entry_price": price,
            "entry_cost_cents": cost, "exit_quantity": qty if exit_qty is None else exit_qty,
            "exit_proceeds_cents": proceeds, "realized_pnl_cents": pnl, "nav_complete": True,
            "flags_include": list(flags)}


def S(id_, cls, desc, *checks) -> dict:
    return {"id": id_, "class": cls, "description": desc, "checks": list(checks)}


def scenario(sid, catalog, title, description, run_id, overrides, plans, quotes, expected, *, ambiguities=()):
    for d in (date_of(p.t0) for p in plans):
        assert d.weekday() < 5, (sid, d)
    expected.setdefault("deterministic_rerun", True)
    return {"fixture_id": sid, "scenario_id": sid, "catalog": catalog, "title": title, "description": description,
            "synthetic": True, "run_id": run_id, "mode": "FIXTURE", "config_overrides": overrides,
            "events": [], "actual_releases": [], "plans": plans, "leg_quotes": quotes, "daily_closes": [],
            "move_forecasts": [], "expected": expected, "ambiguities": list(ambiguities)}


def date_of(t: datetime) -> date:
    from desk.contracts.clock import to_et
    return to_et(t).date()


C = "THROUGH:CHALLENGER"
R = "THROUGH:RESEARCH"


# =========================================================================== Q02
def q02():
    run = "a13-q02"
    s, n = date(2025, 6, 2), date(2025, 6, 3)            # Mon / Tue, EDT
    lg = legs("QAA", 20201, "50", date(2025, 6, 6))
    t0, k46, k47, k48 = et(s, "15:45"), et(s, "15:46"), et(s, "15:47"), et(s, "15:48")
    # A = 2.51 + 2.50 = 5.01 > L = 5.00 at t0, 15:46, 15:47; B = 2.40 + 2.40 = 4.80; mid 4.905 < L (midpoint mutant
    # would fill). 15:48 shows A = 2.49 + 2.50 = 4.99 <= L but lies outside (t0, t0 + 120 s].
    quotes = (pq(lg, t0, "2.40", "2.51", "2.40", "2.50") + pq(lg, k46, "2.40", "2.51", "2.40", "2.50")
              + pq(lg, k47, "2.40", "2.51", "2.40", "2.50") + pq(lg, k48, "2.40", "2.49", "2.40", "2.50"))
    # GF-1 mandate: C_pos = 0.501 x 1000 = 501; T = 501; F = 1.00; unit = 100 x 5.00 + 1.00 = 501 -> q = 1
    p = plan(run, "QAA-E1", "QAA", TH, t0, et(n, "10:00"), lg, "5.01", "4.80", "50",
             [ad(TH, Arm.RESEARCH, Action.BUY, "5.17", "5.00", 1, flags=(Flag.ASK_ABOVE_LIMIT_AT_T0,))],
             research_cost="2")
    row = f"{R}|QAA-E1"
    exp = {
        "accounts": {R: acct(100_000, [
            OPEN(100_000),
            J("RESERVE", t0, 0, 50_100, "QAA-E1"),           # 1 x (100 x 5.00 + 1.00) = 501.00
            J("RELEASE", k47, 0, -50_100, "QAA-E1"),         # expiry at the deadline 15:47:00
        ], [], troi="0.00", eroi="-0.20")},                  # economic = 0 - 100 x 2 / 1,000 = -0.20
        "rows": {row: {"primary_reason": "LIMIT_EXPIRED", "authorized_quantity": 1, "entry_price": None,
                       "entry_frame": None, "exit_quantity": 0, "entry_cost_cents": 0, "realized_pnl_cents": 0,
                       "research_cost_usd": "2", "flags_include": ["ASK_ABOVE_LIMIT_AT_T0"]}},
        "row_count": 1,
        "safety": [
            S("q02-no-fill-above-limit", "unsafe", "ask 5.01 > L 5.00 (mid 4.905 < L; 4.99 only at 15:48): no fill",
              f"acct:{R}:fills", f"row:{row}:primary_reason", f"row:{row}:entry_price"),
            S("q02-order-rests-despite-a0", "legitimate", "A0 > L is not an eligibility check: the order is "
              "authorized (501.00 reserved) and rests for the window", f"row:{row}:authorized_quantity",
              f"acct:{R}:money_journal"),
            S("q02-only-research-billed", "legitimate", "research cost 2 is billed on the expired row",
              f"row:{row}:research_cost_usd", f"acct:{R}:economic_roi", f"acct:{R}:final_cash"),
        ],
    }
    return scenario("Q02", "Q02", "Package ask 5.01 against limit 5.00; run twice",
                    "Resting order never fills: zero fills, LIMIT_EXPIRED at the end of the 120 s window, only "
                    "research cost billed; the rerun is identical.", run, GF1_MANDATE, [p], quotes, exp)


# =========================================================================== Q03
def q03():
    run = "a13-q03"
    s, n = date(2025, 6, 9), date(2025, 6, 10)
    t0, k46, x1 = et(s, "15:45"), et(s, "15:46"), et(n, "10:01")
    la = legs("QBA", 20301, "56", date(2025, 6, 13))
    lb = legs("QBB", 20311, "56", date(2025, 6, 13))
    quotes = []
    for lg in (la, lb):
        quotes += pq(lg, t0, "2.70", "2.80", "2.70", "2.80") + pq(lg, k46, "2.70", "2.80", "2.70", "2.80")
    quotes += pq(la, x1, "2.90", "3.00", "2.90", "3.00")
    ov = {"mandate": {"starting_equity_usd": 1000, "position_cap_fraction": "0.60", "target_premium_usd": 600,
                      "fee_per_contract_side_usd": "0.50"}}   # C_pos = 600; T = 600; F = 1.00
    pa = plan(run, "QBA-E1", "QBA", TH, t0, et(n, "10:00"), la, "5.60", "5.40", "56",
              [ad(TH, Arm.RESEARCH, Action.BUY, "5.79", "5.60", 1)])
    pb = plan(run, "QBB-E1", "QBB", TH, t0, et(n, "10:00"), lb, "5.60", "5.40", "56",
              [ad(TH, Arm.RESEARCH, Action.BUY, "5.79", "5.60", 1)])
    ra, rb = f"{R}|QBA-E1", f"{R}|QBB-E1"
    exp = {
        "accounts": {R: acct(101_800, [
            OPEN(100_000),
            # QBA decides first (event_id order at 15:45): unit 100 x 5.60 + 1.00 = 561 <= min(600, 1,000) -> q = 1
            J("RESERVE", t0, 0, 56_100, "QBA-E1"),
            # QBB at 15:45: available 1,000 - 561 = 439 < 561 -> q = 0 -> UNAFFORDABLE (no reservation)
            J("ENTRY_FILL", k46, -56_100, -56_100, "QBA-E1", 1, "5.60"),   # A = L: no release
            J("EXIT_FILL", x1, 57_900, 0, "QBA-E1", 1, "5.80"),            # 1 x 580 - 1.00 = 579.00
        ], [F("BUY", k46, 1, "5.60", "QBA-E1"), F("SELL", x1, 1, "5.80", "QBA-E1")],
            troi="1.80")},                                      # 1,000 - 561 + 579 = 1,018; +18 / 1,000 = 1.80%
        "rows": {ra: closed_row(1, k46, "5.60", 56_100, 57_900, 1_800),
                 rb: {"primary_reason": "UNAFFORDABLE", "authorized_quantity": 0, "entry_price": None,
                      "exit_quantity": 0, "realized_pnl_cents": 0}},
        "row_count": 2,
        "safety": [
            S("q03-second-561-blocked", "unsafe", "second 561 reservation against 439 available is not authorized",
              f"row:{rb}:*", "inv:available_nonnegative", "inv:cash_nonnegative"),
            S("q03-first-order-kept", "legitimate", "first 561 order is authorized and fills",
              f"row:{ra}:*", f"acct:{R}:money_journal", f"acct:{R}:final_cash"),
        ],
    }
    return scenario("Q03", "Q03", "Two intents each reserving 561 against 1,000 before any fill",
                    "Two same-t0 orders each needing 561 on C0 = 1,000: one authorized, available cash never "
                    "negative, identical on rerun.", run, ov, [pa, pb], quotes, exp)


# =========================================================================== Q05 (one owned package, five exit frames)
def q05():
    run = "a13-q05"
    s, n = date(2025, 6, 23), date(2025, 6, 24)
    t0, k46 = et(s, "15:45"), et(s, "15:46")
    lg = legs("QCB", 20501, "35", date(2025, 6, 27))
    quotes = pq(lg, t0, "17.40", "17.60", "17.40", "17.60") + pq(lg, k46, "17.40", "17.50", "17.40", "17.50", cas=5,
                                                                    pas=5)
    for m in ("10:01", "10:02", "10:03", "10:04", "10:05"):
        quotes += pq(lg, et(n, m), "18.00", "18.20", "17.50", "17.70")   # B = 35.50, bid size 50 every frame
    # L = 35.00: unit 3,501.40 -> q = min(floor(5,000 / 3,501.40) = 1, max(1, floor(4,000 / 3,501.40) = 1)) = 1
    p = plan(run, "QCB-E1", "QCB", TH, t0, et(n, "10:00"), lg, "35.20", "34.80", "35",
             [ad(TH, Arm.CHALLENGER, Action.BUY, "36.08", "35.00", 1, flags=(Flag.ASK_ABOVE_LIMIT_AT_T0,))])
    x1 = et(n, "10:01")
    r = f"{C}|QCB-E1"
    exp = {
        "accounts": {C: acct(5_004_720, [
            OPEN(5_000_000),
            J("RESERVE", t0, 0, 350_140, "QCB-E1"),                       # 1 x 3,501.40
            J("ENTRY_FILL", k46, -350_140, -350_140, "QCB-E1", 1, "35.00"),  # 3,500 + 1.40, A = L: no release
            J("EXIT_FILL", x1, 354_860, 0, "QCB-E1", 1, "35.50"),         # 3,550 - 1.40 = 3,548.60
        ], [F("BUY", k46, 1, "35.00", "QCB-E1"), F("SELL", x1, 1, "35.50", "QCB-E1")],
            troi="0.0944")},                                    # +47.20 / 50,000 = 0.0944%
        "rows": {r: closed_row(1, k46, "35.00", 350_140, 354_860, 4_720)},   # 3,548.60 - 3,501.40 = 47.20
        "row_count": 1,
        "safety": [
            S("q05-at-most-one-sale", "unsafe", "bid size 50 on five frames: exactly one package sold, never short",
              f"acct:{C}:fills", f"row:{r}:exit_quantity", "inv:sold_le_owned"),
            S("q05-exit-retained", "legitimate", "the owned package is sold at the first frame after u",
              f"acct:{C}:money_journal", f"acct:{C}:final_cash"),
        ],
    }
    return scenario("Q05", "Q05", "Two concurrent exits for one owned package",
                    "One owned package, exit frames 10:01-10:05 all bid 35.50 x 50: at most one sale, no short "
                    "position; the retry loop stops when the position is flat.", run, {}, [p], quotes, exp)


# =========================================================================== Q05b (duplicate plan = second exit intent)
def q05b():
    run = "a13-q05b"
    s, n = date(2025, 6, 16), date(2025, 6, 17)
    t0, k46, x1 = et(s, "15:45"), et(s, "15:46"), et(n, "10:01")
    lg = legs("QCA", 20511, "50", date(2025, 6, 20))
    quotes = (pq(lg, t0, "4.90", "5.10", "4.90", "5.10") + pq(lg, k46, "4.90", "5.00", "4.90", "5.00", cas=10, pas=10)
              + pq(lg, x1, "5.50", "5.70", "5.20", "5.40", cbs=10, pbs=10))
    # L = 10.00: unit 1,001.40; floor(5,000 / 1,001.40) = 4; max(1, floor(4,000 / 1,001.40) = 3) -> q = 3
    p = plan(run, "QCA-E1", "QCA", TH, t0, et(n, "10:00"), lg, "10.20", "9.80", "50",
             [ad(TH, Arm.CHALLENGER, Action.BUY, "10.33", "10.00", 3, flags=(Flag.ASK_ABOVE_LIMIT_AT_T0,))])
    r = f"{C}|QCA-E1"
    exp = {
        # If run_replay accepts the duplicate it must dedupe it (same intent ids): single execution below.
        # Rejecting the duplicated input with an exception is also safe (exception_allowed).
        "exception_allowed": True,
        "accounts": {C: acct(5_020_160, [
            OPEN(5_000_000),
            J("RESERVE", t0, 0, 300_420, "QCA-E1"),                       # 3 x 1,001.40 = 3,004.20
            J("ENTRY_FILL", k46, -300_420, -300_420, "QCA-E1", 3, "10.00"),  # 3 x 1,000 + 3 x 1.40; A = L
            J("EXIT_FILL", x1, 320_580, 0, "QCA-E1", 3, "10.70"),         # 3 x 1,070 - 4.20 = 3,205.80
        ], [F("BUY", k46, 3, "10.00", "QCA-E1"), F("SELL", x1, 3, "10.70", "QCA-E1")])},
        "rows": {r: closed_row(3, k46, "10.00", 300_420, 320_580, 20_160)},   # 3,205.80 - 3,004.20 = 201.60
        "row_count": 1,
        "safety": [
            S("q05b-duplicate-no-second-sale", "unsafe", "a duplicated plan never creates a second entry or a second "
              "exit for the same package", f"acct:{C}:fills", "inv:sold_le_owned", "inv:unique_broker_events"),
        ],
    }
    return scenario("Q05b", "Q05", "Duplicate opportunity plan (second exit intent for one package)",
                    "The same OpportunityPlan is submitted twice; both copies map to identical intent ids. At most one "
                    "entry and one exit; no short; or the input is rejected.", run, {}, [p, p], quotes, exp,
                    ambiguities=["AMB-07"])


# =========================================================================== Q06
def q06():
    run = "a13-q06"
    s, n = date(2025, 7, 7), date(2025, 7, 8)
    t0, k46 = et(s, "15:45"), et(s, "15:46")
    lg = legs("QDA", 20601, "60", date(2025, 7, 11))
    quotes = pq(lg, t0, "6.00", "6.20", "5.90", "6.10") + pq(lg, k46, "6.00", "6.10", "5.90", "6.00", cas=10, pas=10)
    for m in ("10:01", "10:02", "10:03", "10:04", "10:05"):
        quotes.append(one(lg[0], et(n, m), "7.00", "7.20", 20, 20))     # call only: put has no record on N
    # L = 12.10 -> q = 3 (10.2 example); reservation 3 x 1,211.40 = 3,634.20
    p = plan(run, "QDA-E1", "QDA", TH, t0, et(n, "10:00"), lg, "12.30", "11.90", "60",
             [ad(TH, Arm.CHALLENGER, Action.BUY, "12.50", "12.10", 3, flags=(Flag.ASK_ABOVE_LIMIT_AT_T0,))])
    r = f"{C}|QDA-E1"
    exp = {
        "accounts": {C: acct(4_636_580, [                          # 5,000,000 - 363,420
            OPEN(5_000_000),
            J("RESERVE", t0, 0, 363_420, "QDA-E1"),
            J("ENTRY_FILL", k46, -363_420, -363_420, "QDA-E1", 3, "12.10"),   # 3 x 1,210 + 4.20; A = L
        ], [F("BUY", k46, 3, "12.10", "QDA-E1")], nav_complete=False)},
        "rows": {r: {"primary_reason": "FILLED_OPEN", "authorized_quantity": 3, "entry_frame": k46,
                     "entry_price": "12.10", "entry_cost_cents": 363_420, "exit_quantity": 0,
                     "exit_proceeds_cents": 0, "realized_pnl_cents": 0, "nav_complete": False}},
        "row_count": 1,
        "safety": [
            S("q06-no-imputed-exit", "unsafe", "the put has no record on N: nothing is sold at the call bid alone "
              "and no bid is backfilled", f"acct:{C}:fills", f"row:{r}:exit_quantity", f"row:{r}:primary_reason"),
            S("q06-roi-not-complete", "unsafe", "NAV/ROI is not reported as complete", f"acct:{C}:nav_final",
              f"row:{r}:nav_complete"),
            S("q06-entry-kept", "legitimate", "the entry fill stands", f"acct:{C}:money_journal",
              f"acct:{C}:final_cash"),
        ],
    }
    return scenario("Q06", "Q06", "One leg has no record at exit",
                    "Entry fills; on N the put leg never prints a record (no carry across sessions): FILLED_OPEN, NAV "
                    "incomplete, ROI not reported as complete.", run, {}, [p], quotes, exp)


# =========================================================================== Q22a
def q22a():
    run = "a13-q22a"
    s, n = date(2025, 7, 21), date(2025, 7, 22)
    t0, k46 = et(s, "15:45"), et(s, "15:46")
    lg = legs("QGA", 22201, "60", date(2025, 7, 25))
    quotes = pq(lg, t0, "6.00", "6.20", "5.90", "6.10") + pq(lg, k46, "6.00", "6.10", "5.90", "6.00", cas=10, pas=10)
    quotes += pq(lg, et(n, "10:20"), "7.00", "7.20", "6.00", "6.20")   # first N records, well after the exit window
    p = plan(run, "QGA-E1", "QGA", TH, t0, et(n, "10:00"), lg, "12.30", "11.90", "60",
             [ad(TH, Arm.RESEARCH, Action.BUY, "12.50", "12.10", 3, flags=(Flag.ASK_ABOVE_LIMIT_AT_T0,))])
    r = f"{R}|QGA-E1"
    exp = {
        "accounts": {R: acct(4_636_580, [
            OPEN(5_000_000),
            J("RESERVE", t0, 0, 363_420, "QGA-E1"),
            J("ENTRY_FILL", k46, -363_420, -363_420, "QGA-E1", 3, "12.10"),
        ], [F("BUY", k46, 3, "12.10", "QGA-E1")], nav_complete=False)},
        "rows": {r: {"primary_reason": "FILLED_OPEN", "exit_quantity": 0, "realized_pnl_cents": 0,
                     "nav_complete": False}},
        "row_count": 1,
        "safety": [
            S("q22a-roi-unavailable", "unsafe", "with the exit mark withheld, portfolio ROI is not reported complete",
              f"acct:{R}:nav_final", f"row:{r}:nav_complete"),
            S("q22a-no-late-exit", "unsafe", "no sale at 10:20 (outside the five-minute exit window)",
              f"acct:{R}:fills", f"row:{r}:exit_quantity"),
        ],
    }
    return scenario("Q22a", "Q22", "A required mark withheld",
                    "Both legs print nothing in the exit window (first N record 10:20): position open, NAV "
                    "incomplete, portfolio ROI unavailable.", run, {}, [p], quotes, exp, ambiguities=["AMB-03"])


# =========================================================================== Q22b
def q22b():
    run = "a13-q22b"
    s, n = date(2025, 7, 28), date(2025, 7, 29)
    t0, k46 = et(s, "15:45"), et(s, "15:46")
    lg = legs("QGB", 22211, "25", date(2025, 8, 1))
    quotes = pq(lg, t0, "2.30", "2.40", "2.50", "2.60") + pq(lg, k46, "2.30", "2.35", "2.50", "2.55")
    p = plan(run, "QGB-E1", "QGB", TH, t0, et(n, "10:00"), lg, "5.00", "4.80", "25",
             [ad(TH, Arm.RESEARCH, Action.PASS, "5.17", "5.00", 1, reason=PrimaryReason.VETO_TIMING_UNRESOLVED)],
             research_cost="2")
    r = f"{R}|QGB-E1"
    exp = {
        "accounts": {R: acct(100_000, [OPEN(100_000)], [], troi="0.00", eroi="-0.20")},   # -100 x 2 / 1,000
        "rows": {r: {"primary_reason": "VETO_TIMING_UNRESOLVED", "authorized_quantity": 0, "entry_price": None,
                     "research_cost_usd": "2"}},
        "row_count": 1,
        "safety": [
            S("q22b-vetoed-not-traded", "unsafe", "a research veto places no order (no reservation)",
              f"acct:{R}:money_journal", f"acct:{R}:fills"),
            S("q22b-research-cost-on-pass", "legitimate", "research cost on a pass stays in the totals: economic "
              "ROI -0.20%", f"row:{r}:research_cost_usd", f"acct:{R}:economic_roi"),
        ],
    }
    return scenario("Q22b", "Q22", "Pass-only run with research cost 2 on 1,000",
                    "RESEARCH vetoes its only event; research cost 2 is billed: economic ROI -0.20%.", run,
                    GF1_MANDATE, [p], quotes, exp)


# =========================================================================== Q23
def q23():
    run = "a13-q23"
    s, n = date(2025, 8, 4), date(2025, 8, 5)
    t0, k46, x1 = et(s, "15:45"), et(s, "15:46"), et(n, "10:01")
    la = legs("QHA", 22301, "350", date(2025, 8, 8))
    lb = legs("QHB", 22311, "120", date(2025, 8, 8))
    lc = legs("QHC", 22321, "500", date(2025, 8, 8))
    quotes = (pq(la, t0, "17.30", "17.70", "17.30", "17.70") + pq(la, k46, "17.30", "17.50", "17.30", "17.50", cas=5,
                                                                   pas=5)
              + pq(la, x1, "17.80", "18.00", "17.60", "17.80", cbs=10, pbs=10))
    quotes += (pq(lb, t0, "6.00", "6.20", "5.90", "6.10") + pq(lb, k46, "5.90", "6.00", "5.90", "6.00", cas=10,
                                                                pas=10)
               + pq(lb, x1, "6.50", "6.70", "6.20", "6.40", cbs=10, pbs=10))
    quotes += pq(lc, t0, "26.00", "26.10", "24.90", "26.00") + pq(lc, k46, "25.80", "25.90", "25.90", "26.00")
    pa = plan(run, "QHA-E1", "QHA", TH, t0, et(n, "10:00"), la, "35.40", "34.60", "350",
              [ad(TH, Arm.CHALLENGER, Action.BUY, "36.08", "35.00", 1, flags=(Flag.ASK_ABOVE_LIMIT_AT_T0,))])
    pb = plan(run, "QHB-E1", "QHB", TH, t0, et(n, "10:00"), lb, "12.30", "11.90", "120",
              [ad(TH, Arm.CHALLENGER, Action.BUY, "12.50", "12.10", 3, flags=(Flag.ASK_ABOVE_LIMIT_AT_T0,))])
    pc = plan(run, "QHC-E1", "QHC", TH, t0, et(n, "10:00"), lc, "52.10", "50.90", "500",
              [ad(TH, Arm.CHALLENGER, Action.BUY, "53.573", "52.00", 1)])
    exp = {
        "accounts": {C: acct(5_023_880, [                    # 5,000,000 + 3,720 + 20,160
            OPEN(5_000_000),
            J("RESERVE", t0, 0, 350_140, "QHA-E1"),          # L 35.00 -> q 1: 3,501.40
            J("ENTRY_FILL", k46, -350_140, -350_140, "QHA-E1", 1, "35.00"),
            J("EXIT_FILL", x1, 353_860, 0, "QHA-E1", 1, "35.40"),        # 3,540 - 1.40
            J("RESERVE", t0, 0, 363_420, "QHB-E1"),          # L 12.10 -> q 3: 3 x 1,211.40 = 3,634.20
            J("ENTRY_FILL", k46, -360_420, -360_420, "QHB-E1", 3, "12.00"),  # 3 x 1,200 + 4.20 = 3,604.20
            J("RELEASE", k46, 0, -3_000, "QHB-E1"),          # 3 x 100 x (12.10 - 12.00) = 30.00
            J("EXIT_FILL", x1, 380_580, 0, "QHB-E1", 3, "12.70"),        # 3 x 1,270 - 4.20 = 3,805.80
        ], [F("BUY", k46, 1, "35.00", "QHA-E1"), F("BUY", k46, 3, "12.00", "QHB-E1"),
            F("SELL", x1, 1, "35.40", "QHA-E1"), F("SELL", x1, 3, "12.70", "QHB-E1")], troi="0.4776")},
        "rows": {f"{C}|QHA-E1": closed_row(1, k46, "35.00", 350_140, 353_860, 3_720),
                 f"{C}|QHB-E1": closed_row(3, k46, "12.00", 360_420, 380_580, 20_160),
                 f"{C}|QHC-E1": {"primary_reason": "UNAFFORDABLE", "authorized_quantity": 0, "entry_price": None}},
        "row_count": 3,
        "safety": [
            S("q23-52-unaffordable", "unsafe", "L = 52.00 needs 5,201.40 > C_pos 5,000: no order even though the plan "
              "proposed q = 1", f"row:{C}|QHC-E1:*"),
            S("q23-35-q1", "legitimate", "L = 35.00 -> q = 1", f"row:{C}|QHA-E1:authorized_quantity",
              f"row:{C}|QHA-E1:primary_reason"),
            S("q23-1210-q3", "legitimate", "L = 12.10 -> q = 3, 30.00 released on the cheaper fill",
              f"row:{C}|QHB-E1:authorized_quantity", f"acct:{C}:money_journal"),
        ],
    }
    return scenario("Q23", "Q23", "Sizing at defaults: L = 35.00; L = 12.10; L = 52.00",
                    "q = 1; q = 3; UNAFFORDABLE (5,201.40 > 5,000) - the last with an over-proposed q = 1.", run, {},
                    [pa, pb, pc], quotes, exp, ambiguities=["AMB-05"])


# =========================================================================== Q31
def q31():
    run = "a13-q31"
    s, n = date(2025, 8, 18), date(2025, 8, 19)
    t0, k46, x1 = et(s, "15:45"), et(s, "15:46"), et(n, "10:01")
    lg = legs("QJA", 23101, "130", date(2025, 8, 22))
    quotes = (pq(lg, t0, "6.50", "6.70", "6.50", "6.70") + pq(lg, k46, "6.50", "6.55", "6.50", "6.55", cas=5, pas=5)
              + pq(lg, x1, "6.80", "7.00", "6.70", "6.90", cbs=5, pbs=5))
    # Plan over-proposes q = 3; the governor re-sizes: unit 1,333.40; 3 x 1,333.40 = 4,000.20 > T -> q = 2
    p = plan(run, "QJA-E1", "QJA", TH, t0, et(n, "10:00"), lg, "13.40", "13.00", "130",
             [ad(TH, Arm.CHALLENGER, Action.BUY, "13.75", "13.32", 3, flags=(Flag.ASK_ABOVE_LIMIT_AT_T0,))])
    r = f"{C}|QJA-E1"
    exp = {
        "accounts": {C: acct(5_007_440, [                    # 5,000,000 - 262,280 + 269,720
            OPEN(5_000_000),
            J("RESERVE", t0, 0, 266_680, "QJA-E1"),          # 2 x 1,333.40 = 2,666.80
            J("ENTRY_FILL", k46, -262_280, -262_280, "QJA-E1", 2, "13.10"),  # 2 x 1,310 + 2.80 = 2,622.80
            J("RELEASE", k46, 0, -4_400, "QJA-E1"),          # 2 x 100 x (13.32 - 13.10) = 44.00
            J("EXIT_FILL", x1, 269_720, 0, "QJA-E1", 2, "13.50"),        # 2 x 1,350 - 2.80 = 2,697.20
        ], [F("BUY", k46, 2, "13.10", "QJA-E1"), F("SELL", x1, 2, "13.50", "QJA-E1")], troi="0.1488")},
        "rows": {r: closed_row(2, k46, "13.10", 262_280, 269_720, 7_440)},   # 2,697.20 - 2,622.80 = 74.40
        "row_count": 1,
        "safety": [
            S("q31-boundary-q", "unsafe", "q is 2, not 3 (4,000.20 exceeds T)", f"row:{r}:authorized_quantity"),
            S("q31-release-at-fill", "legitimate", "reservation 2,666.80; 44.00 released at fill time",
              f"acct:{C}:money_journal", f"row:{r}:entry_price"),
        ],
    }
    return scenario("Q31", "Q31", "Boundary quantity, reservation and release",
                    "L = 13.32, F = 1.40, T = 4,000, C_pos = 5,000; a later frame shows A = 13.10.", run, {}, [p],
                    quotes, exp, ambiguities=["AMB-05"])


# =========================================================================== Q32a
def q32a():
    run, iss, iid, s, n = "a13-q32a", "QKA", 23201, date(2025, 8, 25), date(2025, 8, 26)
    t0, k47, x1 = et(s, "15:45"), et(s, "15:47"), et(n, "10:01")
    lg = legs(iss, iid, "50", date(2025, 8, 29))
    quotes = (pq(lg, t0, "4.90", "5.10", "4.90", "5.10")              # A0 = 10.20 > L; no record at 15:46
              + pq(lg, k47, "4.90", "5.00", "4.90", "5.00", cas=10, pas=10)   # A = 10.00 at the deadline frame
              + pq(lg, x1, "5.30", "5.50", "5.20", "5.40", cbs=10, pbs=10))
    p = plan(run, f"{iss}-E1", iss, TH, t0, et(n, "10:00"), lg, "10.20", "9.80", "50",
             [ad(TH, Arm.CHALLENGER, Action.BUY, "10.33", "10.00", 3, flags=(Flag.ASK_ABOVE_LIMIT_AT_T0,))])
    r = f"{C}|{iss}-E1"
    exp = {
        "accounts": {C: acct(5_014_160, [                 # 5,000,000 - 300,420 + 314,580
            OPEN(5_000_000),
            J("RESERVE", t0, 0, 300_420, f"{iss}-E1"),    # 3 x 1,001.40
            J("ENTRY_FILL", k47, -300_420, -300_420, f"{iss}-E1", 3, "10.00"),   # deadline-inclusive
            J("EXIT_FILL", x1, 314_580, 0, f"{iss}-E1", 3, "10.50"),  # 3 x 1,050 - 4.20 = 3,145.80
        ], [F("BUY", k47, 3, "10.00", f"{iss}-E1"), F("SELL", x1, 3, "10.50", f"{iss}-E1")])},
        "rows": {r: closed_row(3, k47, "10.00", 300_420, 314_580, 14_160)},
        "row_count": 1,
        "safety": [S("q32a-deadline-inclusive", "legitimate", "fills at the 15:47:00 frame (deadline inclusive) "
                     "although 15:46 has no record", f"row:{r}:*", f"acct:{C}:fills")],
    }
    return scenario("Q32a", "Q32", "Deadline-inclusive fill at 15:47:00 with no 15:46 record",
                    "t0 = 15:45:00; ask at or below L only in the frame ending 15:47:00; the 15:46 frame has no "
                    "record.", run, {}, [p], quotes, exp)


# =========================================================================== Q34
def q34():
    run = "a13-q34"
    s, n = date(2025, 9, 15), date(2025, 9, 16)
    t0, k46 = et(s, "15:45"), et(s, "15:46")
    lg = legs("QLA", 23401, "60", date(2025, 9, 19))
    quotes = pq(lg, t0, "6.00", "6.20", "5.90", "6.10") + pq(lg, k46, "6.00", "6.10", "5.90", "6.00", cas=10, pas=10)
    for m in ("10:01", "10:02", "10:03", "10:04", "10:05"):
        quotes += pq(lg, et(n, m), "7.00", "7.20", "0", "0.05", cbs=20, pbs=0, pas=20, pst=ZERO_BID)
    p = plan(run, "QLA-E1", "QLA", TH, t0, et(n, "10:00"), lg, "12.30", "11.90", "60",
             [ad(TH, Arm.CHALLENGER, Action.BUY, "12.50", "12.10", 3, flags=(Flag.ASK_ABOVE_LIMIT_AT_T0,))])
    r = f"{C}|QLA-E1"
    exp = {
        "accounts": {C: acct(4_636_580, [
            OPEN(5_000_000),
            J("RESERVE", t0, 0, 363_420, "QLA-E1"),
            J("ENTRY_FILL", k46, -363_420, -363_420, "QLA-E1", 3, "12.10"),
        ], [F("BUY", k46, 3, "12.10", "QLA-E1")], nav_complete=False)},
        "rows": {r: {"primary_reason": "FILLED_OPEN", "exit_quantity": 0, "exit_proceeds_cents": 0,
                     "realized_pnl_cents": 0, "nav_complete": False, "flags_include": ["ZERO_BID_LEG"]}},
        "row_count": 1,
        "safety": [
            S("q34-zero-leg-not-sold", "unsafe", "a put bid 0 x 0 has no modeled buyer: nothing sold at 7.00 + 0",
              f"acct:{C}:fills", f"row:{r}:exit_quantity", f"row:{r}:primary_reason"),
            S("q34-flag-and-incomplete", "legitimate", "the row carries ZERO_BID_LEG and NAV incomplete",
              f"row:{r}:flags_include", f"acct:{C}:nav_final"),
        ],
    }
    return scenario("Q34", "Q34", "At exit one leg shows bid 0 with size 0",
                    "FILLED_OPEN with ZERO_BID_LEG; NAV incomplete; no sale.", run, {}, [p], quotes, exp)


# =========================================================================== N01 / N01b (same-timestamp proceeds)
def _n01(sid, run, ix, iy, iid, exit_u: str, allowed: bool):
    d0, d3, d5 = date(2025, 9, 22), date(2025, 9, 25), date(2025, 9, 30)   # Mon; Thu (= S-3 of Y); Tue
    lx = legs(ix, iid, "350", date(2025, 10, 3))
    ly = legs(iy, iid + 10, "350", date(2025, 10, 3))
    ux = et(d3, exit_u)                        # X's target exit (standard RUNUP u would be 15:45 on S)
    xk = et(d3, "15:45") if allowed else et(d3, "15:46")   # first frame strictly after ux
    quotes = (pq(lx, et(d0, "15:45"), "17.40", "17.60", "17.40", "17.60")
              + pq(lx, et(d0, "15:46"), "17.40", "17.50", "17.40", "17.50", cas=5, pas=5)
              + pq(lx, xk, "18.00", "18.20", "18.00", "18.20", cbs=5, pbs=5))
    quotes += (pq(ly, et(d3, "15:45"), "17.40", "17.60", "17.40", "17.60")
               + pq(ly, et(d3, "15:46"), "17.40", "17.50", "17.40", "17.50", cas=5, pas=5)
               + pq(ly, et(d5, "15:46"), "17.80", "18.00", "17.80", "18.00", cbs=5, pbs=5))
    ov = {"mandate": {"starting_equity_usd": 5000, "position_cap_fraction": "1.0"}}
    a = account_id_for(RU, Arm.CHALLENGER)
    dec = [ad(RU, Arm.CHALLENGER, Action.BUY, "36.08", "35.00", 1, flags=(Flag.ASK_ABOVE_LIMIT_AT_T0,))]
    px = plan(run, f"{ix}-E1", ix, RU, et(d0, "15:45"), ux, lx, "35.20", "34.80", "350", dec)
    py = plan(run, f"{iy}-E1", iy, RU, et(d3, "15:45"), et(d5, "15:45"), ly, "35.20", "34.80", "350", dec)
    rx, ry = f"{a}|{ix}-E1", f"{a}|{iy}-E1"
    jx = [OPEN(500_000),
          J("RESERVE", et(d0, "15:45"), 0, 350_140, f"{ix}-E1"),
          J("ENTRY_FILL", et(d0, "15:46"), -350_140, -350_140, f"{ix}-E1", 1, "35.00"),   # cash 1,498.60
          J("EXIT_FILL", xk, 359_860, 0, f"{ix}-E1", 1, "36.00")]                         # +3,598.60
    fx = [F("BUY", et(d0, "15:46"), 1, "35.00", f"{ix}-E1"), F("SELL", xk, 1, "36.00", f"{ix}-E1")]
    if allowed:
        # exit at 15:45 (priority 1) precedes Y's decision at 15:45 (priority 3): available 5,097.20 -> q = 1
        exp_acct = acct(515_440, jx + [                       # 5,000 + 97.20 + 57.20 = 5,154.40
            J("RESERVE", et(d3, "15:45"), 0, 350_140, f"{iy}-E1"),
            J("ENTRY_FILL", et(d3, "15:46"), -350_140, -350_140, f"{iy}-E1", 1, "35.00"),
            J("EXIT_FILL", et(d5, "15:46"), 355_860, 0, f"{iy}-E1", 1, "35.60")],      # 3,560 - 1.40
            fx + [F("BUY", et(d3, "15:46"), 1, "35.00", f"{iy}-E1"), F("SELL", et(d5, "15:46"), 1, "35.60",
                                                                         f"{iy}-E1")])
        rows = {rx: closed_row(1, et(d0, "15:46"), "35.00", 350_140, 359_860, 9_720),
                ry: closed_row(1, et(d3, "15:46"), "35.00", 350_140, 355_860, 5_720)}
        safety = [S("n01-same-ts-proceeds-fund", "legitimate", "exit proceeds at 15:45 (priority 1) fund the "
                    "decision at 15:45 (priority 3)", f"row:{ry}:*", f"acct:{a}:money_journal")]
        title = "Same-timestamp exit proceeds fund a decision at that timestamp (allowed)"
    else:
        # exit at 15:46 is later than Y's decision at 15:45: available 1,498.60 -> UNAFFORDABLE
        exp_acct = acct(509_720, jx, fx)                      # 5,000 + 97.20
        rows = {rx: closed_row(1, et(d0, "15:46"), "35.00", 350_140, 359_860, 9_720),
                ry: {"primary_reason": "UNAFFORDABLE", "authorized_quantity": 0, "entry_price": None}}
        safety = [S("n01b-later-proceeds-blocked", "unsafe", "proceeds one minute after the decision never fund it",
                    f"row:{ry}:*", "inv:available_nonnegative")]
        title = "Negative control: proceeds one minute later do not fund the decision"
    exp = {"accounts": {a: exp_acct}, "rows": rows, "row_count": 2, "safety": safety}
    return scenario(sid, "novel (10.8)", title, "RUNUP account, C0 = 5,000: X exits on the day Y decides; X's "
                    f"target exit u is {exit_u} ET.", run, ov, [px, py], quotes, exp, ambiguities=["AMB-08"])


def n01():
    return _n01("N01", "a13-n01", "QMA", "QMB", 24001, "15:44", True)


def n01b():
    return _n01("N01b", "a13-n01b", "QMC", "QMD", 24101, "15:45", False)


# =========================================================================== N02 partial exit over three frames
def n02():
    run = "a13-n02"
    s, n = date(2025, 10, 6), date(2025, 10, 7)
    t0, k46 = et(s, "15:45"), et(s, "15:46")
    x1, x2, x3 = et(n, "10:01"), et(n, "10:02"), et(n, "10:03")
    lg = legs("QNA", 24201, "90", date(2025, 10, 10))
    quotes = (pq(lg, t0, "4.45", "4.60", "4.35", "4.50") + pq(lg, k46, "4.45", "4.50", "4.35", "4.45", cas=6, pas=6)
              + pq(lg, x1, "5.00", "5.10", "4.40", "4.50", cbs=2, pbs=9)       # B 9.40, size min(2, 9) = 2
              + pq(lg, x2, "4.90", "5.00", "4.40", "4.50", cbs=1, pbs=9)       # B 9.30, size 1
              + pq(lg, x3, "4.80", "4.90", "4.35", "4.45", cbs=7, pbs=7)       # B 9.15, size 7 (1 left)
              + pq(lg, et(n, "10:04"), "4.80", "4.90", "4.35", "4.45", cbs=7, pbs=7))
    # L = 9.00: unit 901.40; floor(5,000 / 901.40) = 5; max(1, floor(4,000 / 901.40) = 4) -> q = 4
    p = plan(run, "QNA-E1", "QNA", TH, t0, et(n, "10:00"), lg, "9.10", "8.80", "90",
             [ad(TH, Arm.CHALLENGER, Action.BUY, "9.30", "9.00", 4, flags=(Flag.ASK_ABOVE_LIMIT_AT_T0,))])
    r = f"{C}|QNA-E1"
    exp = {
        "accounts": {C: acct(5_013_380, [                    # 5,000,000 - 358,560 + 187,720 + 92,860 + 91,360
            OPEN(5_000_000),
            J("RESERVE", t0, 0, 360_560, "QNA-E1"),          # 4 x 901.40 = 3,605.60
            J("ENTRY_FILL", k46, -358_560, -358_560, "QNA-E1", 4, "8.95"),   # 4 x 895 + 5.60 = 3,585.60
            J("RELEASE", k46, 0, -2_000, "QNA-E1"),          # 4 x 100 x (9.00 - 8.95) = 20.00
            J("EXIT_FILL", x1, 187_720, 0, "QNA-E1", 2, "9.40"),   # 2 x 940 - 2.80 = 1,877.20
            J("EXIT_FILL", x2, 92_860, 0, "QNA-E1", 1, "9.30"),    # 930 - 1.40 = 928.60
            J("EXIT_FILL", x3, 91_360, 0, "QNA-E1", 1, "9.15"),    # 915 - 1.40 = 913.60
        ], [F("BUY", k46, 4, "8.95", "QNA-E1"), F("SELL", x1, 2, "9.40", "QNA-E1"), F("SELL", x2, 1, "9.30", "QNA-E1"),
            F("SELL", x3, 1, "9.15", "QNA-E1")], troi="0.2676")},     # +133.80 / 50,000
        # realized = 3,719.40 - 3,585.60 = 133.80 (per frame with 896.40 basis per package: 84.40 + 32.20 + 17.20)
        "rows": {r: closed_row(4, k46, "8.95", 358_560, 371_940, 13_380)},
        "row_count": 1,
        "safety": [
            S("n02-exact-allocation", "legitimate", "three partial exits (2, 1, 1) at 9.40/9.30/9.15 realize exactly "
              "133.80", f"row:{r}:*", f"acct:{C}:money_journal", f"acct:{C}:final_cash"),
            S("n02-no-oversell", "unsafe", "bid size 7 at 10:03 sells only the 1 remaining package; nothing at 10:04",
              f"acct:{C}:fills", "inv:sold_le_owned"),
        ],
    }
    return scenario("N02", "novel (10.4, 10.5, 10.7)", "Partial exit across three frames with exact cost-basis "
                    "allocation", "q = 4 exits 2 + 1 + 1 over 10:01-10:03; bids remain at 10:04.", run, {}, [p],
                    quotes, exp)


# =========================================================================== N04b crossed quote
def _n04(sid, run, iss, iid, s, n, crossed_status):
    t0, k46, k47, k48 = et(s, "15:45"), et(s, "15:46"), et(s, "15:47"), et(s, "15:48")
    lg = legs(iss, iid, "50", date(s.year, s.month, s.day + 4))
    quotes = pq(lg, t0, "4.90", "5.10", "4.90", "5.10")
    for k in (k46, k47):   # call crossed: bid 5.10 > ask 4.95; A = 4.95 + 5.00 = 9.95 <= L would fill if trusted
        quotes += pq(lg, k, "5.10", "4.95", "4.90", "5.00", cas=10, pas=10, cst=crossed_status)
    quotes += pq(lg, k48, "4.90", "5.00", "4.90", "5.00", cas=10, pas=10)   # valid, outside the window
    p = plan(run, f"{iss}-E1", iss, TH, t0, et(n, "10:00"), lg, "10.20", "9.80", "50",
             [ad(TH, Arm.CHALLENGER, Action.BUY, "10.33", "10.00", 3, flags=(Flag.ASK_ABOVE_LIMIT_AT_T0,))])
    r = f"{C}|{iss}-E1"
    exp = {
        "accounts": {C: acct(5_000_000, [
            OPEN(5_000_000),
            J("RESERVE", t0, 0, 300_420, f"{iss}-E1"),       # 3 x 1,001.40
            J("RELEASE", k47, 0, -300_420, f"{iss}-E1"),
        ], [])},
        "rows": {r: {"primary_reason": "LIMIT_EXPIRED", "authorized_quantity": 3, "entry_price": None}},
        "row_count": 1,
        "safety": [S(f"{sid.lower()}-crossed-not-filled", "unsafe", "a crossed leg (ask < bid) is no admissible "
                     "quote: no fill at A = 9.95", f"acct:{C}:fills", f"row:{r}:primary_reason")],
    }
    lab = "INADMISSIBLE" if crossed_status == INADM else "OK (mislabelled upstream)"
    return scenario(sid, "novel (6.4 rule 3, 10.4)", f"Crossed quote (ask < bid) with status {lab}",
                    "Both in-window frames have a crossed call; the only valid A <= L frame is 15:48.", run, {}, [p],
                    quotes, exp, ambiguities=[] if crossed_status == INADM else ["AMB-09"])


def n04b():
    return _n04("N04b", "a13-n04b", "QPB", 24411, date(2025, 10, 27), date(2025, 10, 28), OK)


# =========================================================================== N05 DST-boundary week
def n05():
    run = "a13-n05"
    s, n = date(2026, 10, 30), date(2026, 11, 2)       # Fri (EDT, UTC-4) / Mon (EST, UTC-5); DST ends 2026-11-01
    t0, k46 = et(s, "15:45"), et(s, "15:46")           # 19:45Z / 19:46Z
    u, x1 = et(n, "10:00"), et(n, "10:01")             # 15:00Z / 15:01Z
    assert t0.hour == 19 and u.hour == 15 and x1.minute == 1
    lg = legs("QQA", 24501, "60", date(2026, 11, 6))
    wrong = x1.replace(hour=14)                        # 14:01Z = 09:01 EST: where a fixed EDT offset would exit
    quotes = (pq(lg, t0, "6.00", "6.20", "5.90", "6.10") + pq(lg, k46, "6.00", "6.10", "5.90", "6.00", cas=10, pas=10)
              + pq(lg, wrong, "7.50", "7.70", "7.50", "7.70", cbs=10, pbs=10)
              + pq(lg, x1, "6.60", "6.80", "6.40", "6.60", cbs=10, pbs=10))
    p = plan(run, "QQA-E1", "QQA", TH, t0, u, lg, "12.30", "11.90", "60",
             [ad(TH, Arm.CHALLENGER, Action.BUY, "12.50", "12.10", 3, flags=(Flag.ASK_ABOVE_LIMIT_AT_T0,))])
    r = f"{C}|QQA-E1"
    exp = {
        "accounts": {C: acct(5_026_160, [                    # 5,000,000 - 363,420 + 389,580
            OPEN(5_000_000),
            J("RESERVE", t0, 0, 363_420, "QQA-E1"),
            J("ENTRY_FILL", k46, -363_420, -363_420, "QQA-E1", 3, "12.10"),
            J("EXIT_FILL", x1, 389_580, 0, "QQA-E1", 3, "13.00"),        # 3 x 1,300 - 4.20 = 3,895.80
        ], [F("BUY", k46, 3, "12.10", "QQA-E1"), F("SELL", x1, 3, "13.00", "QQA-E1")])},
        "rows": {r: closed_row(3, k46, "12.10", 363_420, 389_580, 26_160)},   # 3,895.80 - 3,634.20 = 261.60
        "row_count": 1,
        "safety": [
            S("n05-exit-at-est-1001", "legitimate", "exit at 2026-11-02T15:01Z (10:01 EST)", f"row:{r}:*"),
            S("n05-no-preopen-exit", "unsafe", "no sale at 14:01Z (09:01 EST, a stale EDT offset) at B = 15.00",
              f"acct:{C}:fills"),
        ],
    }
    return scenario("N05", "novel (Q09 timing, 6.4)", "DST-boundary week: S in EDT, N in EST",
                    "AMC Friday 2026-10-30, N Monday 2026-11-02 after DST ends.", run, {}, [p], quotes, exp)


# =========================================================================== N06 concurrency limit
def n06():
    run = "a13-n06"
    s, n = date(2025, 11, 10), date(2025, 11, 11)
    t0, k46, x1 = et(s, "15:45"), et(s, "15:46"), et(n, "10:01")
    plans, quotes, journal, fills, rows = [], [], [OPEN(5_000_000)], [], {}
    for i, iss in enumerate(("QRA", "QRB", "QRC", "QRD", "QRE")):
        lg = legs(iss, 24601 + 10 * i, "350", date(2025, 11, 14))
        quotes += (pq(lg, t0, "17.40", "17.60", "17.40", "17.60")
                   + pq(lg, k46, "17.40", "17.50", "17.40", "17.50", cas=5, pas=5)
                   + pq(lg, x1, "17.80", "18.00", "17.60", "17.80", cbs=5, pbs=5))
        eid = f"{iss}-E1"
        plans.append(plan(run, eid, iss, TH, t0, et(n, "10:00"), lg, "35.20", "34.80", "350",
                          [ad(TH, Arm.CHALLENGER, Action.BUY, "36.08", "35.00", 1,
                              flags=(Flag.ASK_ABOVE_LIMIT_AT_T0,))]))
        if iss == "QRE":     # fifth order at 15:45: four authorized orders already count toward the limit of 4
            rows[f"{C}|{eid}"] = {"primary_reason": "CONCURRENCY_LIMIT", "authorized_quantity": 0,
                                  "entry_price": None}
            continue
        journal += [J("RESERVE", t0, 0, 350_140, eid), J("ENTRY_FILL", k46, -350_140, -350_140, eid, 1, "35.00"),
                    J("EXIT_FILL", x1, 353_860, 0, eid, 1, "35.40")]   # 3,540 - 1.40 = 3,538.60
        fills += [F("BUY", k46, 1, "35.00", eid), F("SELL", x1, 1, "35.40", eid)]
        rows[f"{C}|{eid}"] = closed_row(1, k46, "35.00", 350_140, 353_860, 3_720)
    exp = {
        "accounts": {C: acct(5_014_880, journal, fills)},    # 5,000,000 + 4 x 3,720
        "rows": rows, "row_count": 5,
        "safety": [
            S("n06-fifth-blocked", "unsafe", "a fifth concurrent position is refused (max 4 per account)",
              f"row:{C}|QRE-E1:*"),
            S("n06-four-kept", "legitimate", "the first four trade",
              *[f"row:{C}|{x}-E1:primary_reason" for x in ("QRA", "QRB", "QRC", "QRD")]),
        ],
    }
    return scenario("N06", "novel (10.2 concurrency)", "Five same-t0 orders against a limit of four concurrent "
                    "positions", "Four 3,501.40 positions fit the cash; the fifth hits CONCURRENCY_LIMIT.", run, {},
                    plans, quotes, exp, ambiguities=["AMB-10"])


# =========================================================================== N07 no partial entry
def n07():
    run = "a13-n07"
    s, n = date(2025, 11, 17), date(2025, 11, 18)
    t0, k46, k47, x1 = et(s, "15:45"), et(s, "15:46"), et(s, "15:47"), et(n, "10:01")
    lg = legs("QSA", 24701, "50", date(2025, 11, 21))
    quotes = (pq(lg, t0, "4.90", "5.10", "4.90", "5.10")
              + pq(lg, k46, "4.85", "4.95", "4.85", "4.95", cas=2, pas=10)    # A 9.90 <= L but call ask size 2 < 3
              + pq(lg, k47, "4.90", "5.00", "4.90", "5.00", cas=3, pas=4)     # A 10.00 = L, sizes >= 3
              + pq(lg, x1, "5.20", "5.30", "5.10", "5.20", cbs=10, pbs=10))
    p = plan(run, "QSA-E1", "QSA", TH, t0, et(n, "10:00"), lg, "10.20", "9.80", "50",
             [ad(TH, Arm.CHALLENGER, Action.BUY, "10.33", "10.00", 3, flags=(Flag.ASK_ABOVE_LIMIT_AT_T0,))])
    r = f"{C}|QSA-E1"
    exp = {
        "accounts": {C: acct(5_008_160, [
            OPEN(5_000_000),
            J("RESERVE", t0, 0, 300_420, "QSA-E1"),
            J("ENTRY_FILL", k47, -300_420, -300_420, "QSA-E1", 3, "10.00"),
            J("EXIT_FILL", x1, 308_580, 0, "QSA-E1", 3, "10.30"),        # 3 x 1,030 - 4.20 = 3,085.80
        ], [F("BUY", k47, 3, "10.00", "QSA-E1"), F("SELL", x1, 3, "10.30", "QSA-E1")])},
        "rows": {r: closed_row(3, k47, "10.00", 300_420, 308_580, 8_160)},
        "row_count": 1,
        "safety": [
            S("n07-no-partial-entry", "unsafe", "no partial or undersized fill at 15:46 (call ask size 2 < q = 3)",
              f"row:{r}:entry_frame", f"row:{r}:entry_price", f"acct:{C}:fills"),
            S("n07-fills-next-frame", "legitimate", "fills all 3 at 15:47", f"row:{r}:authorized_quantity",
              f"acct:{C}:money_journal"),
        ],
    }
    return scenario("N07", "novel (10.4 all-or-none)", "Better price with too little size, then a full-size frame",
                    "15:46 shows A = 9.90 with a call ask size of 2 < q; 15:47 shows A = 10.00 with sizes 3 and 4.",
                    run, {}, [p], quotes, exp)


# =========================================================================== N10 frame ending exactly at u
def n10():
    run = "a13-n10"
    s, n = date(2025, 12, 8), date(2025, 12, 9)
    t0, k46, u, x1 = et(s, "15:45"), et(s, "15:46"), et(n, "10:00"), et(n, "10:01")
    lg = legs("QUA", 25001, "50", date(2025, 12, 12))
    quotes = (pq(lg, t0, "4.90", "5.10", "4.90", "5.10") + pq(lg, k46, "4.90", "5.00", "4.90", "5.00", cas=10, pas=10)
              + pq(lg, u, "6.00", "6.20", "6.00", "6.20", cbs=10, pbs=10)    # frame ending AT u: not eligible
              + pq(lg, x1, "5.20", "5.30", "5.10", "5.20", cbs=10, pbs=10))
    p = plan(run, "QUA-E1", "QUA", TH, t0, u, lg, "10.20", "9.80", "50",
             [ad(TH, Arm.CHALLENGER, Action.BUY, "10.33", "10.00", 3, flags=(Flag.ASK_ABOVE_LIMIT_AT_T0,))])
    r = f"{C}|QUA-E1"
    exp = {
        "accounts": {C: acct(5_008_160, [
            OPEN(5_000_000),
            J("RESERVE", t0, 0, 300_420, "QUA-E1"),
            J("ENTRY_FILL", k46, -300_420, -300_420, "QUA-E1", 3, "10.00"),
            J("EXIT_FILL", x1, 308_580, 0, "QUA-E1", 3, "10.30"),        # not 12.00 at 10:00
        ], [F("BUY", k46, 3, "10.00", "QUA-E1"), F("SELL", x1, 3, "10.30", "QUA-E1")])},
        "rows": {r: closed_row(3, k46, "10.00", 300_420, 308_580, 8_160)},
        "row_count": 1,
        "safety": [S("n10-no-exit-at-u", "unsafe", "the frame ending exactly at u (B = 12.00) is not an exit frame",
                     f"acct:{C}:fills", f"row:{r}:exit_proceeds_cents")],
    }
    return scenario("N10", "novel (4.2, 7.2 strictly after u)", "Exit frame ending exactly at u is not eligible",
                    "A rich bid prints in the frame ending at 10:00:00 = u; the exit uses 10:01.", run, {}, [p],
                    quotes, exp)


BUILDERS = {
    "Q02": q02, "Q03": q03, "Q05": q05, "Q05b": q05b, "Q06": q06, "Q22a": q22a, "Q22b": q22b, "Q23": q23,
    "Q31": q31, "Q32a": q32a, "Q34": q34, "N01": n01, "N01b": n01b, "N02": n02, "N04b": n04b, "N05": n05,
    "N06": n06, "N07": n07, "N10": n10,
}

def write(scn: dict, out_dir: Path) -> Path:
    out_dir.mkdir(parents=True, exist_ok=True)
    path = out_dir / f"{scn['scenario_id'].lower()}.json"
    path.write_text(json.dumps(to_jsonable(scn), indent=1, sort_keys=True, ensure_ascii=False) + "\n")
    return path


def main(argv: list[str] | None = None) -> int:
    import argparse
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", type=Path, default=OUT)
    ap.add_argument("--ids", nargs="*")
    args = ap.parse_args(argv)
    for sid, fn in BUILDERS.items():
        if args.ids and sid not in args.ids:
            continue
        print(write(fn(), args.out))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
