"""Outcome labels (sections 4.6, 7.2, 8.1). Written only by A9 to the outcome store.

y = B_exit / P0 where B_exit is the reference one-package liquidation bid: the sum of the selected legs' bids at
the first minute boundary strictly after u where both legs have a quote (OK, or ZERO_BID recorded at 0 with
LABEL_ZERO_LEG). Nothing admissible within exit_retry_minutes -> MISSING_EXIT, y None (never imputed).
m = |close(N) / close(S) - 1| from split-adjusted daily closes; available at 16:00 ET on N.
"""
from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import replace
from datetime import datetime, timedelta
from decimal import ROUND_HALF_EVEN, Decimal
from pathlib import Path

from desk.contracts.canonical import to_jsonable
from desk.contracts.clock import et, next_minute_boundary_after
from desk.contracts.codec import from_dict
from desk.contracts.enums import Flag, LabelKind, LegQuoteStatus, Partition, ReleaseClass
from desk.contracts.released import read_released_labels, released_labels_path, write_released_labels
from desk.contracts.types import ActualRelease, Label, OpportunityPlan, PlannedEvent, ReleasedLabel

Q10 = Decimal("1E-10")
LABELS = "labels"


def _q10(x: Decimal) -> Decimal:
    return x.quantize(Q10, rounding=ROUND_HALF_EVEN)


def label_key(event_id: str, policy: object) -> str:
    return f"{event_id}|{getattr(policy, 'value', policy)}"


def exit_bid(plan: OpportunityPlan, quotes, retry_minutes: int) -> tuple[Decimal | None, datetime | None, tuple]:
    """(B_exit, exit frame end, flags) for the plan's persisted legs."""
    assert plan.legs is not None
    k = next_minute_boundary_after(plan.u)
    for _ in range(max(1, retry_minutes)):
        bids: list[Decimal] = []
        flags: list[Flag] = []
        ok = True
        for leg in plan.legs:
            q = quotes.leg_quote(leg, k)
            if q is None:
                ok = False
                break
            if q.status == LegQuoteStatus.ZERO_BID:
                bids.append(Decimal(0))
                if Flag.LABEL_ZERO_LEG not in flags:
                    flags.append(Flag.LABEL_ZERO_LEG)
            elif q.status == LegQuoteStatus.OK and q.bid is not None:
                bids.append(q.bid)
            else:
                ok = False
                break
        if ok:
            return sum(bids, Decimal(0)), k, tuple(flags)
        k = k + timedelta(minutes=1)
    return None, None, (Flag.MISSING_EXIT,)


def reaction_move(event: PlannedEvent | None, actual: ActualRelease | None, bars) -> tuple[
        Decimal | None, datetime | None, tuple]:
    if event is None:
        return None, None, ()
    flags: list[Flag] = []
    s = event.planned_s
    n = actual.actual_n if actual is not None else event.planned_n
    if actual is not None and (actual.actual_n != event.planned_n
                               or ReleaseClass(actual.actual_class) != ReleaseClass(event.planned_class)):
        flags.append(Flag.TIMING_MISMATCH)
    if Flag.CORPORATE_ACTION in tuple(event.session_flags):
        return None, None, (*flags, Flag.CORPORATE_ACTION)   # disruptive corporate action: excluded (8.1)
    c_s = bars.close(event.issuer, s) if bars is not None else None
    c_n = bars.close(event.issuer, n) if bars is not None else None
    if c_s is None or c_n is None or c_s == 0:
        return None, None, tuple(flags)
    m = abs(Decimal(c_n) / Decimal(c_s) - 1)
    return _q10(m), et(n, "16:00"), tuple(flags)


