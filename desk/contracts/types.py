"""Core record types (section 5.2 plus the types it references). A0 owns; other tickets import, never redefine.

Conventions: all datetimes are timezone-aware UTC; prices are Decimal USD per share; cash is int cents.
v1 contracts are additive-only after 11:45 (new optional fields go at the end with defaults).
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal
from typing import Literal

from desk.contracts.enums import (
    Action, Arm, AvailabilityBasis, BrokerEventKind, Contamination, Flag, ForecastSource, ForecastStatus,
    JournalKind, LegQuoteStatus, Mode, Partition, Policy, PrimaryReason, ReleaseClass, Side, TimingClass,
)

# --------------------------------------------------------------------------- instruments and quotes


@dataclass(frozen=True)
class Leg:
    raw_symbol: str            # OCC symbol exactly as provided, padding spaces kept
    instrument_id: int         # provider id; valid only inside its definition interval
    right: Literal["C", "P"]
    strike: Decimal
    expiration: date
    multiplier: int            # must equal 100 after deliverable verification


@dataclass(frozen=True)
class LegQuote:
    """One leg's quote at a minute boundary, after A2 applies the 6.4 carry-forward rules."""
    instrument_id: int
    frame_end: datetime        # boundary k (UTC)
    bid: Decimal | None
    ask: Decimal | None
    bid_size: int
    ask_size: int
    record_ts: datetime        # ts_recv of the record carried to this boundary
    status: LegQuoteStatus


@dataclass(frozen=True)
class PackageQuote:
    frame_end: datetime        # interval end (provider ts_recv), UTC
    bid: Decimal               # sum of leg bids, USD per share
    ask: Decimal               # sum of leg asks, USD per share
    bid_size: int              # min of leg bid sizes, contracts
    ask_size: int              # min of leg ask sizes, contracts
    time_since_last_record_s: int  # since the staler leg's last observed record; not quote age


@dataclass(frozen=True)
class SpotQuote:
    issuer: str
    ts: datetime
    bid: Decimal
    ask: Decimal
    mid: Decimal
    feed: str = "sip"


# --------------------------------------------------------------------------- events and timing


@dataclass(frozen=True)
class PlannedEvent:
    """Decision-side event row (sections 3.6, 11.2). A1 writes; the replay schedules from it."""
    event_id: str              # e.g. "NXPI-2025Q3"
    issuer: str
    fiscal_period: str
    release_date: date         # planned calendar date of the release
    planned_class: ReleaseClass
    planned_s: date            # decision session S
    planned_n: date            # reaction session N
    timing_class: TimingClass
    notice_id: str | None
    notice_available_at: datetime | None
    partition: Partition
    runup_s_minus_3: date | None = None   # S-3 on the exchange calendar (RUNUP entry session)
    session_flags: tuple[Flag, ...] = ()
    unsupported_policies: tuple[Policy, ...] = ()   # SESSION_UNSUPPORTED (early close etc.)


@dataclass(frozen=True)
class ActualRelease:
    """Evaluator-side realized release (section 3.6)."""
    event_id: str
    actual_r: datetime
    actual_class: ReleaseClass
    actual_n: date


# --------------------------------------------------------------------------- decision snapshot and intents


@dataclass(frozen=True)
class DecisionSnapshot:
    snapshot_id: str           # sha256 of the canonical serialization (snapshot_id excluded)
    run_id: str
    mode: Mode
    event_id: str
    policy: Policy
    t0: datetime
    legs: tuple[Leg, Leg]      # (call, put)
    spot_mid: Decimal
    a0: Decimal
    b0: Decimal
    p0: Decimal                # (a0 + b0) / 2
    im0: Decimal               # p0 / spot_mid
    hist_move: Decimal | None  # mean |reaction move| of prior releases (section 7.5)
    ratio: Decimal | None      # hist_move / im0
    timing_class: TimingClass
    research_status: str       # ResearchStatus value
    evidence_ids: tuple[str, ...]
    forecasts: dict            # arm value -> exit-bid forecast V (Decimal, USD/share) or an Unsupported reason str
    model_ids: dict            # arm value -> frozen model artifact id


@dataclass(frozen=True)
class TradeIntent:
    intent_id: str             # canonical.intent_id(run_id, account_id, event_id, policy, leg_ids, "ENTRY"|"EXIT")
    account_id: str
    snapshot_id: str
    side: Side
    quantity: int              # integer packages (proposed upper bound for BUY; owned qty for SELL)
    limit: Decimal             # USD per share for the package (SELL: 0 = hit the bid)
    expires_at: datetime


