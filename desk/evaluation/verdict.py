"""Ordered decision rubric (section 18.8). The first matching rule decides."""
from __future__ import annotations

from decimal import Decimal

from desk.contracts.enums import Arm, Verdict

MIN_CLOSED = 5


def trading_rule(*, complete: bool, closed_arm: int, closed_comparator: int, point: Decimal | None,
                 lo: Decimal | None, hi: Decimal | None, delta: Decimal, arm_economic_roi: Decimal | None,
                 sign_stable: bool, comparator: Arm | str | None = None) -> tuple[Verdict, int, str]:
    """(verdict, rule number 1..6, reason). See trading_verdict."""
    if not complete:
        return Verdict.INCOMPLETE, 1, "a required mark is missing in a compared arm"
    cash = comparator is not None and str(getattr(comparator, "value", comparator)) == Arm.CASH.value
    counts = (closed_arm,) if cash else (closed_arm, closed_comparator)
    if min(counts) < MIN_CLOSED:
        return Verdict.INCONCLUSIVE, 2, f"fewer than {MIN_CLOSED} closed positions ({', '.join(map(str, counts))})"
    if hi is not None and hi < delta:
        return Verdict.NO_ECONOMICALLY_MEANINGFUL_EDGE, 3, f"diagnostic upper bound {hi} < delta {delta}"
    if (lo is not None and lo > delta and arm_economic_roi is not None and arm_economic_roi > 0
            and sign_stable):
        return Verdict.EFFECT_ABOVE_DELTA, 4, "lower bound above delta, positive economic ROI, stable sign"
    if (point is not None and point >= delta and lo is not None and lo > 0 and sign_stable):
        return Verdict.POSITIVE_EFFECT_DIAGNOSTIC, 5, "point >= delta, lower bound > 0, stable sign"
    return Verdict.INCONCLUSIVE, 6, "no earlier rule matched"


def trading_verdict(*, complete: bool, closed_arm: int, closed_comparator: int, point: Decimal | None,
                    lo: Decimal | None, hi: Decimal | None, delta: Decimal, arm_economic_roi: Decimal | None,
                    sign_stable: bool, comparator: Arm | str | None = None) -> Verdict:
    """18.8 in order: INCOMPLETE; INCONCLUSIVE (< 5 closed, CASH comparator not counted); NO ECONOMICALLY
    MEANINGFUL EDGE (hi < delta); EFFECT ABOVE delta (lo > delta, arm ROI > 0, sign stable); POSITIVE EFFECT
    (diagnostic) (point >= delta, lo > 0, sign stable); else INCONCLUSIVE.

    point = chronological incremental economic ROI (pp); lo/hi = paired event-level bootstrap bounds (pp of C0).
    """
    return trading_rule(complete=complete, closed_arm=closed_arm, closed_comparator=closed_comparator,
                        point=point, lo=lo, hi=hi, delta=delta, arm_economic_roi=arm_economic_roi,
                        sign_stable=sign_stable, comparator=comparator)[0]


def forecast_verdict(lo: Decimal | None, hi: Decimal | None) -> Verdict:
    """H4 on the paired WIS difference (agent minus baseline): hi < 0 EVIDENCE; lo > 0 NO EVIDENCE."""
    if hi is not None and hi < 0:
        return Verdict.EVIDENCE
    if lo is not None and lo > 0:
        return Verdict.NO_EVIDENCE
    return Verdict.INCONCLUSIVE


def h5_verdict(*_: object, **__: object) -> Verdict:
    """H5 is NOT PROMOTED on Saturday by construction: criterion 4 needs >= 10 prospective events (8.5)."""
    return Verdict.NOT_PROMOTED


def sign_stable(base_point: Decimal | None, variant_points: list[Decimal | None]) -> bool:
    """True only when every variant point exists and has the same strict sign as the base point."""
    if base_point is None or base_point == 0 or not variant_points:
        return False
    pos = base_point > 0
    return all(v is not None and v != 0 and (v > 0) == pos for v in variant_points)