def build_labels(plans: Sequence[OpportunityPlan], quotes, bars, cfg, *, events: Iterable[PlannedEvent] = (),
                 actual_releases: Iterable[ActualRelease] = ()) -> list[Label]:
    """One label per (event_id, policy) for plans with persisted legs and s0 <= selection.label_max_spread."""
    max_spread = Decimal(str(cfg.get("selection.label_max_spread", "0.25")))
    retry = int(cfg.timing.exit_retry_minutes)
    ev = {e.event_id: e for e in events}
    act = {a.event_id: a for a in actual_releases}
    out: dict[str, Label] = {}
    for plan in sorted(plans, key=lambda p: (p.event_id, str(p.policy), p.run_id)):
        key = label_key(plan.event_id, plan.policy)
        if key in out or plan.legs is None or plan.p0 is None or plan.s0 is None or plan.p0 <= 0:
            continue
        if plan.s0 > max_spread:
            continue
        b, k, yflags = exit_bid(plan, quotes, retry)
        y = _q10(b / plan.p0) if b is not None else None
        m, m_at, mflags = reaction_move(ev.get(plan.event_id), act.get(plan.event_id), bars)
        flags = tuple(dict.fromkeys((*yflags, *mflags)))
        snap = plan.snapshot
        out[key] = Label(event_id=plan.event_id, policy=plan.policy, partition=plan.partition, issuer=plan.issuer,
                         legs=plan.legs, p0=plan.p0, s0=plan.s0, b_exit=b, y=y, y_available_at=k,
                         exit_frame_end=k, m=m, m_available_at=m_at, flags=flags,
                         hist_ratio=snap.ratio if snap is not None else None,
                         im0=snap.im0 if snap is not None else None)
    return list(out.values())


def store_labels(repo, labels: Iterable[Label]) -> int:
    """Write labels to the outcome store's `labels` collection keyed by (event_id, policy)."""
    n = 0
    for lab in labels:
        repo.put(LABELS, label_key(lab.event_id, lab.policy), to_jsonable(lab), immutable=False)
        n += 1
    return n


def load_labels(repo) -> list[Label]:
    return [from_dict(Label, d) for d in repo.all(LABELS)]


def to_released(lab: Label) -> ReleasedLabel:
    return ReleasedLabel(event_id=lab.event_id, policy=lab.policy, partition=lab.partition, issuer=lab.issuer,
                         y=lab.y, y_available_at=lab.y_available_at, m=lab.m, m_available_at=lab.m_available_at,
                         p0=lab.p0, s0=lab.s0, flags=tuple(lab.flags))


def release_labels(labels: Iterable[Label], partitions: Sequence[str] = ("train",),
                   path: str | Path | None = None) -> Path:
    """Merge `labels` into the released-labels file for A4's trainer, restricted to `partitions` (default Train).

    Rows already in the file are kept (re-filtered to `partitions`); the current batch wins for the
    (event_id, policy) keys it contains. Releasing a Test-only batch therefore never drops released Train labels.
    """
    allowed = {Partition(p) for p in partitions}
    p = released_labels_path(path)
    merged = {label_key(r.event_id, r.policy): r for r in (read_released_labels(p) if p.exists() else ())
              if Partition(r.partition) in allowed}
    merged.update({label_key(lab.event_id, lab.policy): to_released(lab) for lab in labels
                   if Partition(lab.partition) in allowed})
    return write_released_labels(list(merged.values()), p)


def _visible(lab: Label, cutoff: datetime) -> Label:
    """Mask every label component whose own available_at is after the cutoff (4.6)."""
    upd = {}
    if lab.y_available_at is None or lab.y_available_at > cutoff:
        upd.update(b_exit=None, y=None, y_available_at=None, exit_frame_end=None)
    if lab.m_available_at is None or lab.m_available_at > cutoff:
        upd.update(m=None, m_available_at=None)
    return replace(lab, **upd) if upd else lab


def resolved_labels(labels: Iterable[Label], label_kind: LabelKind | str, cutoff: datetime) -> list[Label]:
    """Labels whose `label_kind` component is available at or before `cutoff`, other components masked.

    Q35: a THROUGH exit-bid label available 10:01 is visible to a 15:45 decision the same day; that event's
    reaction move (available 16:00) is not.
    """
    kind = LabelKind(label_kind)
    out = []
    for lab in labels:
        if kind == LabelKind.EXIT_BID:
            ok = lab.y is not None and lab.y_available_at is not None and lab.y_available_at <= cutoff
        elif kind == LabelKind.REACTION_MOVE:
            ok = lab.m is not None and lab.m_available_at is not None and lab.m_available_at <= cutoff
        else:
            raise ValueError(f"{kind}: P&L outcomes live in the run journal, not the label store")
        if ok:
            out.append(_visible(lab, cutoff))
    return sorted(out, key=lambda x: (x.event_id, str(x.policy)))
