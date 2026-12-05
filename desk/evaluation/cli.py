"""CLI handlers for evaluator commands (A10 wires them): fn(args, cfg) -> int exit code.

args: argparse.Namespace with run ("last" or a path), partition, include, set, public, runs_root (all optional).
Optional extras honored when present: fixture / fixtures, outcome_db, out, released_path.
"""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path

from desk.contracts.codec import from_dict
from desk.contracts.env import DESK_DECISION_DB, DESK_RUNS_DIR, RUN_FILES
from desk.contracts.types import Label, MoveForecast, PlannedEvent


def _err(msg: str) -> int:
    print(f"error: {msg}", file=sys.stderr)
    return 2


def _a(args, name, default=None):
    v = getattr(args, name, default)
    return default if v is None else v


def runs_root(args) -> Path:
    return Path(_a(args, "runs_dir") or _a(args, "runs_root") or os.environ.get(DESK_RUNS_DIR) or "runs")


def resolve_run(args) -> Path:
    """args.run_dir (A10 resolves it) else A10's runcard.resolve_run, else runs_root/LAST, else latest created_at."""
    if _a(args, "run_dir"):
        return Path(args.run_dir)
    run = str(_a(args, "run", "last"))
    root = runs_root(args)
    try:
        from desk.cli.runcard import resolve_run as _a10_resolve  # lazy: A10 owns run resolution
        return Path(_a10_resolve(root, run))
    except ImportError:
        pass
    if run != "last":
        return Path(run) if Path(run).is_dir() else root / run
    for name in ("LAST", "last"):
        last = root / name
        if last.is_symlink() or last.is_dir():
            return last.resolve()
        if last.is_file():
            ref = last.read_text(encoding="utf-8").strip()
            return Path(ref) if Path(ref).is_absolute() else root / ref
    cands = []
    for d in root.iterdir() if root.exists() else []:
        if d.is_dir() and (d / RUN_FILES["run_card"]).exists():
            created = json.loads((d / RUN_FILES["run_card"]).read_text()).get("created_at", "")
            cands.append((created, d.name, d))
    if not cands:
        raise FileNotFoundError(f"no runs under {root}")
    return max(cands)[2]


def _partitions(args) -> list[str]:
    p = _a(args, "partition", "train,validation")
    items = p if isinstance(p, (list, tuple)) else str(p).split(",")
    return [x.strip() for x in items if str(x).strip()]


def _fixture_ids(args) -> list[str]:
    f = _a(args, "fixtures") or _a(args, "fixture")
    if f:
        from desk.contracts.fixture import all_fixture_ids
        ids = f if isinstance(f, (list, tuple)) else str(f).split(",")
        return all_fixture_ids() if "all" in ids else list(ids)
    return ["WF-0"] if "fixture" in _partitions(args) else []


def _calendar_events(partitions: list[str]) -> list[PlannedEvent]:
    """Fallback when no decision store is configured: A1's calendar factory (planned, decision-side fields only)."""
    try:
        from desk.contracts.config import load_config
        from desk.providers.events.calendar import load_calendar
        evs = load_calendar(load_config()).events(list(partitions) or ["train", "validation", "test", "shared"])
        return [e for e in evs if str(e.partition) in partitions or not partitions]
    except Exception as exc:  # noqa: BLE001 - optional source
        print(f"warning: calendar events unavailable: {exc}", file=sys.stderr)
        return []


def _decision_events(partitions: list[str]) -> list[PlannedEvent]:
    if not os.environ.get(DESK_DECISION_DB):
        return _calendar_events(partitions)
    try:
        from desk.state.docstore import SqliteDocStore
        repo = SqliteDocStore(os.environ[DESK_DECISION_DB])
        return [e for e in (from_dict(PlannedEvent, d) for d in repo.all("events"))
                if str(e.partition) in partitions or not partitions]
    except Exception as exc:  # noqa: BLE001 - optional source
        print(f"warning: decision-store events unavailable: {exc}", file=sys.stderr)
        return []


