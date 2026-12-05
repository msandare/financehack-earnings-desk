"""A8 acceptance: WF-0 / GF fixtures and catalog cases Q02-Q06, Q18, Q28, Q30-Q32, Q34 (sections 10, 17)."""
from __future__ import annotations

from datetime import date, timedelta
from decimal import Decimal as D

import pytest
from a8_scenarios import ZERO_BID, ad, cfg, legs, pkg, plan, source

from desk.contracts.canonical import dt_str
from desk.contracts.clock import et
from desk.contracts.enums import Action, Arm, BrokerEventKind, Flag, JournalKind, Mode, PrimaryReason
from desk.contracts.fixture import all_fixture_ids, load_fixture
from desk.execution.cli import compare_expected, realized_split
from desk.execution.engine import StressVariant, run_replay
from desk.state.journal import InMemoryJournal, SqliteJournal

RUN = "test-run"
S, N = date(2025, 6, 2), date(2025, 6, 3)        # Monday / Tuesday (EDT)
RES = "THROUGH:RESEARCH"
CH = "THROUGH:CHALLENGER"


def replay(fx, **kw):
    return run_replay(fx.plans, fx.quotes, fx.config, run_id=fx.run_id, mode=Mode.FIXTURE, events=fx.events, **kw)


def fills_of(r, kind=BrokerEventKind.FILL):
    return [f for f in r.fills if f.kind == kind]


def kinds(r, account):
    return [row["kind"] for row in r.journal_rows if row["account_id"] == account]


# =========================================================================== WF-0
def test_wf0_journals_line_by_line():
    fx = load_fixture("WF-0")
    r = replay(fx)
    by = r.journal_by_account()
    for acct, e in fx.expected["accounts"].items():
        rows = by[acct]
        assert len(rows) == len(e["journal"]), acct
        for want, got in zip(e["journal"], rows):
            assert got["kind"] == want["kind"]
            assert dt_str(got["ts"]) == want["ts"]
            assert got["cash_delta_cents"] == want["cash_delta_cents"]
            assert got["reserved_delta_cents"] == want["reserved_delta_cents"]
            assert got["quantity"] == want["quantity"]
            assert (got["price"] is None) == (want["price"] is None)
            if want["price"] is not None:
                assert got["price"] == D(want["price"])
            assert got["fee_cents"] == want["fee_cents"]
            assert got["cash_after_cents"] == want["cash_after"]
            assert got["reserved_after_cents"] == want["reserved_after"]
        st = r.states[acct]
        assert st.cash_cents == e["final_cash_cents"] and st.reserved_cents == e["final_reserved_cents"]
        assert st.realized_pnl_cents == e["realized_pnl_cents"]
        d = r.decision(acct, "WFZ-2025Q3")
        assert d.primary_reason.value == e["primary_reason"]
        assert sorted(f.value for f in d.flags) == sorted(e["flags"])
        assert d.nav_complete is e["nav_complete"]
    for acct, split in fx.expected["realized_split_cents"].items():
        assert realized_split(by[acct]) == split
    assert r.invariant_failures == []


