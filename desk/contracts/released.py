"""Released-labels file: the ONLY channel from the outcome store to the decision-side trainer (A4).

A9 writes it (after filtering to the partitions allowed for training); A4 reads it. JSON-lines of ReleasedLabel.
"""
from __future__ import annotations

import json
import os
from pathlib import Path

from desk.contracts.canonical import canonical_json
from desk.contracts.codec import from_dict
from desk.contracts.env import DESK_RELEASED_LABELS
from desk.contracts.types import ReleasedLabel


def released_labels_path(path: str | Path | None = None) -> Path:
    p = path or os.environ.get(DESK_RELEASED_LABELS)
    if not p:
        raise RuntimeError(f"set {DESK_RELEASED_LABELS} or pass a path")
    return Path(p)


def write_released_labels(rows: list[ReleasedLabel], path: str | Path | None = None) -> Path:
    p = released_labels_path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    rows = sorted(rows, key=lambda r: (r.event_id, r.policy.value))
    p.write_text("".join(canonical_json(r) + "\n" for r in rows), encoding="utf-8")
    return p


def read_released_labels(path: str | Path | None = None) -> list[ReleasedLabel]:
    p = released_labels_path(path)
    return [from_dict(ReleasedLabel, json.loads(line)) for line in p.read_text(encoding="utf-8").splitlines()
            if line.strip()]
