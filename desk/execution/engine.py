"""Replay engine (A8, sections 10.4-10.8, 18.4, 18.9): one chronological queue, governor, broker, journal.

Queue key: (timestamp, QueuePriority, event_id, policy, sequence, account_id). Priorities at one timestamp:
0 quote frame, 1 exit fills, 2 order expiries, 3 decisions / authorizations / exit reservations, 4 entry fills.
A decision at t sees cash folded from items with smaller keys only, so a later exit never funds an earlier entry
while exit proceeds at t are available to a decision at t. Fill outcomes are deterministic, so an authorized
order is pre-scanned at authorization and its ENTRY_FILL (+ RELEASE of the unused reservation) or its expiry is
enqueued at the right key; the same applies to exits at u.
"""
from __future__ import annotations

import heapq
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, time
from decimal import Decimal
from typing import Any

from desk.contracts import money
from desk.contracts.canonical import content_hash, dt_str, make_id, to_jsonable
from desk.contracts.canonical import intent_id as make_intent_id
from desk.contracts.clock import to_et
from desk.contracts.config import Config
from desk.contracts.enums import (
    Action,
    Arm,
    BrokerEventKind,
    Flag,
    JournalKind,
    Mode,
    Policy,
    PrimaryReason,
    QueuePriority,
    Side,
)
from desk.contracts.protocols import QuoteFrameSource
from desk.contracts.types import (
    AccountState,
    ArmDecision,
    Authorization,
    BrokerEvent,
    DecisionRecord,
    Deny,
    JournalEvent,
    OpportunityPlan,
    TradeIntent,
)
from desk.execution.broker import EntryOutcome, ExitOutcome, ReplayBroker
from desk.execution.governor import MandateGovernor
from desk.state.fold import Folder, allocate_basis
from desk.state.invariants import check_invariants
from desk.state.journal import InMemoryJournal, JournalConflict

_NAV_PRIORITY = 9   # after every economic item at the same instant (valuation only, never journaled)
R_PKG_Q = Decimal("1e-10")


@dataclass(frozen=True)
class StressVariant:
    fill_delay_frames: int = 0
    half_spread_widen: Decimal = Decimal(0)
    fee_multiplier: Decimal = Decimal(1)
    exclude_event_ids: tuple = ()
    exclude_issuers: tuple = ()
    research_cost_multiplier: Decimal = Decimal(1)
    name: str = "base"


@dataclass
class ReplayResult:
    run_id: str
    decisions: list[DecisionRecord]
    journal_rows: list[dict]
    fills: list[BrokerEvent]
    nav_rows: list[dict]
    event_rows: list[dict]
    structured_events: list[dict]
    journal_hash: str
    # extras (additive)
    mode: str = ""
    stress: StressVariant = field(default_factory=StressVariant)
    plans: list[OpportunityPlan] = field(default_factory=list)
    states: dict[str, AccountState] = field(default_factory=dict)
    invariant_failures: list[dict] = field(default_factory=list)
    halted_accounts: list[str] = field(default_factory=list)

    def journal_by_account(self) -> dict[str, list[dict]]:
        out: dict[str, list[dict]] = {}
        for r in self.journal_rows:
            out.setdefault(r["account_id"], []).append(r)
        return out

    def decision(self, account_id: str, event_id: str, policy: str | Policy | None = None) -> DecisionRecord:
        for d in self.decisions:
            if d.account_id == account_id and d.event_id == event_id and (policy is None or d.policy == policy):
                return d
        raise KeyError((account_id, event_id, policy))


# --------------------------------------------------------------------------- per-account / per-row runtime state
@dataclass
class _Account:
    account_id: str
    arm: Arm
    policy: str
    folder: Folder
    working: dict = field(default_factory=dict)    # position_key -> (issuer, policy)
    open: dict = field(default_factory=dict)       # position_key -> (issuer, policy)
    blocked: set = field(default_factory=set)      # issuers with an unresolved exit
    halted: bool = False
    marks: dict = field(default_factory=dict)      # position_key -> last valid package bid