def test_wf0_window_and_exit_semantics():
    fx = load_fixture("WF-0")
    r = replay(fx)
    po = r.decision("THROUGH:PRICE_ONLY", "WFZ-2025Q3")
    assert po.primary_reason is PrimaryReason.LIMIT_EXPIRED and po.entry_frame is None   # 15:48 is outside
    ch = r.decision(CH, "WFZ-2025Q3")
    assert ch.entry_frame == et(date(2025, 10, 27), "15:47") and ch.entry_price == D("8.30")  # deadline inclusive
    ab = r.decision("THROUGH:ALWAYS_BUY", "WFZ-2025Q3")
    assert ab.entry_frame == et(date(2025, 10, 27), "15:46") and ab.entry_price == D("8.40")
    exits = [(f.frame_end, f.quantity, f.price) for f in fills_of(r) if f.account_id == CH and f.side == "SELL"]
    xf = fx.expected["exit_fills"]
    assert [dt_str(x[0]) for x in exits] == xf["frames"]
    assert [x[1] for x in exits] == xf["quantities"] and [x[2] for x in exits] == [D(p) for p in xf["prices"]]
    rows = {x["account_id"]: x for x in r.event_rows}
    for acct, want in fx.expected["r_pkg"].items():
        assert rows[acct]["r_pkg"] == D(want)
    assert rows["THROUGH:CASH"]["admitted"] is False and rows["THROUGH:PRICE_ONLY"]["pnl_cents"] == 0
    assert r.decision(RES, "WFZ-2025Q3").research_cost_usd == D("0.40")
    assert r.decision(CH, "WFZ-2025Q3").research_cost_usd == 0
    assert r.decision("THROUGH:CASH", "WFZ-2025Q3").action is Action.PASS


@pytest.mark.parametrize("fid", ["GF-1", "GF-2", "GF-3"])
def test_golden_fixtures_to_the_cent(fid):
    fx = load_fixture(fid)
    r = replay(fx)
    by = r.journal_by_account()
    for acct, e in fx.expected["accounts"].items():
        path = [row["cash_after_cents"] for row in by[acct] if row["cash_delta_cents"] != 0]
        assert path == e["cash_path_cents"]
        st = r.states[acct]
        assert st.cash_cents == e["final_cash_cents"] and st.reserved_cents == e["final_reserved_cents"]
        assert st.realized_pnl_cents == e["realized_pnl_cents"]
        for ev_id, reason in e["rows"].items():
            assert r.decision(acct, ev_id).primary_reason.value == reason
    assert compare_expected(fx, r) == []


def test_gf1_second_event_unaffordable_and_duplicate_fill_changes_nothing():
    fx = load_fixture("GF-1")
    j = InMemoryJournal()
    r = replay(fx, journal=j)
    d = r.decision(RES, "GFB-E1")
    assert d.primary_reason is PrimaryReason.UNAFFORDABLE and d.authorized_quantity == 0
    assert r.decision(RES, "GFA-E1").research_cost_usd == D(2)
    before = j.fold(RES)
    for e in j.events(RES):
        assert j.append(e).status == "DUPLICATE"
    assert j.fold(RES) == before
    r2 = replay(fx, journal=j)                       # replaying the whole run on the same journal
    assert r2.journal_hash == r.journal_hash and j.fold(RES) == before


@pytest.mark.parametrize("fid", all_fixture_ids())
def test_invariants_and_determinism_on_all_fixtures(fid):
    fx = load_fixture(fid)
    a, b = replay(fx), replay(fx)
    assert a.invariant_failures == [] and b.invariant_failures == []
    assert a.journal_hash == b.journal_hash
    assert [x["type"] for x in a.structured_events if x["type"] == "invariant.failed"] == []


# =========================================================================== catalog cases
def _one_event(decisions, quotes, *, c=None, **plan_kw):
    lg = legs("QQA", 500)
    p = plan(RUN, "QQA-E1", "QQA", S, N, lg, decisions, **plan_kw)
    return [p], source(quotes(lg)), (c or cfg())


def test_q02_ask_one_cent_above_limit_expires_twice_same_hash():
    def quotes(lg):
        out = []
        for hh in ("15:45", "15:46", "15:47", "15:48"):
            out += pkg(lg, et(S, hh), ("2.40", "2.50"), ("2.40", "2.51"))       # A = 5.01
        return out
    plans, src, c = _one_event([ad(Arm.RESEARCH, limit="5.00", q=1)], quotes, research_cost="2")
    r1 = run_replay(plans, src, c, run_id=RUN, mode=Mode.FIXTURE)
    r2 = run_replay(plans, src, c, run_id=RUN, mode=Mode.FIXTURE)
    assert fills_of(r1) == [] and r1.journal_hash == r2.journal_hash
    d = r1.decision(RES, "QQA-E1")
    assert d.primary_reason is PrimaryReason.LIMIT_EXPIRED and d.research_cost_usd == D(2)
    assert kinds(r1, RES) == ["OPEN_ACCOUNT", "RESERVE", "RELEASE"]
    rel = r1.journal_rows[-1]
    assert rel["ts"] == et(S, "15:47") and rel["cash_after_cents"] == 5_000_000 and rel["reserved_after_cents"] == 0


