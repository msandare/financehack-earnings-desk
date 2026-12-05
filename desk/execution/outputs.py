"""Run-directory writers for a ReplayResult (A8, sections 12.1, 16.3).

CSV encoding (env.RUN_COLUMNS): Decimal -> canonical string, datetime -> canonical UTC string, tuples -> '|'-joined,
bool -> 'true'/'false', None -> empty. Column orders are exactly env.RUN_COLUMNS. Files are written (with a
header) even when empty.
"""
from __future__ import annotations

import csv
import dataclasses
from collections.abc import Iterable
from datetime import date, datetime
from decimal import Decimal
from enum import Enum
from pathlib import Path
from typing import Any

from desk.contracts.canonical import canonical_json, dt_str, to_jsonable
from desk.contracts.env import RUN_COLUMNS, RUN_FILES


def encode_cell(v: Any) -> str:
    if v is None:
        return ""
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, Enum):
        return str(v.value)
    if isinstance(v, int):
        return str(v)
    if isinstance(v, Decimal):
        return to_jsonable(v)
    if isinstance(v, datetime):
        return dt_str(v)
    if isinstance(v, date):
        return v.isoformat()
    if isinstance(v, (tuple, list)):
        return "|".join(encode_cell(x) for x in v)
    return str(v)


def _as_dict(rec: Any) -> dict:
    if dataclasses.is_dataclass(rec) and not isinstance(rec, type):
        return {f.name: getattr(rec, f.name) for f in dataclasses.fields(rec)}
    return dict(rec)


def write_csv(path: Path, columns: list[str], records: Iterable[Any]) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh, lineterminator="\n")
        w.writerow(columns)
        for rec in records:
            d = _as_dict(rec)
            w.writerow([encode_cell(d.get(c)) for c in columns])
    return path


def _write_parquet(path: Path, columns: list[str], records: list[Any]) -> bool:
    try:
        import pyarrow as pa
        import pyarrow.parquet as pq
    except ImportError:  # pragma: no cover - pyarrow is a declared dependency
        return False
    rows = []
    for rec in records:
        d = _as_dict(rec)
        row = {}
        for c in columns:
            v = d.get(c)
            row[c] = v if (isinstance(v, (int, bool)) and not isinstance(v, Enum)) else (
                None if v is None else encode_cell(v))
        rows.append(row)
    types = {c: pa.string() for c in columns}
    for c in ("proposed_quantity", "authorized_quantity", "exit_quantity", "exit_proceeds_cents",
              "entry_cost_cents", "realized_pnl_cents"):
        types[c] = pa.int64()
    types["nav_complete"] = pa.bool_()
    schema = pa.schema([(c, types[c]) for c in columns])
    try:
        table = pa.Table.from_pylist(rows, schema=schema)
        pq.write_table(table, path)
        return True
    except (pa.ArrowException, ValueError, TypeError, OSError):
        return False


def write_replay_outputs(result: Any, run_dir: str | Path) -> dict[str, Path]:
    d = Path(run_dir)
    d.mkdir(parents=True, exist_ok=True)
    out: dict[str, Path] = {}
    out["decisions"] = write_csv(d / RUN_FILES["decisions"], RUN_COLUMNS["decisions.csv"], result.decisions)
    pq_path = d / RUN_FILES["decisions_parquet"]
    if _write_parquet(pq_path, RUN_COLUMNS["decisions.csv"], list(result.decisions)):
        out["decisions_parquet"] = pq_path
    out["journal"] = write_csv(d / RUN_FILES["journal"], RUN_COLUMNS["journal.csv"], result.journal_rows)
    out["fills"] = write_csv(d / RUN_FILES["fills"], RUN_COLUMNS["fills.csv"], result.fills)
    out["nav"] = write_csv(d / RUN_FILES["nav"], RUN_COLUMNS["nav.csv"], result.nav_rows)
    out["event_rows"] = write_csv(d / RUN_FILES["event_rows"], RUN_COLUMNS["event_rows.csv"], result.event_rows)
    opp = d / RUN_FILES["opportunities"]
    with open(opp, "w", encoding="utf-8") as fh:
        fh.writelines(canonical_json(p) + "\n" for p in getattr(result, "plans", []) or [])
    out["opportunities"] = opp
    evp = d / RUN_FILES["events_log"]
    with open(evp, "w", encoding="utf-8") as fh:
        fh.writelines(canonical_json(e) + "\n" for e in result.structured_events)
    out["events_log"] = evp
    return out