@dataclass
class _Row:
    plan: OpportunityPlan
    account_id: str
    arm: Arm
    ad: ArmDecision | None
    reason: PrimaryReason | None = None
    flags: list = field(default_factory=list)
    intent: TradeIntent | None = None
    auth: Authorization | None = None
    entry: EntryOutcome | None = None
    filled: bool = False
    expired: bool = False
    entry_cost_cents: int = 0
    exit_auth: Authorization | None = None
    exit: ExitOutcome | None = None
    exit_quantity: int = 0
    exit_proceeds_cents: int = 0
    closed: bool = False
    unresolved: bool = False
    detail: str = ""

    @property
    def position_key(self) -> str:
        return f"{self.plan.event_id}|{Policy(self.plan.policy).value}"


def _policy_of(account_id: str) -> str:
    return account_id.split(":", 1)[0]


def _leg_ids(plan: OpportunityPlan) -> list[int]:
    return [leg.instrument_id for leg in plan.legs] if plan.legs else []


def _open_ts(plans: Sequence[OpportunityPlan]) -> datetime:
    t = min(p.t0 for p in plans).astimezone(UTC)
    return datetime.combine(t.date(), time(0, 0), tzinfo=UTC)


def _release_date(plan: OpportunityPlan, events_by_id: dict) -> date:
    ev = events_by_id.get(plan.event_id)
    if ev is not None:
        return ev.release_date
    if Policy(plan.policy) is Policy.RUNUP:
        return to_et(plan.u).date()
    return to_et(plan.t0).date()


def _pre_governor_reason(plan: OpportunityPlan, arm: Arm, ad: ArmDecision | None) -> PrimaryReason | None:
    """Reasons decided before the governor (exactly one per row; precedence matters)."""
    if arm is Arm.CASH:
        return PrimaryReason.CASH_ACCOUNT
    if plan.eligibility_reason is not None:
        return PrimaryReason(plan.eligibility_reason)
    if plan.schedule_revised and (ad is None or Action(ad.action) is Action.PASS):
        return PrimaryReason.VETO_SCHEDULE_REVISED   # BUY arms: the governor is the authority (VETO_SCHEDULE_REVISED)
    if ad is None:
        return PrimaryReason.INSUFFICIENT_SUPPORT
    if Action(ad.action) is Action.PASS:
        return PrimaryReason(ad.primary_reason) if ad.primary_reason else PrimaryReason.INSUFFICIENT_SUPPORT
    if plan.legs is None:
        return PrimaryReason.NO_DEFINITION
    if ad.limit is None or ad.limit <= 0:
        return PrimaryReason.PRICE_ABOVE_LIMIT
    return None