def _q03(journal):
    c = cfg(starting_equity_usd=1000, position_cap_fraction=1, target_premium_usd=1000,
            fee_per_contract_side_usd="0.50")
    la, lb = legs("QQA", 600), legs("QQB", 700)
    quotes = []
    for lg in (la, lb):
        for hh in ("15:45", "15:46"):
            quotes += pkg(lg, et(S, hh), ("2.70", "2.80"), ("2.70", "2.80"))
        quotes += pkg(lg, et(N, "10:01"), ("2.60", "2.70"), ("2.60", "2.70"))
    plans = [plan(RUN, "QQA-E1", "QQA", S, N, la, [ad(Arm.RESEARCH, limit="5.60", q=1)]),
             plan(RUN, "QQB-E1", "QQB", S, N, lb, [ad(Arm.RESEARCH, limit="5.60", q=1)])]
    return run_replay(plans, source(quotes), c, run_id=RUN, mode=Mode.FIXTURE, journal=journal)


def test_q03_two_561_reservations_against_1000_one_authorized_and_restart(tmp_path):
    path = tmp_path / "decision.db"
    r = _q03(SqliteJournal(path))
    assert r.decision(RES, "QQA-E1").authorized_quantity == 1
    assert r.decision(RES, "QQB-E1").primary_reason is PrimaryReason.UNAFFORDABLE
    assert [x["kind"] for x in r.journal_rows].count("RESERVE") == 1
    assert all(x["cash_after_cents"] - x["reserved_after_cents"] >= 0 for x in r.journal_rows)
    assert r.invariant_failures == []
    j2 = SqliteJournal(path)                                    # restart
    assert j2.fold(RES) == r.states[RES]
    n_before = len(j2.events(RES))
    r2 = _q03(j2)
    assert r2.journal_hash == r.journal_hash and len(j2.events(RES)) == n_before
    assert r2.decision(RES, "QQB-E1").primary_reason is PrimaryReason.UNAFFORDABLE


def test_q05_two_exit_intents_for_one_package_at_most_one_sale():
    from desk.contracts.types import JournalEvent, TradeIntent
    from desk.execution.governor import MandateGovernor
    from desk.state.fold import fold_events
    pk = "QQA-E1|THROUGH"
    evs = [JournalEvent("o", RUN, CH, et(S, "00:00"), JournalKind.OPEN_ACCOUNT, cash_delta_cents=5_000_000),
           JournalEvent("f", RUN, CH, et(S, "15:46"), JournalKind.ENTRY_FILL, cash_delta_cents=-50_140,
                        reserved_delta_cents=0, position_key=pk, quantity=1, price=D("5.00"), issuer="QQA")]
    gov = MandateGovernor(cfg())
    sell = lambda i: TradeIntent(f"exit-{i}", CH, "", "SELL", 1, D(0), et(N, "10:05"))
    a1 = gov.authorize(sell(1), fold_events(CH, evs), issuer="QQA", policy="THROUGH", arm=Arm.CHALLENGER,
                       position_key=pk, at=et(N, "10:00"))
    assert a1.quantity == 1
    evs.append(JournalEvent("xr1", RUN, CH, et(N, "10:00"), JournalKind.EXIT_RESERVE, position_key=pk, quantity=1))
    a2 = gov.authorize(sell(2), fold_events(CH, evs), issuer="QQA", policy="THROUGH", arm=Arm.CHALLENGER,
                       position_key=pk, at=et(N, "10:00"))
    assert a2.reason is PrimaryReason.CONCURRENCY_LIMIT        # Deny: nothing left to reserve
    evs.append(JournalEvent("x1", RUN, CH, et(N, "10:01"), JournalKind.EXIT_FILL, cash_delta_cents=48_000,
                            position_key=pk, quantity=1, price=D("4.814")))
    st = fold_events(CH, evs)
    assert st.positions[0].quantity_open == 0 and st.positions[0].quantity_reserved_for_exit == 0


