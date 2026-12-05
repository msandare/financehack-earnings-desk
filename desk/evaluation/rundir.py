"""Read run-directory files (section 16.3, desk.contracts.env.RUN_COLUMNS) into typed rows.

Encoding: Decimal canonical string, datetime canonical UTC string, tuples '|'-joined, bool 'true'/'false'.
Missing files are valid empty tables (an empty run must evaluate without dividing by zero).
"""
from __future__ import annotations

import csv
import json
from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path

from desk.contracts.canonical import parse_dt
from desk.contracts.codec import from_dict
from desk.contracts.env import RUN_FILES
from desk.contracts.types import OpportunityPlan

NULLS = ("", "None", "none", "null", "NULL", "nan", "NaN")


def s_or_none(x: object) -> str | None:
    if x is None:
        return None
    s = str(x).strip()
    return None if s in NULLS else s


def dec(x: object) -> Decimal | None:
    s = s_or_none(x)
    if s is None:
        return None
    try:
        return Decimal(s)
    except InvalidOperation:
        return None


def to_int(x: object, default: int = 0) -> int:
    s = s_or_none(x)
    if s is None:
        return default
    return int(Decimal(s))


def to_bool(x: object, default: bool = False) -> bool:
    s = s_or_none(x)
    if s is None:
        return default
    return s.lower() in ("true", "1", "yes", "t")


def to_dt(x: object) -> datetime | None:
    s = s_or_none(x)
    return parse_dt(s) if s else None


def tup(x: object) -> tuple[str, ...]:
    s = s_or_none(x)
    return tuple(p for p in s.split("|") if p) if s else ()


def read_csv(path: Path) -> list[dict]:
    if not path.exists():
        return []
    with open(path, newline="", encoding="utf-8") as fh:
        return [dict(r) for r in csv.DictReader(fh)]


def write_csv(path: Path, columns: list[str], rows: list[dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=columns, extrasaction="ignore")
        w.writeheader()
        for r in rows:
            w.writerow({k: ("" if r.get(k) is None else r.get(k)) for k in columns})


def account_parts(account_id: str) -> tuple[str, str]:
    pol, _, arm = account_id.partition(":")
    return pol, arm


@dataclass
class RunData:
    run_dir: Path
    run_card: dict = field(default_factory=dict)
    decisions: list[dict] = field(default_factory=list)
    journal: list[dict] = field(default_factory=list)
    fills: list[dict] = field(default_factory=list)
    nav: list[dict] = field(default_factory=list)
    event_rows: list[dict] = field(default_factory=list)
    plans: list[OpportunityPlan] = field(default_factory=list)
    extraction_eval: list[dict] = field(default_factory=list)

    @property
    def run_id(self) -> str:
        if self.run_card.get("run_id"):
            return str(self.run_card["run_id"])
        for r in self.decisions:
            if r.get("run_id"):
                return str(r["run_id"])
        return self.run_dir.name

    @property
    def mode(self) -> str:
        return str(self.run_card.get("mode") or "FIXTURE")

    def accounts(self) -> list[str]:
        ids = {r["account_id"] for r in self.decisions if r.get("account_id")}
        ids |= {r["account_id"] for r in self.journal if r.get("account_id")}
        ids |= {r["account_id"] for r in self.nav if r.get("account_id")}
        ids |= {r["account_id"] for r in self.event_rows if r.get("account_id")}
        return sorted(ids)


def read_plans(path: Path) -> list[OpportunityPlan]:
    if not path.exists():
        return []
    out = []
    for line in path.read_text(encoding="utf-8").splitlines():
        if line.strip():
            out.append(from_dict(OpportunityPlan, json.loads(line)))
    return out


def read_run(run_dir: str | Path) -> RunData:
    d = Path(run_dir)
    card_p = d / RUN_FILES["run_card"]
    card = json.loads(card_p.read_text(encoding="utf-8")) if card_p.exists() else {}
    journal = read_csv(d / RUN_FILES["journal"])
    journal.sort(key=lambda r: (r.get("account_id", ""), to_int(r.get("seq"), 0)))
    return RunData(
        run_dir=d, run_card=card,
        decisions=read_csv(d / RUN_FILES["decisions"]),
        journal=journal,
        fills=read_csv(d / RUN_FILES["fills"]),
        nav=read_csv(d / RUN_FILES["nav"]),
        event_rows=read_csv(d / RUN_FILES["event_rows"]),
        plans=read_plans(d / RUN_FILES["opportunities"]),
        extraction_eval=read_csv(d / RUN_FILES["extraction_eval"]),
    )
