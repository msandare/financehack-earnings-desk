"""Enumerations shared by every ticket (A0 owns; additive-only after 11:45).

All enums are StrEnum so their canonical JSON form is their value.
"""
from __future__ import annotations

from enum import IntEnum, StrEnum


class Policy(StrEnum):
    RUNUP = "RUNUP"
    THROUGH = "THROUGH"


class Arm(StrEnum):
    CASH = "CASH"
    ALWAYS_BUY = "ALWAYS_BUY"
    PRICE_ONLY = "PRICE_ONLY"
    CHALLENGER = "CHALLENGER"
    RESEARCH = "RESEARCH"
    # Shadow selection accounts (section 8.5), THROUGH only
    ALWAYS_BUY_SHARED = "ALWAYS_BUY_SHARED"
    HIST_GATED = "HIST_GATED"
    AGENT_GATED = "AGENT_GATED"
    # Shadow short premium (P1, section 11.5)
    SHORT_FLY_ALL = "SHORT_FLY_ALL"
    SHORT_FLY_LOW = "SHORT_FLY_LOW"


FUNDED_ARMS: tuple[Arm, ...] = (Arm.CASH, Arm.ALWAYS_BUY, Arm.PRICE_ONLY, Arm.CHALLENGER, Arm.RESEARCH)
SHADOW_SELECTION_ARMS: tuple[Arm, ...] = (Arm.ALWAYS_BUY_SHARED, Arm.HIST_GATED, Arm.AGENT_GATED)


class Mode(StrEnum):
    FIXTURE = "FIXTURE"
    HISTORICAL = "HISTORICAL"
    FORWARD_SHADOW = "FORWARD_SHADOW"
    EXTERNAL_PAPER = "EXTERNAL_PAPER"


class TimingClass(StrEnum):
    """Release-time evidence class (section 3.4)."""
    CONFIRMED = "CONFIRMED"
    INFERRED = "INFERRED"
    UNCONFIRMED = "UNCONFIRMED"


class ReleaseClass(StrEnum):
    """Release session class (section 3.2, 3.6)."""
    AMC = "AMC"
    BMO = "BMO"
    INTRADAY = "INTRADAY"
    OFF_SESSION = "OFF_SESSION"


class Partition(StrEnum):
    TRAIN = "train"
    VALIDATION = "validation"
    TEST = "test"
    SHARED = "shared"          # broader forecast cohort (8.2), never funded
    PROSPECTIVE = "prospective"
    FIXTURE = "fixture"


class Side(StrEnum):
    BUY = "BUY"
    SELL = "SELL"


class Action(StrEnum):
    BUY = "BUY"
    PASS = "PASS"


class PrimaryReason(StrEnum):
    """Exactly one per (run, account, event, policy) row (section 11.3)."""
    # Eligibility
    NO_ADVANCE_SCHEDULE = "NO_ADVANCE_SCHEDULE"
    SESSION_UNSUPPORTED = "SESSION_UNSUPPORTED"
    NO_DEFINITION = "NO_DEFINITION"
    NONSTANDARD_DELIVERABLE = "NONSTANDARD_DELIVERABLE"
    NO_EXPIRY = "NO_EXPIRY"
    NO_SPOT = "NO_SPOT"
    NO_MATCHED_FRAME = "NO_MATCHED_FRAME"
    EXCESS_SPREAD = "EXCESS_SPREAD"
    UNAFFORDABLE = "UNAFFORDABLE"
    # Model
    INSUFFICIENT_SUPPORT = "INSUFFICIENT_SUPPORT"
    # Decision
    PRICE_ABOVE_LIMIT = "PRICE_ABOVE_LIMIT"
    VETO_SCHEDULE_REVISED = "VETO_SCHEDULE_REVISED"
    VETO_TIMING_UNRESOLVED = "VETO_TIMING_UNRESOLVED"
    CONCURRENCY_LIMIT = "CONCURRENCY_LIMIT"
    CASH_ACCOUNT = "CASH_ACCOUNT"
    # Execution
    LIMIT_EXPIRED = "LIMIT_EXPIRED"
    FILLED_CLOSED = "FILLED_CLOSED"
    FILLED_OPEN = "FILLED_OPEN"
    # Shadow butterfly only (P1)
    NO_WING = "NO_WING"