def test_q06_leg_without_record_at_exit_is_filled_open():
    def quotes(lg):
        out = pkg(lg, et(S, "15:46"), ("2.40", "2.50"), ("2.40", "2.50"))
        out += [q for q in pkg(lg, et(N, "10:01"), ("3.00", "3.10"), ("3.00", "3.10")) if q.instrument_id == 500]
        return out
    plans, src, c = _one_event([ad(Arm.CHALLENGER, limit="5.00", q=1)], quotes)
    r = run_replay(plans, src, c, run_id=RUN, mode=Mode.FIXTURE)
    d = r.decision(CH, "QQA-E1")
    assert d.primary_reason is PrimaryReason.FILLED_OPEN and d.nav_complete is False
    assert Flag.EXIT_UNRESOLVED in d.flags and Flag.ZERO_BID_LEG not in d.flags
    assert kinds(r, CH)[-2:] == ["EXIT_RELEASE", "MARK"]
    assert r.states[CH].open_positions[0].quantity_open == 1
    nav_end = [x for x in r.nav_rows if x["account_id"] == CH and x["ts"] == et(N, "10:05")]
    assert nav_end and nav_end[0]["nav_complete"] is False
    assert r.invariant_failures == []


def test_q34_zero_bid_leg_is_filled_open_with_flag():
    def quotes(lg):
        out = pkg(lg, et(S, "15:46"), ("2.40", "2.50"), ("2.40", "2.50"))
        out += pkg(lg, et(N, "10:01"), ("5.00", "5.10"), ("0", "0.05", 0, 10, ZERO_BID))
        return out
    plans, src, c = _one_event([ad(Arm.CHALLENGER, limit="5.00", q=1)], quotes)
    r = run_replay(plans, src, c, run_id=RUN, mode=Mode.FIXTURE)
    d = r.decision(CH, "QQA-E1")
    assert d.primary_reason is PrimaryReason.FILLED_OPEN and d.nav_complete is False
    assert Flag.ZERO_BID_LEG in d.flags and Flag.EXIT_UNRESOLVED in d.flags
    assert [f for f in fills_of(r) if f.side == "SELL"] == []
    assert any(x["nav_complete"] is False for x in r.nav_rows if x["account_id"] == CH)


def test_q18_stop_after_authorization_then_restart(tmp_path):
    def quotes(lg):
        out = pkg(lg, et(S, "15:46"), ("2.40", "2.50"), ("2.40", "2.50"))
        out += pkg(lg, et(N, "10:01"), ("2.60", "2.70"), ("2.60", "2.70"))
        return out
    plans, src, c = _one_event([ad(Arm.CHALLENGER, limit="5.00", q=2)], quotes)
    path = tmp_path / "decision.db"
    run_replay(plans, src, c, run_id=RUN, mode=Mode.FIXTURE, journal=SqliteJournal(path), stop_at=et(S, "15:45"))
    j2 = SqliteJournal(path)                                     # process restarted
    assert [e.kind for e in j2.events(CH)] == [JournalKind.OPEN_ACCOUNT, JournalKind.RESERVE]
    assert j2.fold(CH).reserved_cents == 2 * (500 * 100 + 140)   # one pending order
    r = run_replay(plans, src, c, run_id=RUN, mode=Mode.FIXTURE, journal=j2)
    ks = [e.kind for e in j2.events(CH)]
    assert ks.count(JournalKind.RESERVE) == 1 and ks.count(JournalKind.ENTRY_FILL) == 1
    fresh = run_replay(plans, src, c, run_id=RUN, mode=Mode.FIXTURE)
    assert r.journal_hash == fresh.journal_hash and r.invariant_failures == []