@dataclass(frozen=True)
class Forecast:
    model_id: str
    value: Decimal             # V, USD per share


@dataclass(frozen=True)
class Unsupported:
    model_id: str
    reason: PrimaryReason | Flag


@dataclass(frozen=True)
class ArmDecision:
    """One account's decision for one (event, policy) at t0. A5 produces; the replay engine consumes."""
    account_id: str            # account_id_for(policy, arm)
    arm: Arm
    action: Action
    v: Decimal | None          # forecast exit value V (None for CASH/ALWAYS_BUY/unsupported)
    limit: Decimal | None      # L (None when PASS before pricing)
    proposed_quantity: int     # q from size_quantity with cash_avail = C_pos (governor re-sizes with real cash)
    primary_reason: PrimaryReason | None   # required when action == PASS
    flags: tuple[Flag, ...] = ()
    model_id: str | None = None


@dataclass(frozen=True)
class OpportunityPlan:
    """Everything the replay engine needs for one (event, policy). A5 produces (also for Train/Val labels)."""
    run_id: str
    event_id: str
    issuer: str
    policy: Policy
    partition: Partition
    t0: datetime
    u: datetime                # target exit instant
    schedule_refresh_at: datetime   # t0 - 60 s
    legs: tuple[Leg, Leg] | None    # None when ineligible before contract selection
    s0: Decimal | None              # package spread at t0 / P0
    p0: Decimal | None
    a0: Decimal | None
    snapshot: DecisionSnapshot | None
    arm_decisions: tuple[ArmDecision, ...]
    eligibility_reason: PrimaryReason | None = None   # set when the opportunity itself is ineligible
    skipped_strikes: tuple[str, ...] = ()
    flags: tuple[Flag, ...] = ()
    research_cost_usd: Decimal = Decimal("0")       # billed to the RESEARCH account of this policy
    schedule_revised: bool = False                  # result of the t0 - 60 s refresh (VETO_SCHEDULE_REVISED)
    release_date: date | None = None                # planned release date (bootstrap cluster key, 18.8)


def account_id_for(policy: Policy, arm: Arm) -> str:
    return f"{Policy(policy).value}:{Arm(arm).value}"


# --------------------------------------------------------------------------- governor, broker, journal


@dataclass(frozen=True)
class Authorization:
    intent: TradeIntent
    quantity: int
    reserved_cents: int
    authorized_at: datetime


@dataclass(frozen=True)
class Deny:
    intent_id: str
    reason: PrimaryReason
    at: datetime
    detail: str = ""


@dataclass(frozen=True)
class BrokerEvent:
    broker_event_id: str       # canonical.broker_event_id(run_id, intent_id, frame_end, sequence)
    intent_id: str
    account_id: str
    kind: BrokerEventKind
    side: Side
    frame_end: datetime
    quantity: int
    price: Decimal | None      # package price (A for BUY, B for SELL), USD/share
    sequence: int
    flags: tuple[Flag, ...] = ()


@dataclass(frozen=True)
class JournalEvent:
    """Append-only economic/lifecycle event. Balances are a fold of these (section 10.5)."""
    event_id: str              # deterministic; broker_event_id for fills
    run_id: str
    account_id: str
    ts: datetime
    kind: JournalKind
    cash_delta_cents: int = 0
    reserved_delta_cents: int = 0
    position_key: str | None = None     # f"{event_id}|{policy}" of the opportunity
    quantity: int = 0                    # packages filled / reserved / marked
    price: Decimal | None = None         # package price per share
    fee_cents: int = 0                   # fees included in cash_delta (informational)
    ref: str | None = None               # intent_id or broker_event_id
    issuer: str | None = None
    legs: tuple[Leg, Leg] | None = None  # on ENTRY_FILL only
    note: str = ""


@dataclass(frozen=True)
class AppendResult:
    event_id: str
    seq: int
    status: Literal["APPENDED", "DUPLICATE"]


@dataclass(frozen=True)
class Position:
    position_key: str
    issuer: str | None
    quantity_open: int
    quantity_reserved_for_exit: int
    cost_basis_cents: int            # remaining (premium + entry fees) of open packages
    entry_price: Decimal | None
    mark_bid: Decimal | None = None  # last valid package bid
    mark_at: datetime | None = None


