"""Decision-store factory (A7). Path: argument, else env DESK_DECISION_DB, else runs/decision.db."""
from __future__ import annotations

import os
from pathlib import Path

from desk.contracts.env import DESK_DECISION_DB
from desk.state.docstore import SqliteDocStore
from desk.state.journal import SqliteJournal

DEFAULT_DECISION_DB = Path("runs") / "decision.db"


def decision_db_path(path: str | Path | None = None) -> Path:
    if path:
        return Path(path)
    env = os.environ.get(DESK_DECISION_DB)
    return Path(env) if env else DEFAULT_DECISION_DB


def open_decision_store(path: str | Path | None = None, *, run_id: str | None = None
                        ) -> tuple[SqliteDocStore, SqliteJournal]:
    """Document store and journal on the same SQLite file (separate tables).

    Pass run_id when several runs share one file: the journal is then scoped to that run (account ids such as
    "THROUGH:CASH" repeat across runs, and each run's accounts must start from their own OPEN_ACCOUNT).
    """
    p = decision_db_path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    return SqliteDocStore(p), SqliteJournal(p, scope=run_id)