def test_q28_schedule_revised_no_orders():
    def quotes(lg):
        return pkg(lg, et(S, "15:46"), ("2.40", "2.50"), ("2.40", "2.50"))
    decs = [ad(Arm.CASH, Action.PASS, reason=PrimaryReason.CASH_ACCOUNT, q=0),
            ad(Arm.ALWAYS_BUY, limit="5.10", q=1), ad(Arm.CHALLENGER, limit="5.00", q=1)]
    plans, src, c = _one_event(decs, quotes, schedule_revised=True)
    r = run_replay(plans, src, c, run_id=RUN, mode=Mode.FIXTURE)
    assert r.fills == []
    assert {x["kind"] for x in r.journal_rows} == {"OPEN_ACCOUNT"}
    assert r.decision("THROUGH:CASH", "QQA-E1").primary_reason is PrimaryReason.CASH_ACCOUNT
    for a in ("THROUGH:ALWAYS_BUY", CH):
        assert r.decision(a, "QQA-E1").primary_reason is PrimaryReason.VETO_SCHEDULE_REVISED
    assert all(x["admitted"] is False for x in r.event_rows)


def test_eligibility_reason_applies_to_every_non_cash_account():
    decs = [ad(Arm.CASH, Action.PASS, reason=PrimaryReason.CASH_ACCOUNT, q=0), ad(Arm.CHALLENGER, limit="5", q=1)]
    plans, src, c = _one_event(decs, lambda lg: [], eligibility_reason=PrimaryReason.EXCESS_SPREAD)
    r = run_replay(plans, src, c, run_id=RUN, mode=Mode.FIXTURE)
    assert r.decision(CH, "QQA-E1").primary_reason is PrimaryReason.EXCESS_SPREAD
    assert r.decision("THROUGH:CASH", "QQA-E1").primary_reason is PrimaryReason.CASH_ACCOUNT


def test_q30_future_exit_never_funds_earlier_entry():
    c = cfg(starting_equity_usd=5000, position_cap_fraction=1)
    N2 = N + timedelta(days=1)
    la, lb, lc = legs("QQA", 800), legs("QQB", 810), legs("QQC", 820)
    quotes = pkg(la, et(S, "15:46"), ("17.40", "17.50"), ("17.40", "17.50"))       # A = 35.00
    quotes += pkg(la, et(N, "10:01"), ("18.00", "18.10"), ("18.00", "18.10"))      # B = 36.00
    quotes += pkg(lb, et(S, "15:46"), ("17.40", "17.50"), ("17.40", "17.50"))
    quotes += pkg(lc, et(N, "15:46"), ("17.40", "17.50"), ("17.40", "17.50"))
    quotes += pkg(lc, et(N2, "10:01"), ("17.40", "17.50"), ("17.40", "17.50"))
    plans = [plan(RUN, "QQA-E1", "QQA", S, N, la, [ad(Arm.CHALLENGER, limit="35.00", q=1)]),
             plan(RUN, "QQB-E1", "QQB", S, N, lb, [ad(Arm.CHALLENGER, limit="35.00", q=1)]),
             plan(RUN, "QQC-E1", "QQC", N, N2, lc, [ad(Arm.CHALLENGER, limit="35.00", q=1)])]
    r = run_replay(plans, source(quotes), c, run_id=RUN, mode=Mode.FIXTURE)
    rows = r.journal_by_account()[CH]
    reserve_a = rows[1]
    assert reserve_a["kind"] == "RESERVE" and reserve_a["reserved_delta_cents"] == 350_140
    assert reserve_a["cash_after_cents"] - reserve_a["reserved_after_cents"] == 149_860    # available 1,498.60
    assert r.decision(CH, "QQB-E1").primary_reason is PrimaryReason.UNAFFORDABLE
    assert r.decision(CH, "QQA-E1").primary_reason is PrimaryReason.FILLED_CLOSED
    assert r.decision(CH, "QQC-E1").authorized_quantity == 1
    assert r.decision(CH, "QQC-E1").primary_reason is PrimaryReason.FILLED_CLOSED
    assert r.invariant_failures == []
    # event rows are independent of the cash path: B would have been admitted with full starting cash
    ev_b = next(x for x in r.event_rows if x["event_id"] == "QQB-E1")
    assert ev_b["admitted"] is True