def labels_build(args, cfg) -> int:
    """Build labels (evaluator process only), store them, and release Train labels for A4."""
    from desk.evaluation.labels import build_labels, release_labels, store_labels
    from desk.evaluation.outcome_store import open_outcome_store
    try:
        repo = open_outcome_store(_a(args, "outcome_db"))
    except RuntimeError as exc:
        return _err(str(exc))
    labels = []
    fids = _fixture_ids(args)
    if fids:
        from desk.contracts.fixture import load_fixture
        for fid in fids:
            fx = load_fixture(fid, cfg)
            labels += build_labels(fx.plans, fx.quotes, fx.bars, fx.config, events=fx.events,
                                   actual_releases=fx.actual_releases)
    else:
        try:   # historical: plans from a run's opportunities.jsonl, quotes/bars from A2's lake
            from desk.evaluation.rundir import read_plans
            from desk.lake.sources import open_bar_source as bar_source  # type: ignore[import-not-found]
            from desk.lake.sources import open_quote_source as quote_source  # type: ignore[import-not-found]
            run_dir = resolve_run(args)
            plans = [p for p in read_plans(run_dir / RUN_FILES["opportunities"])
                     if str(p.partition) in _partitions(args)]
            events = _decision_events(_partitions(args))
            labels = build_labels(plans, quote_source(cfg), bar_source(cfg), cfg, events=events)
        except (ImportError, AttributeError, FileNotFoundError) as exc:
            return _err(f"historical label sources unavailable ({exc}); pass --fixture or wire A2 sources")
    n = store_labels(repo, labels)
    # Release from everything in the outcome store, not just this call's labels: building test labels must
    # never overwrite the released Train file with an empty Train set.
    from desk.evaluation.labels import load_labels
    all_labels = load_labels(repo)
    n_train = sum(1 for lab in all_labels if str(lab.partition) == "train")
    released = release_labels(all_labels, partitions=("train",), path=_a(args, "released_path"))
    print(f"labels: {n} stored this call; released {n_train} Train labels (all stored) -> {released}")
    return 0


def _outcome_labels(args) -> list[Label]:
    try:
        from desk.evaluation.labels import load_labels
        from desk.evaluation.outcome_store import open_outcome_store
        return load_labels(open_outcome_store(_a(args, "outcome_db")))
    except Exception as exc:  # noqa: BLE001
        print(f"warning: no outcome-store labels ({exc}); label-based metrics will be unavailable", file=sys.stderr)
        return []


def _run_forecasts(run_dir: Path) -> list[MoveForecast]:
    jl = run_dir / "move_forecasts.jsonl"
    if jl.exists():
        return [from_dict(MoveForecast, json.loads(x)) for x in jl.read_text().splitlines() if x.strip()]
    pq = run_dir / RUN_FILES["move_forecasts"]
    if pq.exists():
        try:
            import pandas as pd
            df = pd.read_parquet(pq)
            col = "json" if "json" in df.columns else None
            if col:
                return [from_dict(MoveForecast, json.loads(x)) for x in df[col]]
            out = []
            for rec in df.to_dict("records"):
                if isinstance(rec.get("quantiles"), str):
                    rec["quantiles"] = json.loads(rec["quantiles"])
                out.append(from_dict(MoveForecast, {k: (None if v != v else v) for k, v in rec.items()}))
            return out
        except Exception as exc:  # noqa: BLE001
            print(f"warning: move_forecasts.parquet unreadable ({exc})", file=sys.stderr)
    try:   # fallback: A6's factory (forecasts are sealed decision-side records issued before t_f)
        from desk.contracts.config import load_config
        from desk.forecast.store import load_move_forecasts
        return list(load_move_forecasts(load_config()))
    except Exception as exc:  # noqa: BLE001
        print(f"warning: no run forecasts and A6 factory unavailable ({exc})", file=sys.stderr)
    return []


def _seal_path(args, run_dir: Path) -> Path | None:
    p = run_dir / "manifest_seal.json"
    if p.exists():
        return p
    q = runs_root(args) / "seals" / "test" / "manifest_seal.json"
    return q if q.exists() else None