class Flag(StrEnum):
    """Diagnostic flags; may stack (section 11.3)."""
    INFERRED_TIMING = "INFERRED_TIMING"
    TIMING_MISMATCH = "TIMING_MISMATCH"
    RESEARCH_LATE = "RESEARCH_LATE"
    NO_FEATURE_SUPPORT = "NO_FEATURE_SUPPORT"
    SOURCE_UNAVAILABLE = "SOURCE_UNAVAILABLE"
    NO_MATCH = "NO_MATCH"
    ZERO_BID_LEG = "ZERO_BID_LEG"
    CONTAMINATION_POSSIBLE = "CONTAMINATION_POSSIBLE"
    INJECTION_SUSPECT = "INJECTION_SUSPECT"
    CORPORATE_ACTION = "CORPORATE_ACTION"
    LABEL_ZERO_LEG = "LABEL_ZERO_LEG"
    ASK_ABOVE_LIMIT_AT_T0 = "ASK_ABOVE_LIMIT_AT_T0"
    OFF_SESSION = "OFF_SESSION"
    COLLATERAL_SHORTFALL = "COLLATERAL_SHORTFALL"
    MISSING_EXIT = "MISSING_EXIT"
    EXIT_UNRESOLVED = "EXIT_UNRESOLVED"
    SYNTHETIC = "SYNTHETIC"


class ResearchStatus(StrEnum):
    COMPLETE = "COMPLETE"
    RESEARCH_LATE = "RESEARCH_LATE"
    SOURCE_UNAVAILABLE = "SOURCE_UNAVAILABLE"
    NO_MATCH = "NO_MATCH"
    UNKNOWN = "UNKNOWN"
    NOT_RUN = "NOT_RUN"


class AvailabilityBasis(StrEnum):
    FORWARD = "FORWARD"
    RECONSTRUCTED = "RECONSTRUCTED"
    RECONSTRUCTED_WEB = "RECONSTRUCTED_WEB"
    DATE_ONLY = "DATE_ONLY"
    SYNTHETIC = "SYNTHETIC"


class LegQuoteStatus(StrEnum):
    OK = "OK"                     # admissible: bid > 0, ask >= bid, sizes > 0, not crossed
    ZERO_BID = "ZERO_BID"         # shown bid 0 with bid size 0: no modeled buyer (10.4)
    INADMISSIBLE = "INADMISSIBLE"  # any other invalid book


class OrderState(StrEnum):
    PROPOSED = "PROPOSED"
    AUTHORIZED = "AUTHORIZED"
    WORKING = "WORKING"
    FILLED = "FILLED"
    EXPIRED = "EXPIRED"
    REJECTED = "REJECTED"


class BrokerEventKind(StrEnum):
    FILL = "FILL"
    EXPIRE = "EXPIRE"
    REJECT = "REJECT"


class JournalKind(StrEnum):
    """Economic and lifecycle journal events. cash_delta is non-zero only on OPEN_ACCOUNT and fills."""
    OPEN_ACCOUNT = "OPEN_ACCOUNT"     # cash += starting equity
    RESERVE = "RESERVE"               # reserved += amount (entry authorization)
    RELEASE = "RELEASE"               # reserved -= amount (unused reservation, expiry)
    ENTRY_FILL = "ENTRY_FILL"         # cash -= q*M*A + q*F_side; reserved -= same; position opens
    EXIT_RESERVE = "EXIT_RESERVE"     # position qty reserved for a SELL intent (no cash)
    EXIT_RELEASE = "EXIT_RELEASE"     # unreserve qty not sold (no cash)
    EXIT_FILL = "EXIT_FILL"           # cash += qk*M*B - qk*F_side; position qty -= qk
    MARK = "MARK"                     # bid mark of an open position (no cash)


class QueuePriority(IntEnum):
    """Same-timestamp ordering of the per-account event queue (section 10.8)."""
    QUOTE_FRAME = 0
    EXIT_FILL = 1
    ORDER_EXPIRY = 2
    DECISION = 3        # schedule refresh, decisions and authorizations
    ENTRY_FILL = 4


class LabelKind(StrEnum):
    EXIT_BID = "EXIT_BID"         # y = B_exit / P0
    REACTION_MOVE = "REACTION_MOVE"  # m = |close(N)/close(S) - 1|
    PNL = "PNL"


class ForecastSource(StrEnum):
    AGENT = "AGENT"
    HIST_BASELINE = "HIST_BASELINE"


class ForecastStatus(StrEnum):
    OK = "OK"
    ABSTAIN = "ABSTAIN"
    INVALID = "INVALID"


class Contamination(StrEnum):
    NONE = "NONE"
    POSSIBLE = "POSSIBLE"


class Verdict(StrEnum):
    """Ordered decision rubric outcomes (section 18.8)."""
    INCOMPLETE = "INCOMPLETE"
    INCONCLUSIVE = "INCONCLUSIVE"
    NO_ECONOMICALLY_MEANINGFUL_EDGE = "NO ECONOMICALLY MEANINGFUL EDGE"
    EFFECT_ABOVE_DELTA = "EFFECT ABOVE δ"
    POSITIVE_EFFECT_DIAGNOSTIC = "POSITIVE EFFECT (diagnostic)"
    # H4 forecast verdicts
    EVIDENCE = "EVIDENCE"
    NO_EVIDENCE = "NO EVIDENCE"
    # H5
    NOT_PROMOTED = "NOT PROMOTED"
