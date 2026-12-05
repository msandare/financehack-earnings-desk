"""End-to-end on a temporary LAKE_ROOT with a fake lake: features -> labels -> train -> decide.

Labels: the default path is A9's released-labels file (DESK_RELEASED_LABELS, read_released_labels); the
PROVISIONAL_A4 builder is used only with the explicit opt-in DESK_ALLOW_PROVISIONAL_LABELS=1.
"""
import ast
import json
from datetime import date, timedelta
from decimal import Decimal as D
from pathlib import Path

import pandas as pd
import pytest

from desk.models.provisional_labels import build_train_labels
from desk.contracts.enums import Partition, Policy
from desk.contracts.released import write_released_labels
from desk.contracts.types import ReleasedLabel
from desk.models.train import LabelsUnavailable, load_frozen, train
from desk.policy.run import build_opportunities, decide_event
from desk.policy.snapshot import planned_event_from_row
from desk.policy.timing import et_instant, policy_window
from tests.policy.fakes import FakeLake, leg_row


class SeqLake(FakeLake):
    """Chain at t0 frames; exit frames show bid = entry bid * factor(event)."""

    def __init__(self, factors):
        super().__init__()
        self.factors = factors

    def _rows(self, ticker, exp, f=1.0):
        return pd.DataFrame([leg_row(1, "C", 100, exp, 2.0 * f, 2.1 * f, sym="TXN C100"),
                             leg_row(2, "P", 100, exp, 2.0 * f, 2.1 * f, sym="TXN P100")])

    def chain_at(self, ticker, ts):
        d = ts.date()
        return self._rows(ticker, d + timedelta(days=10))

    def definitions(self, ticker, day):
        return self._rows(ticker, day + timedelta(days=10))

    def package_quote(self, ticker, c, p, ts):
        f = self.factors.get((ticker, ts.date()), 1.0)
        ch = self._rows(ticker, ts.date() + timedelta(days=10), f)
        self.chains[(ticker, ts)] = ch
        return super().package_quote(ticker, c, p, ts)

    def spot_at(self, ticker, ts):
        self.spots[ticker] = "100.20"
        return super().spot_at(ticker, ts)


def _events():
    rows = []
    for i in range(14):
        S = date(2024, 2, 5) + timedelta(weeks=5 * i)
        while S.weekday() > 3:
            S += timedelta(days=1)
        N = S + timedelta(days=1)
        rows.append(dict(event_id=f"TXN-{S}", ticker="TXN", release_date=S, planned_class="AMC",
                         timing_class="CONFIRMED", S=S, N=N, S_minus_3=S - timedelta(days=5), partition="train"))
    rows.append(dict(event_id="TXN-2026-04-21", ticker="TXN", release_date=date(2026, 4, 21), planned_class="AMC",
                     timing_class="CONFIRMED", S=date(2026, 4, 21), N=date(2026, 4, 22),
                     S_minus_3=date(2026, 4, 16), partition="validation"))
    return pd.DataFrame(rows)


EVENTS = [planned_event_from_row(r) for r in _events().to_dict("records")]


@pytest.fixture
def lake_root(tmp_path, monkeypatch):
    monkeypatch.setenv("DESK_LAKE_ROOT", str(tmp_path))
    monkeypatch.delenv("DESK_RELEASED_LABELS", raising=False)
    monkeypatch.setenv("DESK_ALLOW_PROVISIONAL_LABELS", "1")      # these two tests exercise the opt-in fallback
    ev = _events()
    (tmp_path / "calendar").mkdir()
    ev.to_parquet(tmp_path / "calendar" / "events.parquet")
    mv = pd.DataFrame({"ticker": ["TXN"] * 30, "release_date": pd.date_range("2019-01-01", periods=30, freq="60D")})
    mv["move_abs"] = [0.02 + 0.002 * (i % 7) for i in range(30)]
    mv["available_at"] = pd.to_datetime(mv["release_date"], utc=True) + pd.Timedelta(days=1)
    mv.to_parquet(tmp_path / "calendar" / "resolved_moves.parquet")
    return tmp_path


def test_pipeline(lake_root):
    ev = _events()
    factors = {}
    for i, e in enumerate(ev.itertuples()):
        factors[("TXN", e.N)] = 0.7 + 0.05 * i        # THROUGH exit day
    lake = SeqLake(factors)
    opp = build_opportunities("train", lake, events=EVENTS)
    assert set(opp["policy"]) == {"RUNUP", "THROUGH"} and len(opp) == 28
    labels = build_train_labels(lake, opp)
    assert set(labels["provenance"]) == {"PROVISIONAL_A4"}
    with pytest.raises(ValueError):
        build_train_labels(lake, opp, partition="validation")
    rep = train("train", dry_run=True)
    s = rep["policies"]["THROUGH"]["support"]
    assert s["PRICE_ONLY"]["n_events"] == 14 and s["PRICE_ONLY"]["supported"]
    assert s["CHALLENGER"]["tau"] is not None
    rep = train("train", dry_run=False)
    b = load_frozen("THROUGH")
    assert b["PRICE_ONLY"]["model_id"] == rep["policies"]["THROUGH"]["frozen"]["artifacts"]["PRICE_ONLY"]["model_id"]
    assert b["PRICE_ONLY"]["label_provenance"] == "PROVISIONAL_A4"
    # decide on the validation event uses frozen artifacts
    rec = decide_event("TXN-2026-04-21", "THROUGH", lake, events=EVENTS)
    arms = {a["arm"]: a for a in rec["arms"]}
    assert rec["model_note"] == "frozen artifacts"
    assert arms["PRICE_ONLY"]["V"] is not None and arms["ALWAYS_BUY"]["intent"] is not None
    assert rec["snapshot"]["model_ids"]["PRICE_ONLY"] == b["PRICE_ONLY"]["model_id"]
    # a train event decided point-in-time only sees labels available before its t0
    first = ev.iloc[0]
    rec0 = decide_event(first.event_id, "THROUGH", lake, events=EVENTS)
    assert {a["reason"] for a in rec0["arms"] if a["arm"] == "PRICE_ONLY"} == {"INSUFFICIENT_SUPPORT"}
    json.dumps(rec)