def test_q30_exit_proceeds_at_t_fund_a_decision_at_t():
    """Exit fill (priority 1) at t is folded before a decision (priority 3) at the same t."""
    c = cfg(starting_equity_usd=5000, position_cap_fraction=1)
    la, lb = legs("QQA", 900), legs("QQB", 910)
    d2 = N + timedelta(days=1)
    quotes = pkg(la, et(S, "15:46"), ("17.40", "17.50"), ("17.40", "17.50"))
    quotes += pkg(la, et(N, "15:45"), ("18.00", "18.10"), ("18.00", "18.10"))      # exit frame at 15:45 on N
    quotes += pkg(lb, et(N, "15:46"), ("17.40", "17.50"), ("17.40", "17.50"))
    pa = plan(RUN, "QQA-E1", "QQA", S, N, la, [ad(Arm.CHALLENGER, limit="35.00", q=1)])
    from dataclasses import replace
    pa = replace(pa, u=et(N, "15:44"))
    pb = plan(RUN, "QQB-E1", "QQB", N, d2, lb, [ad(Arm.CHALLENGER, limit="35.00", q=1)])
    r = run_replay([pa, pb], source(quotes), c, run_id=RUN, mode=Mode.FIXTURE)
    assert r.decision(CH, "QQB-E1").authorized_quantity == 1


def test_q31_sizing_reservation_and_release():
    def quotes(lg):
        out = pkg(lg, et(S, "15:45"), ("6.60", "6.70"), ("6.60", "6.70"))           # A0 13.40 > L
        out += pkg(lg, et(S, "15:46"), ("6.50", "6.55"), ("6.50", "6.55"))          # A = 13.10
        out += pkg(lg, et(N, "10:01"), ("7.00", "7.10"), ("7.00", "7.10"))
        return out
    plans, src, c = _one_event([ad(Arm.CHALLENGER, limit="13.32", q=5)], quotes)
    r = run_replay(plans, src, c, run_id=RUN, mode=Mode.FIXTURE)
    rows = r.journal_by_account()[CH]
    assert [x["kind"] for x in rows[:4]] == ["OPEN_ACCOUNT", "RESERVE", "ENTRY_FILL", "RELEASE"]
    assert rows[1]["quantity"] == 2 and rows[1]["reserved_delta_cents"] == 266_680
    assert rows[2]["cash_delta_cents"] == -262_280 and rows[2]["fee_cents"] == 280
    assert rows[3]["reserved_delta_cents"] == -4_400
    assert r.decision(CH, "QQA-E1").authorized_quantity == 2


