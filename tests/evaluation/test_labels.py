"""A9 labels: WF-0 hand values, zero-leg/missing exit, spread filter, Q35 availability, release, store."""
from __future__ import annotations

from dataclasses import replace
from datetime import date, timedelta
from decimal import Decimal as D

import pytest

from desk.contracts.canonical import parse_dt
from desk.contracts.clock import et
from desk.contracts.enums import Flag, LabelKind, LegQuoteStatus, Partition
from desk.contracts.env import DESK_OUTCOME_DB
from desk.contracts.released import read_released_labels
from desk.evaluation.labels import (
    build_labels,
    label_key,
    load_labels,
    reaction_move,
    release_labels,
    resolved_labels,
    store_labels,
)
from desk.evaluation.outcome_store import open_outcome_store
from desk.evaluation.wis import exceedance

from .conftest import FakeRepo


def test_wf0_label_matches_hand_values(wf0, wf0_labels):
    exp = wf0.raw["expected"]["labels"][0]
    assert len(wf0_labels) == 1
    lab = wf0_labels[0]
    assert lab.b_exit == D(exp["b_exit"]) == D("9.10")
    assert lab.y == D(exp["y"]) and str(lab.y) == "1.1131498471"
    assert lab.y_available_at == parse_dt(exp["y_available_at"]) == lab.exit_frame_end
    assert lab.y_available_at == et(date(2025, 10, 28), "10:01")
    assert lab.m == D("0.06")
    assert lab.m_available_at == parse_dt(exp["m_available_at"]) == et(date(2025, 10, 28), "16:00")
    assert lab.p0 == D(exp["p0"])
    assert lab.flags == ()


class _Quotes:
    def __init__(self, base, override):
        self.base, self.override = base, override

    def leg_quote(self, leg, k):
        if (leg.instrument_id, k) in self.override:
            return self.override[(leg.instrument_id, k)]
        return self.base.leg_quote(leg, k)


def test_zero_bid_leg_recorded_at_zero_with_flag(wf0):
    plan = wf0.plans[0]
    x1 = et(date(2025, 10, 28), "10:01")
    q = wf0.quotes.leg_quote(plan.legs[0], x1)
    zero = replace(q, bid=D(0), bid_size=0, status=LegQuoteStatus.ZERO_BID)
    labs = build_labels(wf0.plans, _Quotes(wf0.quotes, {(plan.legs[0].instrument_id, x1): zero}), wf0.bars,
                        wf0.config, events=wf0.events)
    assert labs[0].b_exit == D("3.10")      # put bid only; call recorded at 0
    assert Flag.LABEL_ZERO_LEG in labs[0].flags


def test_inadmissible_first_frame_scans_to_next(wf0):
    plan = wf0.plans[0]
    x1 = et(date(2025, 10, 28), "10:01")
    bad = replace(wf0.quotes.leg_quote(plan.legs[1], x1), status=LegQuoteStatus.INADMISSIBLE)
    labs = build_labels(wf0.plans, _Quotes(wf0.quotes, {(plan.legs[1].instrument_id, x1): bad}), wf0.bars,
                        wf0.config, events=wf0.events)
    assert labs[0].b_exit == D("9.00") and labs[0].y_available_at == et(date(2025, 10, 28), "10:02")


def test_missing_exit_is_never_imputed(wf0):
    class Nothing:
        def leg_quote(self, leg, k):
            return None
    labs = build_labels(wf0.plans, Nothing(), wf0.bars, wf0.config, events=wf0.events)
    assert labs[0].y is None and labs[0].b_exit is None and labs[0].y_available_at is None
    assert Flag.MISSING_EXIT in labs[0].flags
    assert labs[0].m == D("0.06")            # the reaction move is independent of option quotes


def test_label_spread_filter(wf0):
    p = wf0.plans[0]
    assert build_labels([replace(p, s0=D("0.30"))], wf0.quotes, wf0.bars, wf0.config) == []
    assert len(build_labels([replace(p, s0=D("0.20"))], wf0.quotes, wf0.bars, wf0.config)) == 1
    assert build_labels([replace(p, legs=None)], wf0.quotes, wf0.bars, wf0.config) == []