def evaluate(args, cfg) -> int:
    from desk.evaluation.scorecard import evaluate_run
    from desk.evaluation.seal import run_hashes
    try:
        run_dir = resolve_run(args)
    except FileNotFoundError as exc:
        return _err(str(exc))
    labels = _outcome_labels(args)
    forecasts = _run_forecasts(run_dir)
    events = _decision_events([])
    seal = _seal_path(args, run_dir)
    try:
        card = evaluate_run(run_dir, cfg, labels=labels, forecasts=forecasts, events=events,
                            current_hashes=run_hashes(run_dir) if seal else None, seal_path=seal)
    except RuntimeError as exc:   # sealed hashes differ: refuse to score (18.2)
        print(f"error: {exc}", file=sys.stderr)
        return 1
    print(f"scorecard -> {run_dir / RUN_FILES['scorecard_md']}")
    for h in card["hypotheses"]:
        print(f"  {h['id']}: {h['verdict']}")
    return 0


def stress(args, cfg) -> int:
    from desk.evaluation.rundir import read_run
    from desk.evaluation.stress import run_stress
    if str(_a(args, "set", "default")) != "default":
        return _err("only --set default is defined (18.9)")
    try:
        run_dir = resolve_run(args)
    except FileNotFoundError as exc:
        return _err(str(exc))
    rd = read_run(run_dir)
    quotes = None
    from desk.contracts.fixture import all_fixture_ids, load_fixture
    for fid in _fixture_ids(args) or all_fixture_ids():
        fx = load_fixture(fid, cfg)
        if fx.run_id == rd.run_id or (_fixture_ids(args) and fid in _fixture_ids(args)):
            quotes = fx.quotes
            break
    if quotes is None:
        try:
            from desk.lake.sources import open_quote_source as quote_source  # type: ignore[import-not-found]
            quotes = quote_source(cfg)
        except (ImportError, AttributeError) as exc:
            return _err(f"no quote source for {rd.run_id} ({exc})")
    try:
        doc = run_stress(rd.plans, quotes, cfg, run_dir, labels=_outcome_labels(args),
                         forecasts=_run_forecasts(run_dir))
    except ImportError as exc:
        return _err(f"replay engine unavailable: {exc}")
    print(f"stress -> {run_dir / RUN_FILES['stress']} ({len(doc['variants'])} variants)")
    return 0


def manifest_seal(args, cfg) -> int:
    from desk.evaluation.seal import git_sha, seal_manifest
    partition = _partitions(args)[0] if _a(args, "partition") else "test"
    events = _decision_events([partition])
    fids = _fixture_ids(args)
    if fids:
        from desk.contracts.fixture import load_fixture
        events = [e for fid in fids for e in load_fixture(fid, cfg).events]
    data_manifest = Path("data") / "MANIFEST.sha256"
    from desk.contracts.canonical import sha256_hex
    hashes = {"code": git_sha(), "config": cfg.hash,
              "data": sha256_hex(data_manifest.read_bytes()) if data_manifest.exists() else None,
              "prompt": os.environ.get("DESK_PROMPT_HASH"), "model": os.environ.get("DESK_MODEL_MANIFEST_HASH")}
    out_dir = Path(_a(args, "out") or runs_root(args) / "seals" / partition)
    doc = seal_manifest(events, partition, out_dir, hashes=hashes)
    print(f"sealed {doc['event_count']} {partition} events sha256={doc['events_sha256']} -> {out_dir}")
    return 0


def export(args, cfg) -> int:
    from desk.evaluation.export import export_public
    if not _a(args, "public", True):
        return _err("only --public exports are defined (6.6)")
    try:
        run_dir = resolve_run(args)
    except FileNotFoundError as exc:
        return _err(str(exc))
    out = export_public(run_dir, Path(_a(args, "out") or run_dir / "public"))
    print(f"public export -> {out}")
    return 0