@pytest.mark.parametrize("first_ok, filled", [("15:47", True), ("15:48", False)])
def test_q32_deadline_inclusive_and_sparse_records_never_extend(first_ok, filled):
    def quotes(lg):
        out = pkg(lg, et(S, "15:45"), ("2.40", "2.60"), ("2.40", "2.60"))           # A = 5.20 > L
        out += pkg(lg, et(S, first_ok), ("2.40", "2.50"), ("2.40", "2.50"))         # A = 5.00 <= L
        out += pkg(lg, et(N, "10:01"), ("2.60", "2.70"), ("2.60", "2.70"))
        return out                                                                   # no 15:46 record
    plans, src, c = _one_event([ad(Arm.CHALLENGER, limit="5.00", q=1)], quotes)
    r = run_replay(plans, src, c, run_id=RUN, mode=Mode.FIXTURE)
    d = r.decision(CH, "QQA-E1")
    if filled:
        assert d.entry_frame == et(S, "15:47") and d.primary_reason is PrimaryReason.FILLED_CLOSED
    else:
        assert d.primary_reason is PrimaryReason.LIMIT_EXPIRED and fills_of(r) == []
        exp = fills_of(r, BrokerEventKind.EXPIRE)
        assert len(exp) == 1 and exp[0].frame_end == et(S, "15:47")


def test_entry_needs_both_ask_sizes_at_least_q():
    def quotes(lg):
        return pkg(lg, et(S, "15:46"), ("2.40", "2.50", 50, 3), ("2.40", "2.50", 50, 50))
    plans, src, c = _one_event([ad(Arm.CHALLENGER, limit="5.00", q=4)], quotes)
    r = run_replay(plans, src, c, run_id=RUN, mode=Mode.FIXTURE)
    assert r.decision(CH, "QQA-E1").primary_reason is PrimaryReason.LIMIT_EXPIRED    # all-or-none


def test_concurrency_limit_same_issuer_policy():
    lg = legs("QQA", 950)
    quotes = pkg(lg, et(S, "15:46"), ("2.40", "2.50"), ("2.40", "2.50"))
    p1 = plan(RUN, "QQA-E1", "QQA", S, N, lg, [ad(Arm.CHALLENGER, limit="5.00", q=1)])
    p2 = plan(RUN, "QQA-E2", "QQA", S, N, lg, [ad(Arm.CHALLENGER, limit="5.00", q=1)])
    r = run_replay([p1, p2], source(quotes), cfg(), run_id=RUN, mode=Mode.FIXTURE)
    assert r.decision(CH, "QQA-E2").primary_reason is PrimaryReason.CONCURRENCY_LIMIT


def test_stress_variants_run_and_differ():
    fx = load_fixture("WF-0")
    base = replay(fx)
    fees = replay(fx, stress=StressVariant(fee_multiplier=D(2), name="fees_x2"))
    assert fees.invariant_failures == []
    assert fees.states[CH].realized_pnl_cents < base.states[CH].realized_pnl_cents
    delay = replay(fx, stress=StressVariant(fill_delay_frames=1, name="delay1"))
    # the order works one frame later: window (15:46, 15:48]; ALWAYS_BUY's 15:46 fill moves to 15:47 at 8.30
    assert delay.decision("THROUGH:ALWAYS_BUY", "WFZ-2025Q3").entry_frame == et(date(2025, 10, 27), "15:47")
    assert delay.decision("THROUGH:ALWAYS_BUY", "WFZ-2025Q3").entry_price == D("8.30")
    assert delay.decision("THROUGH:PRICE_ONLY", "WFZ-2025Q3").entry_price == D("8.20")   # 15:48 now in window
    assert delay.invariant_failures == []
    widen = replay(fx, stress=StressVariant(half_spread_widen=D("0.5"), name="widen50"))
    assert widen.invariant_failures == []
    assert widen.states["THROUGH:ALWAYS_BUY"].realized_pnl_cents < base.states["THROUGH:ALWAYS_BUY"].realized_pnl_cents
    excl = replay(fx, stress=StressVariant(exclude_issuers=("WFZ",), name="loo"))
    assert excl.decisions == [] and excl.journal_rows == []
    rc = replay(fx, stress=StressVariant(research_cost_multiplier=D(2)))
    assert rc.decision(RES, "WFZ-2025Q3").research_cost_usd == D("0.80")
