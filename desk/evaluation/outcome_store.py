"""The ONLY adapter to the outcome store (sections 4.5, 11.2). Evaluator process only.

CI (import-linter) forbids importing this module outside desk.evaluation. Decision processes never have
DESK_OUTCOME_DB set, so open_outcome_store() raises there.
"""
from __future__ import annotations

import os
from pathlib import Path

from desk.contracts.env import DESK_OUTCOME_DB


def outcome_store_path(path: str | Path | None = None) -> Path:
    p = path or os.environ.get(DESK_OUTCOME_DB)
    if not p:
        raise RuntimeError(f"outcome store unavailable: pass a path or set {DESK_OUTCOME_DB} "
                           "(evaluator process only)")
    return Path(p)


def open_outcome_store(path: str | Path | None = None):
    """SqliteDocStore on `path` or $DESK_OUTCOME_DB; RuntimeError if neither is given."""
    p = outcome_store_path(path)
    from desk.state.docstore import SqliteDocStore  # lazy: A7 owns the implementation
    p.parent.mkdir(parents=True, exist_ok=True)
    return SqliteDocStore(str(p))