def test_q35_exit_bid_visible_reaction_move_not(wf0_labels):
    lab = wf0_labels[0]                              # exit bid available 10:01 on N, move at 16:00 on N
    decision_t0 = et(date(2025, 10, 28), "15:45")    # another event's decision the same day
    seen = resolved_labels(wf0_labels, LabelKind.EXIT_BID, decision_t0)
    assert [x.event_id for x in seen] == [lab.event_id]
    assert seen[0].y == lab.y and seen[0].m is None and seen[0].m_available_at is None
    assert resolved_labels(wf0_labels, LabelKind.REACTION_MOVE, decision_t0) == []
    after = resolved_labels(wf0_labels, LabelKind.REACTION_MOVE, et(date(2025, 10, 28), "16:00"))
    assert after[0].m == D("0.06")
    assert resolved_labels(wf0_labels, "EXIT_BID", et(date(2025, 10, 28), "10:00")) == []


def test_release_labels_train_only(tmp_path, wf0_labels):
    train = replace(wf0_labels[0], event_id="TRN-1", partition=Partition.TRAIN)
    test = replace(wf0_labels[0], event_id="TST-1", partition=Partition.TEST)
    p = release_labels([train, test, wf0_labels[0]], path=tmp_path / "released.jsonl")
    rows = read_released_labels(p)
    assert [r.event_id for r in rows] == ["TRN-1"]
    assert rows[0].y == train.y and rows[0].m == train.m


def test_release_labels_merges_and_keeps_existing_train(tmp_path, wf0_labels):
    """Regression: `labels build --partition test` after Train overwrote the released file with an empty set."""
    path = tmp_path / "released.jsonl"
    trn1 = replace(wf0_labels[0], event_id="TRN-1", partition=Partition.TRAIN)
    trn2 = replace(wf0_labels[0], event_id="TRN-2", partition=Partition.TRAIN)
    release_labels([trn1, trn2], partitions=("train",), path=path)
    tst = replace(wf0_labels[0], event_id="TST-1", partition=Partition.TEST)
    release_labels([tst], partitions=("train",), path=path)
    rows = read_released_labels(path)
    assert [r.event_id for r in rows] == ["TRN-1", "TRN-2"]
    assert all(r.partition == Partition.TRAIN for r in rows)
    trn1b = replace(trn1, y=D("0.5000000000"))   # current batch wins for keys it contains
    release_labels([trn1b], path=path)
    rows = {r.event_id: r for r in read_released_labels(path)}
    assert set(rows) == {"TRN-1", "TRN-2"} and rows["TRN-1"].y == D("0.5000000000") and rows["TRN-2"].y == trn2.y


def test_store_and_load_labels(wf0_labels):
    repo = FakeRepo()
    assert store_labels(repo, wf0_labels) == 1
    assert repo.get("labels", label_key("WFZ-2025Q3", "THROUGH"))["y"] == "1.1131498471"
    assert load_labels(repo) == wf0_labels


def test_outcome_store_requires_path(monkeypatch):
    monkeypatch.delenv(DESK_OUTCOME_DB, raising=False)
    with pytest.raises(RuntimeError):
        open_outcome_store()


def test_q20_close_based_exceedance(wf0):
    class Bars:   # intraday peak would exceed IM_f; the close-to-close move does not
        def close(self, issuer, session):
            return {date(2025, 10, 27): D("100"), date(2025, 10, 28): D("103")}[session]
    m, at, _ = reaction_move(wf0.events[0], None, Bars())
    assert m == D("0.03") and at == et(date(2025, 10, 28), "16:00")
    assert exceedance(m, D("0.0629882812")) is False


def test_timing_mismatch_uses_actual_n(wf0):
    ev = wf0.events[0]
    act = replace(wf0.actual_releases[0], actual_n=ev.planned_n + timedelta(days=1))

    class Bars:
        def close(self, issuer, session):
            return {ev.planned_s: D("100"), ev.planned_n + timedelta(days=1): D("110")}.get(session)
    m, at, flags = reaction_move(ev, act, Bars())
    assert m == D("0.1") and Flag.TIMING_MISMATCH in flags