# --------------------------------------------------------------------------- the replay
def run_replay(plans: Sequence[OpportunityPlan], quotes: QuoteFrameSource, cfg: Config, *, run_id: str,
               mode: Mode | str, journal: Any = None, stress: StressVariant | None = None,
               stop_at: datetime | None = None, events: Iterable[Any] | None = None,
               docs: Any = None) -> ReplayResult:
    """Replay plans chronologically. `stop_at` processes only queue items with ts <= stop_at (restart tests);
    `events` (PlannedEvent) supplies release dates for event_rows; `docs` (a Repository) receives the
    opportunities, intents and broker_events collections (immutable, idempotent)."""
    stress = stress or StressVariant()
    journal = journal if journal is not None else InMemoryJournal()
    events_by_id = {e.event_id: e for e in (events or ())}
    fee_side: Decimal = cfg.mandate.fee_side_usd * Decimal(stress.fee_multiplier)
    governor = MandateGovernor(cfg, fee_side=fee_side)
    broker = ReplayBroker(quotes, cfg, run_id, fill_delay_frames=int(stress.fill_delay_frames),
                          half_spread_widen=Decimal(stress.half_spread_widen))
    start_cents = money.usd_to_cents_exact(cfg.mandate.starting_equity_usd)
    excl_ev, excl_iss = set(stress.exclude_event_ids), set(stress.exclude_issuers)
    plans = sorted((p for p in plans if p.event_id not in excl_ev and p.issuer not in excl_iss),
                   key=lambda p: (p.t0, p.event_id, Policy(p.policy).value))
    dropped: list[OpportunityPlan] = []
    seen_keys: set[tuple] = set()
    unique: list[OpportunityPlan] = []
    for p in plans:   # exactly one opportunity per (event, policy); later duplicates are dropped and logged
        k = (p.event_id, Policy(p.policy).value)
        (dropped if k in seen_keys else unique).append(p)
        seen_keys.add(k)
    plans = unique
    mode_s = Mode(mode).value if not isinstance(mode, str) else mode

    arms: dict[str, Arm] = {}
    for p in plans:
        for ad in p.arm_decisions:
            arms.setdefault(ad.account_id, Arm(ad.arm))
    accounts = {a: _Account(a, arms[a], _policy_of(a), Folder(a)) for a in sorted(arms)}

    structured: list[dict] = [{"type": "opportunity.duplicate_dropped", "ts": dt_str(p.t0), "event_id": p.event_id,
                               "policy": Policy(p.policy).value} for p in dropped]
    fills: list[BrokerEvent] = []
    rows: list[_Row] = []
    plan_by_key: dict[str, OpportunityPlan] = {}
    queue: list = []
    counter = [0]

    def push(ts: datetime, prio: int, plan: OpportunityPlan | None, seq: int, account_id: str, kind: str,
             payload: Any) -> None:
        counter[0] += 1
        ev_id = plan.event_id if plan else ""
        pol = Policy(plan.policy).value if plan else ""
        heapq.heappush(queue, (ts, int(prio), ev_id, pol, seq, account_id, counter[0], kind, payload))

    nav_grid: set[datetime] = set()

    def push_nav(ts: datetime) -> None:
        if ts not in nav_grid:
            nav_grid.add(ts)
            push(ts, _NAV_PRIORITY, None, 0, "", "nav", None)

    def append(acct: _Account, ev: JournalEvent) -> None:
        if acct.halted:
            return
        try:
            journal.append(ev)
        except JournalConflict as e:
            acct.halted = True
            structured.append({"type": "invariant.failed", "ts": dt_str(ev.ts), "invariant": "JOURNAL_CONFLICT",
                               "account_id": acct.account_id, "seq": acct.folder.last_seq, "detail": str(e)})
            return
        acct.folder.apply(ev)

    def jev(acct: _Account, event_id: str, ts: datetime, kind: JournalKind, **kw: Any) -> JournalEvent:
        return JournalEvent(event_id=event_id, run_id=run_id, account_id=acct.account_id, ts=ts, kind=kind, **kw)

    for aid in accounts:   # one ledger per run: refuse to mix another run's events into these accounts
        other = next((e.run_id for e in journal.events(aid) if e.run_id != run_id), None)
        if other is not None:
            raise ValueError(f"journal already holds run {other!r} for account {aid}; use a per-run journal "
                             f"(SqliteJournal(path, scope=run_id) or open_decision_store(run_id=...))")

    # OPEN_ACCOUNT at midnight UTC of the earliest plan t0's UTC date
    if plans:
        t_open = _open_ts(plans)
        for a in accounts.values():
            append(a, jev(a, make_id(run_id, a.account_id, "OPEN_ACCOUNT"), t_open, JournalKind.OPEN_ACCOUNT,
                          cash_delta_cents=start_cents, note="starting equity"))

    for p in plans:
        structured.append({"type": "opportunity.evaluated", "ts": dt_str(p.t0), "run_id": run_id,
                           "event_id": p.event_id, "issuer": p.issuer, "policy": Policy(p.policy).value,
                           "legs": [leg.raw_symbol for leg in p.legs] if p.legs else None,
                           "s0": to_jsonable(p.s0),
                           "timing_class": to_jsonable(p.snapshot.timing_class) if p.snapshot else None,
                           "eligibility_reason": to_jsonable(p.eligibility_reason),
                           "schedule_revised": p.schedule_revised})
        plan_by_key[f"{p.event_id}|{Policy(p.policy).value}"] = p
        ads = {ad.account_id: ad for ad in p.arm_decisions}
        for i, (aid, acct) in enumerate(accounts.items()):
            if acct.policy != Policy(p.policy).value:
                continue
            row = _Row(plan=p, account_id=aid, arm=acct.arm, ad=ads.get(aid))
            if row.ad is not None:
                row.flags = list(row.ad.flags)
            rows.append(row)
            push(p.t0, QueuePriority.DECISION, p, 0, aid, "decide", row)
        push_nav(p.t0)

    # ------------------------------------------------------------------ handlers
    def on_decide(acct: _Account, row: _Row, ts: datetime) -> None:
        p = row.plan
        pre = _pre_governor_reason(p, row.arm, row.ad)
        if pre is not None:
            row.reason = pre
            return
        ad = row.ad
        assert ad is not None and p.legs is not None
        deadline = broker.entry_frames(p.t0)[1]
        intent = TradeIntent(
            intent_id=make_intent_id(run_id, acct.account_id, p.event_id, p.policy, _leg_ids(p), "ENTRY"),
            account_id=acct.account_id, snapshot_id=p.snapshot.snapshot_id if p.snapshot else "",
            side=Side.BUY, quantity=int(ad.proposed_quantity), limit=ad.limit, expires_at=deadline)  # type: ignore
        row.intent = intent
        res = governor.authorize(intent, acct.folder.state(), issuer=p.issuer, policy=p.policy, arm=row.arm,
                                 schedule_revised=p.schedule_revised,
                                 open_keys=list(acct.working.values()) + list(acct.open.values()),
                                 blocked_issuers=sorted(acct.blocked), at=ts)
        if isinstance(res, Deny):
            row.reason, row.detail = res.reason, res.detail
            return
        row.auth = res
        append(acct, jev(acct, make_id(run_id, intent.intent_id, "RESERVE"), ts, JournalKind.RESERVE,
                         reserved_delta_cents=res.reserved_cents, position_key=row.position_key,
                         quantity=res.quantity, ref=intent.intent_id, issuer=p.issuer,
                         note=f"entry authorization; limit {to_jsonable(intent.limit)}"))
        acct.working[row.position_key] = (p.issuer, Policy(p.policy).value)
        out = broker.simulate_entry(res, p.legs, p.t0)
        row.entry = out
        if out.filled:
            push(out.frame_end, QueuePriority.ENTRY_FILL, p, 0, acct.account_id, "entry_fill", row)
        else:
            push(out.frame_end, QueuePriority.ORDER_EXPIRY, p, 0, acct.account_id, "entry_expire", row)

    def on_entry_fill(acct: _Account, row: _Row, ts: datetime) -> None:
        p, auth, out = row.plan, row.auth, row.entry
        assert auth is not None and out is not None and out.price is not None
        q = out.quantity
        cost = money.usd_to_cents_exact(money.entry_cost_usd(q, out.price, fee_side))
        fee = money.usd_to_cents_exact(q * fee_side)
        append(acct, jev(acct, out.event.broker_event_id, ts, JournalKind.ENTRY_FILL, cash_delta_cents=-cost,
                         reserved_delta_cents=-cost, position_key=row.position_key, quantity=q, price=out.price,
                         fee_cents=fee, ref=auth.intent.intent_id, issuer=p.issuer, legs=p.legs))
        unused = auth.reserved_cents - cost
        if unused > 0:
            append(acct, jev(acct, make_id(run_id, auth.intent.intent_id, "RELEASE_UNUSED"), ts,
                             JournalKind.RELEASE, reserved_delta_cents=-unused, position_key=row.position_key,
                             ref=auth.intent.intent_id, issuer=p.issuer, note="unused reservation"))
        fills.append(out.event)
        row.filled, row.entry_cost_cents = True, cost
        acct.working.pop(row.position_key, None)
        acct.open[row.position_key] = (p.issuer, Policy(p.policy).value)
        acct.marks.pop(row.position_key, None)
        push(max(p.u, ts), QueuePriority.DECISION, p, 1, acct.account_id, "exit_start", row)

    def on_entry_expire(acct: _Account, row: _Row, ts: datetime) -> None:
        auth, out = row.auth, row.entry
        assert auth is not None and out is not None
        append(acct, jev(acct, out.event.broker_event_id, ts, JournalKind.RELEASE,
                         reserved_delta_cents=-auth.reserved_cents, position_key=row.position_key,
                         ref=auth.intent.intent_id, issuer=row.plan.issuer, note="LIMIT_EXPIRED"))
        fills.append(out.event)
        row.expired = True
        acct.working.pop(row.position_key, None)

    def on_exit_start(acct: _Account, row: _Row, ts: datetime) -> None:
        p = row.plan
        assert p.legs is not None and row.entry is not None
        pos = next((x for x in acct.folder.state().positions if x.position_key == row.position_key), None)
        if pos is None or pos.quantity_open <= 0:
            return
        _, end = broker.exit_frames(p.u)
        intent = TradeIntent(
            intent_id=make_intent_id(run_id, acct.account_id, p.event_id, p.policy, _leg_ids(p), "EXIT"),
            account_id=acct.account_id, snapshot_id=p.snapshot.snapshot_id if p.snapshot else "",
            side=Side.SELL, quantity=pos.quantity_open, limit=Decimal(0), expires_at=end)
        res = governor.authorize(intent, acct.folder.state(), issuer=p.issuer, policy=p.policy, arm=row.arm,
                                 at=ts, position_key=row.position_key)
        if isinstance(res, Deny):
            return
        row.exit_auth = res
        append(acct, jev(acct, make_id(run_id, intent.intent_id, "EXIT_RESERVE"), ts, JournalKind.EXIT_RESERVE,
                         position_key=row.position_key, quantity=res.quantity, ref=intent.intent_id,
                         issuer=p.issuer, note="exit intent"))
        out = broker.simulate_exit(res, p.legs, p.u)
        row.exit = out
        for f in out.fills:
            push(f.frame_end, QueuePriority.EXIT_FILL, p, f.event.sequence, acct.account_id, "exit_fill", (row, f))
            push_nav(f.frame_end)
        if out.remaining > 0:
            push(out.window_end, QueuePriority.ORDER_EXPIRY, p, len(out.fills), acct.account_id,
                 "exit_unresolved", row)
            push_nav(out.window_end)

    def on_exit_fill(acct: _Account, payload: tuple, ts: datetime) -> None:
        row, f = payload
        proceeds = money.usd_to_cents_exact(money.exit_proceeds_usd(f.quantity, f.price, fee_side))
        fee = money.usd_to_cents_exact(f.quantity * fee_side)
        append(acct, jev(acct, f.event.broker_event_id, ts, JournalKind.EXIT_FILL, cash_delta_cents=proceeds,
                         position_key=row.position_key, quantity=f.quantity, price=f.price, fee_cents=fee,
                         ref=f.event.intent_id, issuer=row.plan.issuer))
        fills.append(f.event)
        row.exit_quantity += f.quantity
        row.exit_proceeds_cents += proceeds
        acct.marks[row.position_key] = f.price
        pos = next((x for x in acct.folder.state().positions if x.position_key == row.position_key), None)
        if pos is not None and pos.quantity_open == 0:
            row.closed = True
            acct.open.pop(row.position_key, None)

    def on_exit_unresolved(acct: _Account, row: _Row, ts: datetime) -> None:
        out = row.exit
        assert out is not None and out.unresolved_event is not None
        ev = out.unresolved_event
        append(acct, jev(acct, ev.broker_event_id, ts, JournalKind.EXIT_RELEASE, position_key=row.position_key,
                         quantity=out.remaining, ref=ev.intent_id, issuer=row.plan.issuer,
                         note="|".join(f.value for f in out.flags)))
        age = "" if out.last_valid_at is None else f"; last valid bid at {dt_str(out.last_valid_at)}"
        append(acct, jev(acct, make_id(run_id, ev.intent_id, "MARK", ts), ts, JournalKind.MARK,
                         position_key=row.position_key, quantity=out.remaining, price=out.last_valid_bid,
                         ref=ev.intent_id, issuer=row.plan.issuer, note=f"EXIT_UNRESOLVED{age}"))
        fills.append(ev)
        row.unresolved = True
        acct.blocked.add(row.plan.issuer)
        for fl in out.flags:
            if fl not in row.flags:
                row.flags.append(fl)

    nav_rows: list[dict] = []

    def on_nav(ts: datetime) -> None:
        for acct in accounts.values():
            st = acct.folder.state()
            inv = Decimal(0)
            complete = True
            for pos in st.open_positions:
                plan = plan_by_key.get(pos.position_key)
                bid = broker.package_bid(plan.legs, ts) if plan is not None and plan.legs else None
                if bid is None:
                    complete = False
                    bid = acct.marks.get(pos.position_key)
                else:
                    acct.marks[pos.position_key] = bid
                if bid is not None:
                    inv += pos.quantity_open * money.M * bid
            inv_c = money.usd_to_cents(inv)
            nav_rows.append({"account_id": acct.account_id, "ts": ts, "cash_cents": st.cash_cents,
                             "reserved_cents": st.reserved_cents, "inventory_bid_cents": inv_c,
                             "nav_cents": st.cash_cents + inv_c, "nav_complete": complete})

    handlers = {"decide": on_decide, "entry_fill": on_entry_fill, "entry_expire": on_entry_expire,
                "exit_start": on_exit_start, "exit_fill": on_exit_fill, "exit_unresolved": on_exit_unresolved}

    while queue:
        item = heapq.heappop(queue)
        ts, kind, aid, payload = item[0], item[7], item[5], item[8]
        if stop_at is not None and ts > stop_at:
            break
        if kind == "nav":
            on_nav(ts)
            continue
        acct = accounts[aid]
        if acct.halted:
            continue
        handlers[kind](acct, payload, ts)

    # ------------------------------------------------------------------ terminal rows
    research_mult = Decimal(stress.research_cost_multiplier)
    decisions: list[DecisionRecord] = []
    for row in rows:
        acct = accounts[row.account_id]
        p = row.plan
        if row.reason is None:
            if row.auth is None:
                row.reason = PrimaryReason.LIMIT_EXPIRED   # stopped run before the decision was processed
            elif row.expired or not row.filled:
                row.reason = PrimaryReason.LIMIT_EXPIRED
            elif row.closed:
                row.reason = PrimaryReason.FILLED_CLOSED
            else:
                row.reason = PrimaryReason.FILLED_OPEN
        pos_realized = 0
        fp = acct.folder.positions.get(row.position_key)
        if fp is not None and row.filled:
            pos_realized = fp.realized_cents
        research = (p.research_cost_usd * research_mult) if row.arm is Arm.RESEARCH else Decimal(0)
        ad = row.ad
        nav_complete = not (row.filled and not row.closed)
        decisions.append(DecisionRecord(
            run_id=run_id, account_id=row.account_id, arm=row.arm, policy=Policy(p.policy), event_id=p.event_id,
            issuer=p.issuer, partition=p.partition, snapshot_id=p.snapshot.snapshot_id if p.snapshot else None,
            v=ad.v if ad else None, limit=ad.limit if ad else None,
            proposed_quantity=int(ad.proposed_quantity) if ad else 0,
            authorized_quantity=row.auth.quantity if row.auth else 0,
            action=Action.BUY if row.auth is not None else Action.PASS, primary_reason=row.reason,
            flags=tuple(Flag(f) for f in row.flags),
            entry_frame=row.entry.frame_end if (row.entry and row.filled) else None,
            entry_price=row.entry.price if (row.entry and row.filled) else None,
            exit_quantity=row.exit_quantity, exit_proceeds_cents=row.exit_proceeds_cents,
            entry_cost_cents=row.entry_cost_cents, realized_pnl_cents=pos_realized, research_cost_usd=research,
            nav_complete=nav_complete))

    # ------------------------------------------------------------------ journal rows (from the store)
    journal_rows: list[dict] = []
    states: dict[str, AccountState] = {}
    for aid, acct in accounts.items():
        f = Folder(aid)
        for i, ev in enumerate(journal.events(aid), start=1):
            f.apply(ev)
            if ev.run_id != run_id:
                continue
            journal_rows.append({
                "seq": i, "event_id": ev.event_id, "run_id": ev.run_id, "account_id": ev.account_id, "ts": ev.ts,
                "kind": JournalKind(ev.kind).value, "cash_delta_cents": ev.cash_delta_cents,
                "reserved_delta_cents": ev.reserved_delta_cents, "position_key": ev.position_key,
                "quantity": ev.quantity, "price": ev.price, "fee_cents": ev.fee_cents, "ref": ev.ref,
                "issuer": ev.issuer, "note": ev.note, "cash_after_cents": f.cash_cents,
                "reserved_after_cents": f.reserved_cents})
        states[aid] = acct.folder.state(halted=acct.halted)

    # ------------------------------------------------------------------ event rows (18.4)
    event_rows = [_event_row(row, broker, cfg, fee_side, start_cents, research_mult, events_by_id)
                  for row in rows]

    # ------------------------------------------------------------------ structured events
    for be in fills:
        structured.append({"type": "order.filled" if be.kind == BrokerEventKind.FILL else "order.expired",
                           "ts": dt_str(be.frame_end), "intent_id": be.intent_id,
                           "broker_event_id": be.broker_event_id, "account_id": be.account_id,
                           "side": Side(be.side).value, "frame_end": dt_str(be.frame_end),
                           "price": to_jsonable(be.price), "quantity": be.quantity,
                           "flags": [Flag(x).value for x in be.flags]})
    for row, d in zip(rows, decisions):
        structured.append({"type": "decision.sealed", "ts": dt_str(row.plan.t0),
                           "snapshot_id": d.snapshot_id, "account_id": d.account_id, "arm": d.arm.value,
                           "event_id": d.event_id, "policy": d.policy.value, "V": to_jsonable(d.v),
                           "L": to_jsonable(d.limit), "q": d.authorized_quantity, "action": d.action.value,
                           "primary_reason": d.primary_reason.value, "detail": row.detail,
                           "flags": [f.value for f in d.flags]})
    last_nav = {r["account_id"]: r for r in nav_rows}
    for aid, st in states.items():
        nr = last_nav.get(aid)
        structured.append({"type": "account.folded", "ts": dt_str(nr["ts"]) if nr else None, "account_id": aid,
                           "seq": st.last_seq, "cash_cents": st.cash_cents, "reserved_cents": st.reserved_cents,
                           "nav_cents": nr["nav_cents"] if nr else st.cash_cents,
                           "nav_complete": nr["nav_complete"] if nr else True})

    if docs is not None:
        for p in plans:
            docs.put("opportunities", f"{run_id}|{p.event_id}|{Policy(p.policy).value}", to_jsonable(p))
        for row in rows:
            for a in (row.auth, row.exit_auth):
                if a is not None:
                    docs.put("intents", a.intent.intent_id, to_jsonable(a))
        for be in fills:
            docs.put("broker_events", be.broker_event_id, to_jsonable(be))

    failures = check_invariants({aid: [r for r in journal_rows if r["account_id"] == aid] for aid in accounts},
                                decisions, start_cents, states=states)
    for fl in failures:
        structured.append({"type": "invariant.failed", "ts": None, **fl})

    return ReplayResult(run_id=run_id, decisions=decisions, journal_rows=journal_rows, fills=fills,
                        nav_rows=nav_rows, event_rows=event_rows, structured_events=structured,
                        journal_hash=content_hash(journal_rows), mode=mode_s, stress=stress, plans=list(plans),
                        states=states, invariant_failures=failures,
                        halted_accounts=sorted(a for a, x in accounts.items() if x.halted))


