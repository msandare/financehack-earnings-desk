"""Historical / forward-shadow replay wiring (A8): Workstream A factories -> run_replay -> run directory.

Factories (AGENTS.md): desk.providers.events.calendar:load_calendar(cfg), desk.policy.provider:build_provider(cfg,
run_id=, mode=), desk.lake.sources:open_quote_source(cfg). The quote source is handed only to the replay engine
(execution side); decision code receives nothing from here.
"""
from __future__ import annotations

import importlib
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from desk.contracts.canonical import content_hash
from desk.contracts.config import Config
from desk.contracts.enums import Mode
from desk.execution.engine import run_replay
from desk.execution.outputs import write_replay_outputs
from desk.state.stores import open_decision_store

FACTORIES = {
    "calendar": ("desk.providers.events.calendar", "load_calendar", "A1"),
    "provider": ("desk.policy.provider", "build_provider", "A5"),
    "quotes": ("desk.lake.sources", "open_quote_source", "A2"),
}


class MissingFactory(RuntimeError):
    pass


def _factory(name: str):
    mod, fn, owner = FACTORIES[name]
    try:
        m = importlib.import_module(mod)
    except ModuleNotFoundError as e:
        raise MissingFactory(f"{mod}:{fn} not available yet (owner {owner}): {e}") from e
    f = getattr(m, fn, None)
    if f is None:
        raise MissingFactory(f"{mod}:{fn} not available yet (owner {owner})")
    return f


def run_historical(cfg: Config, *, mode: Mode, partitions: list[str], runs_root: Path,
                   run_id: str | None = None, event_ids: list[str] | None = None) -> tuple[Path, Any]:
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    run_id = run_id or f"{mode.value.lower()}-{'-'.join(partitions)}-{stamp}"
    calendar = _factory("calendar")(cfg)
    events = calendar.events(partitions)
    if event_ids:
        events = [e for e in events if e.event_id in set(event_ids)]
    provider = _factory("provider")(cfg, run_id=run_id, mode=mode)
    plans = provider.plans(events)
    quotes = _factory("quotes")(cfg)
    run_dir = Path(runs_root) / run_id
    run_dir.mkdir(parents=True, exist_ok=True)
    docs, journal = open_decision_store(run_dir / "decision.db", run_id=run_id)
    for e in events:
        docs.put("events", e.event_id, _jsonable(e))
    result = run_replay(plans, quotes, cfg, run_id=run_id, mode=mode, journal=journal, events=events, docs=docs)
    write_replay_outputs(result, run_dir)
    return run_dir, result


def _jsonable(x: Any) -> dict:
    from desk.contracts.canonical import to_jsonable
    return to_jsonable(x)


def replay(args: Any, cfg: Config) -> int:
    """`desk replay --mode historical|forward_shadow --partition test [--events E1,E2]`."""
    mode_s = str(getattr(args, "mode", "historical")).upper()
    mode = Mode(mode_s)
    partitions = [p for p in str(getattr(args, "partition", None) or "test").split(",") if p]
    runs_root = Path(getattr(args, "runs_dir", None) or "runs")
    event_ids = [e for e in str(getattr(args, "events", "") or "").split(",") if e] or None
    try:
        run_dir, result = run_historical(cfg, mode=mode, partitions=partitions, runs_root=runs_root,
                                         event_ids=event_ids)
    except MissingFactory as e:
        print(f"desk replay: {e}", file=sys.stderr)
        return 3
    try:
        from desk.cli.runcard import mark_last, write_run_card
        write_run_card(run_dir, run_id=result.run_id, mode=mode, cfg=cfg,
                       adapters={"decision_store": {"impl": "sqlite", "durable": True},
                                 "quotes": {"impl": FACTORIES["quotes"][0], "durable": True}},
                       provider_costs={}, model_artifact_ids={}, sponsors=None)
        mark_last(runs_root, run_dir)
    except Exception as e:  # run card is reporting, never blocks the replay result
        print(f"desk replay: run card not written: {e}", file=sys.stderr)
    n_dec = len(result.decisions)
    n_fill = sum(1 for f in result.fills if str(getattr(f, "kind", "")) in ("FILL", "BrokerEventKind.FILL"))
    print(f"run {result.run_id}: {len(result.plans)} opportunities, {n_dec} decision rows, {n_fill} fills, "
          f"invariant failures {len(result.invariant_failures)}, journal {result.journal_hash[:12]}")
    print(f"run dir: {run_dir}")
    _ = content_hash  # keep import for future sealed-hash checks
    return 1 if result.invariant_failures else 0