def test_policy_does_not_import_execution_or_outcomes():
    root = Path(__file__).resolve().parents[2] / "desk" / "policy"
    for f in root.glob("*.py"):
        tree = ast.parse(f.read_text())
        for node in ast.walk(tree):
            names = []
            if isinstance(node, ast.Import):
                names = [a.name for a in node.names]
            elif isinstance(node, ast.ImportFrom) and node.module:
                names = [node.module]
            for n in names:
                assert not n.startswith("desk.execution"), f"{f.name} imports {n}"
                assert not n.startswith("desk.evaluation"), f"{f.name} imports {n}"
                assert n != "desk.models.provisional_labels", f"{f.name} imports provisional labels"


def test_q16_future_label_permutation_changes_nothing(lake_root):
    ev = _events()
    factors = {("TXN", e.N): 0.7 + 0.05 * i for i, e in enumerate(ev.itertuples())}
    lake = SeqLake(factors)
    opp = build_opportunities("train", lake, events=EVENTS)
    labels = build_train_labels(lake, opp)
    target = ev.iloc[11]                                     # 11 earlier events -> PIT model supported
    rec1 = decide_event(target.event_id, "THROUGH", lake, events=EVENTS)
    t0 = pd.Timestamp(rec1["t0"])
    lp = lake_root / "labels" / "train_labels.parquet"
    lab = pd.read_parquet(lp)
    fut = pd.to_datetime(lab["label_available_at"], utc=True) >= t0
    assert fut.sum() >= 2
    lab.loc[fut, "y"] = list(reversed(lab.loc[fut, "y"].tolist()))
    lab.loc[fut, "y"] = lab.loc[fut, "y"] * 3.0
    lab.to_parquet(lp, index=False)
    rec2 = decide_event(target.event_id, "THROUGH", lake, events=EVENTS)
    assert rec1["snapshot"]["snapshot_id"] == rec2["snapshot"]["snapshot_id"]
    assert [(a["V"], a["L"], a["q"]) for a in rec1["arms"]] == [(a["V"], a["L"], a["q"]) for a in rec2["arms"]]
    # whereas changing a PAST label does change the forecast
    lab.loc[~fut, "y"] = lab.loc[~fut, "y"] * 1.5
    lab.to_parquet(lp, index=False)
    rec3 = decide_event(target.event_id, "THROUGH", lake, events=EVENTS)
    assert {a["arm"]: a["V"] for a in rec3["arms"]}["PRICE_ONLY"] != {a["arm"]: a["V"] for a in rec1["arms"]}["PRICE_ONLY"]


def _released_from(labels: pd.DataFrame) -> list[ReleasedLabel]:
    out = []
    for r in labels.itertuples(index=False):
        at = pd.Timestamp(r.label_available_at).to_pydatetime()
        out.append(ReleasedLabel(event_id=r.event_id, policy=Policy(r.policy), partition=Partition.TRAIN,
                                 issuer="TXN", y=D(repr(float(r.y))), y_available_at=at, m=None, m_available_at=None,
                                 p0=D(str(r.p0)), s0=D(str(r.s0))))
    return out


def test_released_labels_are_the_default_and_absence_is_loud(lake_root, monkeypatch, tmp_path):
    lake = SeqLake({("TXN", e.N): 0.7 + 0.05 * i for i, e in enumerate(_events().itertuples())})
    opp = build_opportunities("train", lake, events=EVENTS)
    labels = build_train_labels(lake, opp, write=False)
    rel = tmp_path / "released" / "released_labels.jsonl"
    write_released_labels(_released_from(labels), rel)
    monkeypatch.delenv("DESK_ALLOW_PROVISIONAL_LABELS")
    monkeypatch.setenv("DESK_RELEASED_LABELS", str(rel))
    rep = train("train", dry_run=True)
    a = rep["policies"]["THROUGH"]["audit"]
    assert a["label_provenance"] == ["A9"] and rep["policies"]["THROUGH"]["support"]["PRICE_ONLY"]["n_events"] == 14
    # A9's file absent and no opt-in -> train refuses and says so (even though a provisional file could exist)
    build_train_labels(lake, opp)                       # writes $LAKE_ROOT/labels/train_labels.parquet
    rel.unlink()
    with pytest.raises(LabelsUnavailable, match="released labels unavailable"):
        train("train", dry_run=True)
    monkeypatch.setenv("DESK_ALLOW_PROVISIONAL_LABELS", "1")
    with pytest.warns(UserWarning, match="PROVISIONAL_A4"):
        rep = train("train", dry_run=True)
    assert rep["policies"]["THROUGH"]["audit"]["label_provenance"] == ["PROVISIONAL_A4"]