def _event_row(row: _Row, broker: ReplayBroker, cfg: Config, fee_side: Decimal, start_cents: int,
               research_mult: Decimal, events_by_id: dict) -> dict:
    """One sized position as if admitted with full starting cash and no other positions (18.4)."""
    p = row.plan
    research_c = money.usd_to_cents(p.research_cost_usd * research_mult) if row.arm is Arm.RESEARCH else 0
    base = {"account_id": row.account_id, "arm": row.arm.value, "policy": Policy(p.policy).value,
            "event_id": p.event_id, "issuer": p.issuer, "release_date": _release_date(p, events_by_id),
            "admitted": False, "closed": True, "quantity": 0, "pnl_cents": 0, "research_cost_cents": research_c,
            "r_pkg": None}
    if _pre_governor_reason(p, row.arm, row.ad) is not None or p.schedule_revised:
        return base
    ad = row.ad
    assert ad is not None and p.legs is not None and ad.limit is not None
    q = min(int(ad.proposed_quantity),
            money.size_quantity(ad.limit, fee_side, cfg.mandate.target_premium_usd, cfg.mandate.position_cap_usd,
                                money.cents_to_usd(start_cents)))
    if q <= 0:
        return base
    deadline = broker.entry_frames(p.t0)[1]
    intent = TradeIntent(intent_id=f"event-row|{row.account_id}|{p.event_id}|{Policy(p.policy).value}",
                         account_id=row.account_id, snapshot_id="", side=Side.BUY, quantity=q, limit=ad.limit,
                         expires_at=deadline)
    auth = Authorization(intent=intent, quantity=q,
                         reserved_cents=money.usd_to_cents_exact(money.reservation_usd(q, ad.limit, fee_side)),
                         authorized_at=p.t0)
    entry = broker.simulate_entry(auth, p.legs, p.t0)
    out = dict(base, admitted=True)
    if not entry.filled or entry.price is None:
        return out
    cost = money.usd_to_cents_exact(money.entry_cost_usd(q, entry.price, fee_side))
    sell = TradeIntent(intent_id=intent.intent_id + "|EXIT", account_id=row.account_id, snapshot_id="",
                       side=Side.SELL, quantity=q, limit=Decimal(0), expires_at=p.u)
    ex = broker.simulate_exit(Authorization(intent=sell, quantity=q, reserved_cents=0, authorized_at=p.u),
                              p.legs, p.u)
    basis, q_rem, pnl = cost, q, 0
    for f in ex.fills:
        alloc = allocate_basis(basis, q_rem, f.quantity)
        pnl += money.usd_to_cents_exact(money.exit_proceeds_usd(f.quantity, f.price, fee_side)) - alloc
        basis -= alloc
        q_rem -= f.quantity
    r_pkg = None
    if ex.first_valid_bid is not None:
        r_pkg = money.package_return(ex.first_valid_bid, entry.price, fee_side).quantize(R_PKG_Q)
    out.update(closed=ex.remaining == 0, quantity=q, pnl_cents=pnl, r_pkg=r_pkg)
    return out
