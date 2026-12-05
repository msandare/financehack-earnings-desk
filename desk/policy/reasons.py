"""Reason codes used by A4/A5, backed by the A0 enums (desk.contracts.enums, section 11.3).

Every PrimaryReason / Flag constant here IS the A0 enum member. Codes A0 does not (yet) define are kept as
internal strings and mapped onto an A0 PrimaryReason before they reach an ArmDecision (see CONTRACT_REQUESTS.md):
  NON_POSITIVE_LIMIT  -> PRICE_ABOVE_LIMIT (L <= 0: the ask is necessarily above the limit)
  INVALID_FORECAST    -> INSUFFICIENT_SUPPORT
  LABEL_NOT_AVAILABLE -> INSUFFICIENT_SUPPORT
"""
from desk.contracts.enums import Flag, PrimaryReason

# Eligibility (terminal)
NO_ADVANCE_SCHEDULE = PrimaryReason.NO_ADVANCE_SCHEDULE
SESSION_UNSUPPORTED = PrimaryReason.SESSION_UNSUPPORTED
NO_DEFINITION = PrimaryReason.NO_DEFINITION
NONSTANDARD_DELIVERABLE = PrimaryReason.NONSTANDARD_DELIVERABLE
NO_EXPIRY = PrimaryReason.NO_EXPIRY
NO_SPOT = PrimaryReason.NO_SPOT
NO_MATCHED_FRAME = PrimaryReason.NO_MATCHED_FRAME
EXCESS_SPREAD = PrimaryReason.EXCESS_SPREAD
UNAFFORDABLE = PrimaryReason.UNAFFORDABLE

# Model (terminal)
INSUFFICIENT_SUPPORT = PrimaryReason.INSUFFICIENT_SUPPORT

# Decision (terminal)
PRICE_ABOVE_LIMIT = PrimaryReason.PRICE_ABOVE_LIMIT
VETO_SCHEDULE_REVISED = PrimaryReason.VETO_SCHEDULE_REVISED
VETO_TIMING_UNRESOLVED = PrimaryReason.VETO_TIMING_UNRESOLVED
CASH_ACCOUNT = PrimaryReason.CASH_ACCOUNT

# Internal-only codes (not in A0's PrimaryReason; mapped by to_primary())
NON_POSITIVE_LIMIT = "NON_POSITIVE_LIMIT"      # L <= 0 (7.4 "pass with a reason")
INVALID_FORECAST = "INVALID_FORECAST"          # NaN / negative / non-finite V (7.8)
LABEL_NOT_AVAILABLE = "LABEL_NOT_AVAILABLE"    # frozen artifact's label cutoff is not before t0
UNSUPPORTED = "UNSUPPORTED"

_INTERNAL_TO_PRIMARY = {
    NON_POSITIVE_LIMIT: PrimaryReason.PRICE_ABOVE_LIMIT,
    INVALID_FORECAST: PrimaryReason.INSUFFICIENT_SUPPORT,
    LABEL_NOT_AVAILABLE: PrimaryReason.INSUFFICIENT_SUPPORT,
    UNSUPPORTED: PrimaryReason.INSUFFICIENT_SUPPORT,
    "NO_FEATURE_SUPPORT": PrimaryReason.INSUFFICIENT_SUPPORT,
}


def to_primary(code) -> PrimaryReason:
    """Map any A4/A5 reason code onto A0's PrimaryReason (exactly one per row)."""
    if isinstance(code, PrimaryReason):
        return code
    if code in _INTERNAL_TO_PRIMARY:
        return _INTERNAL_TO_PRIMARY[code]
    return PrimaryReason(str(code))


# Diagnostic flags (stackable)
INFERRED_TIMING = Flag.INFERRED_TIMING
RESEARCH_LATE = Flag.RESEARCH_LATE
NO_FEATURE_SUPPORT = Flag.NO_FEATURE_SUPPORT
SOURCE_UNAVAILABLE = Flag.SOURCE_UNAVAILABLE
INJECTION_SUSPECT = Flag.INJECTION_SUSPECT
ASK_ABOVE_LIMIT_AT_T0 = Flag.ASK_ABOVE_LIMIT_AT_T0
OFF_SESSION = Flag.OFF_SESSION
LABEL_ZERO_LEG = Flag.LABEL_ZERO_LEG
SYNTHETIC = Flag.SYNTHETIC

# Strike skip reasons (7.1 step 2), recorded in OpportunityPlan.skipped_strikes as "<K>:<reason>[:<leg>]"
SKIP_MISSING_LEG = "MISSING_LEG"               # call or put absent at this strike/expiry
SKIP_NO_QUOTE = "NO_QUOTE"                     # no admissible quote record at the t0 frame
SKIP_BID_NOT_POSITIVE = "BID_NOT_POSITIVE"
SKIP_ASK_BELOW_BID = "ASK_BELOW_BID"
SKIP_SIZE_ZERO = "SIZE_ZERO"

# Research vetoes (9.6)
VETO_REASON_MAP = {
    "SCHEDULE_REVISED": VETO_SCHEDULE_REVISED,
    "VETO_SCHEDULE_REVISED": VETO_SCHEDULE_REVISED,
    "TIMING_UNRESOLVED": VETO_TIMING_UNRESOLVED,
    "VETO_TIMING_UNRESOLVED": VETO_TIMING_UNRESOLVED,
}

# Internal selection diagnostic (0.08 < s0 <= 0.25: label recorded, not funded). Never put on a plan.
LABEL_SPREAD_ONLY = "LABEL_SPREAD_ONLY"