@dataclass(frozen=True)
class AccountState:
    account_id: str
    starting_cents: int
    cash_cents: int
    reserved_cents: int
    realized_pnl_cents: int
    positions: tuple[Position, ...]
    last_seq: int
    halted: bool = False

    @property
    def available_cents(self) -> int:
        return self.cash_cents - self.reserved_cents

    @property
    def open_cost_basis_cents(self) -> int:
        return sum(p.cost_basis_cents for p in self.positions if p.quantity_open > 0)

    @property
    def open_positions(self) -> tuple[Position, ...]:
        return tuple(p for p in self.positions if p.quantity_open > 0)


# --------------------------------------------------------------------------- per-row decision output


@dataclass(frozen=True)
class DecisionRecord:
    """One row per (run, account, event, policy): decisions.parquet / decisions.csv (16.3)."""
    run_id: str
    account_id: str
    arm: Arm
    policy: Policy
    event_id: str
    issuer: str
    partition: Partition
    snapshot_id: str | None
    v: Decimal | None
    limit: Decimal | None
    proposed_quantity: int
    authorized_quantity: int
    action: Action
    primary_reason: PrimaryReason
    flags: tuple[Flag, ...]
    entry_frame: datetime | None
    entry_price: Decimal | None
    exit_quantity: int
    exit_proceeds_cents: int
    entry_cost_cents: int
    realized_pnl_cents: int
    research_cost_usd: Decimal
    nav_complete: bool
    detail: str = ""                    # free-text detail for the primary reason (e.g. which limit denied)


# --------------------------------------------------------------------------- outcome side (evaluator only)


@dataclass(frozen=True)
class Label:
    """Outcome-store label (sections 4.6, 7.2). Written only by A9."""
    event_id: str
    policy: Policy
    partition: Partition
    issuer: str
    legs: tuple[Leg, Leg] | None
    p0: Decimal | None
    s0: Decimal | None
    b_exit: Decimal | None
    y: Decimal | None                  # B_exit / P0
    y_available_at: datetime | None    # end of the exit frame
    exit_frame_end: datetime | None
    m: Decimal | None                  # |close(N)/close(S) - 1|
    m_available_at: datetime | None    # 16:00 ET close of N
    flags: tuple[Flag, ...] = ()
    hist_ratio: Decimal | None = None  # rho copied from the opportunity (features only)
    im0: Decimal | None = None


@dataclass(frozen=True)
class ReleasedLabel:
    """Row of the released-labels file A9 writes for A4's trainer (decision side reads this, nothing else)."""
    event_id: str
    policy: Policy
    partition: Partition
    issuer: str
    y: Decimal | None
    y_available_at: datetime | None
    m: Decimal | None
    m_available_at: datetime | None
    p0: Decimal | None
    s0: Decimal | None
    flags: tuple[Flag, ...] = ()


# --------------------------------------------------------------------------- forecasts (section 8.3)


@dataclass(frozen=True)
class MoveForecast:
    forecast_id: str
    event_id: str
    source: ForecastSource
    issued_at: datetime                 # t_f, or the issuance time for prospective events
    quantiles: dict                     # keys "0.10","0.25","0.50","0.75","0.90" -> Decimal (decimal returns)
    p_exceed: Decimal | None            # P(m > im_f), optional
    im_f: Decimal | None                # benchmark at issuance
    evidence_ids: tuple[str, ...]
    model_id: str
    prompt_hash: str
    contamination: Contamination
    cost_usd: Decimal
    status: ForecastStatus


QUANTILE_KEYS: tuple[str, ...] = ("0.10", "0.25", "0.50", "0.75", "0.90")


# --------------------------------------------------------------------------- sources (section 4.3)


@dataclass(frozen=True)
class SourceVersion:
    source_version_id: str
    issuer: str
    kind: str
    url: str | None
    source_public_at: datetime | None
    first_observed_at: datetime | None
    retrieved_at: datetime | None
    available_at: datetime | None       # None = unavailable to strict runs
    timestamp_precision: Literal["second", "minute", "date"]
    content_hash: str
    original_hash: str
    availability_basis: AvailabilityBasis
    supersedes: str | None = None


# --------------------------------------------------------------------------- run card


@dataclass(frozen=True)
class RunCard:
    run_id: str
    mode: Mode
    created_at: datetime
    git_sha: str
    config_hash: str
    data_manifest_hash: str | None
    model_artifact_ids: dict
    adapters: dict                      # name -> {"impl": ..., "durable": bool}
    provider_costs_usd: dict
    sponsors: dict = field(default_factory=dict)
    sealed_hashes: dict = field(default_factory=dict)
    sealed_at: datetime | None = None
    notes: str = ""
