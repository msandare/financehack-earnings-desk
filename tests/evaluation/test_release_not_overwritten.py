"""Building test-partition labels must not overwrite the released Train labels (integration bug 12:56)."""
from __future__ import annotations

from dataclasses import replace

from desk.contracts.enums import Partition
from desk.contracts.fixture import load_fixture
from desk.contracts.released import read_released_labels
from desk.evaluation.labels import build_labels, load_labels, release_labels, store_labels
from desk.state.docstore import SqliteDocStore


def test_release_from_store_keeps_train(tmp_path):
    fx = load_fixture("WF-0")
    lab = build_labels(fx.plans, fx.quotes, fx.bars, fx.config, events=fx.events)[0]
    train = replace(lab, partition=Partition.TRAIN)
    test = replace(lab, event_id="WFZ-2026Q3", partition=Partition.TEST)
    repo = SqliteDocStore(tmp_path / "outcome.db")
    path = tmp_path / "released.jsonl"
    store_labels(repo, [train])
    release_labels(load_labels(repo), partitions=("train",), path=path)
    store_labels(repo, [test])                                   # later: test-block labels
    release_labels(load_labels(repo), partitions=("train",), path=path)
    rows = read_released_labels(path)
    assert [r.event_id for r in rows] == ["WFZ-2025Q3"]
