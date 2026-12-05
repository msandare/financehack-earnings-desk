"""Run directories and run cards (A10; sections 16.2, 16.3, 22.1 rule 7).

Every run lives in ``<runs_root>/<run_id>/``; ``<runs_root>/LAST`` names the most recent one so ``--run last``
resolves without guessing. ``run.json`` is a canonical-JSON ``RunCard``.

Secrets: a run card never contains an environment-variable value. ``write_run_card`` refuses to write a card
whose text contains the value of any secret variable (or the outcome-store path) set in this process.
"""
from __future__ import annotations

import json
import os
import re
import subprocess
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

from desk.contracts.canonical import sha256_hex, to_jsonable
from desk.contracts.config import REPO_ROOT, Config
from desk.contracts.enums import Mode
from desk.contracts.env import DESK_OUTCOME_DB, DESK_RUNS_DIR, RUN_FILES, SECRET_VARS
from desk.contracts.types import RunCard

LAST_FILE = "LAST"
DEFAULT_RUNS_DIR = "runs"
DATA_MANIFEST = REPO_ROOT / "data" / "MANIFEST.sha256"
_RUN_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")
# Values shorter than this are not scanned for (too likely to collide with hex digests by chance).
_MIN_SECRET_LEN = 8


# --------------------------------------------------------------------------- run directories


def default_runs_root(explicit: str | Path | None = None) -> Path:
    """``explicit`` if given, else $DESK_RUNS_DIR, else ./runs (relative to the working directory)."""
    if explicit:
        return Path(explicit)
    env = os.environ.get(DESK_RUNS_DIR)
    return Path(env) if env else Path(DEFAULT_RUNS_DIR)


def _check_run_id(run_id: str) -> str:
    if not isinstance(run_id, str) or not _RUN_ID_RE.match(run_id) or ".." in run_id:
        raise ValueError(f"invalid run_id {run_id!r}: use letters, digits, '.', '_' or '-' (no path separators)")
    return run_id


def mark_last(runs_root: str | Path, run_dir: str | Path) -> None:
    """Point ``<runs_root>/LAST`` at ``run_dir`` (by name when it lives under runs_root, else absolute)."""
    root = Path(runs_root)
    rd = Path(run_dir)
    root.mkdir(parents=True, exist_ok=True)
    try:
        ref = str(rd.resolve().relative_to(root.resolve()))
    except ValueError:
        ref = str(rd.resolve())
    (root / LAST_FILE).write_text(ref + "\n", encoding="utf-8")


def new_run_dir(runs_root: str | Path, run_id: str) -> Path:
    """Create ``<runs_root>/<run_id>/`` (re-using it if it exists) and point LAST at it."""
    root = Path(runs_root)
    rd = root / _check_run_id(run_id)
    rd.mkdir(parents=True, exist_ok=True)
    mark_last(root, rd)
    return rd


def _card_created_at(run_dir: Path) -> str:
    try:
        return str(json.loads((run_dir / RUN_FILES["run_card"]).read_text(encoding="utf-8")).get("created_at", ""))
    except (OSError, ValueError, AttributeError):
        return ""


def resolve_run(runs_root: str | Path, ref: str | Path | None) -> Path:
    """Resolve ``--run`` to a run directory.

    "last" (or None) -> the directory named in ``<runs_root>/LAST``; if LAST is missing, the run whose run card
    has the latest ``created_at``. Otherwise ``ref`` is an existing directory path or a run id under runs_root.
    Raises FileNotFoundError when nothing matches.
    """
    root = Path(runs_root)
    if ref is None or str(ref) == "last":
        last = root / LAST_FILE
        if last.is_file():
            name = last.read_text(encoding="utf-8").strip()
            cand = Path(name) if Path(name).is_absolute() else root / name
            if cand.is_dir():
                return cand
            raise FileNotFoundError(f"{last} points at {name!r}, which does not exist")
        runs = [p for p in root.iterdir() if p.is_dir() and (p / RUN_FILES["run_card"]).is_file()] \
            if root.is_dir() else []
        if not runs:
            raise FileNotFoundError(f"no runs under {root} (no {LAST_FILE} file and no run.json)")
        return max(runs, key=lambda p: (_card_created_at(p), p.stat().st_mtime))
    p = Path(ref)
    if p.is_dir():
        return p
    cand = root / str(ref)
    if cand.is_dir():
        return cand
    raise FileNotFoundError(f"run {str(ref)!r} not found (looked for {p} and {cand})")


# --------------------------------------------------------------------------- run-card fields


def git_sha(repo: str | Path = REPO_ROOT) -> str:
    """``git rev-parse HEAD`` of the checkout, or "unknown" (no git, not a repo, timeout)."""
    try:
        out = subprocess.run(["git", "rev-parse", "HEAD"], cwd=str(repo), capture_output=True, text=True,
                             timeout=5, check=False)
    except (OSError, subprocess.SubprocessError):
        return "unknown"
    sha = out.stdout.strip()
    return sha if out.returncode == 0 and re.fullmatch(r"[0-9a-f]{7,64}", sha) else "unknown"


def git_dirty(repo: str | Path = REPO_ROOT) -> bool | None:
    """True when tracked files differ from HEAD; None when git is unavailable."""
    try:
        out = subprocess.run(["git", "status", "--porcelain", "--untracked-files=no"], cwd=str(repo),
                             capture_output=True, text=True, timeout=5, check=False)
    except (OSError, subprocess.SubprocessError):
        return None
    return bool(out.stdout.strip()) if out.returncode == 0 else None


def data_manifest_hash(path: str | Path | None = None) -> str | None:
    """sha256 of data/MANIFEST.sha256 when present (None otherwise)."""
    p = Path(path) if path else DATA_MANIFEST
    return sha256_hex(p.read_bytes()) if p.is_file() else None


def _sponsor_enabled(name: str, conf: dict) -> bool:
    if name == "youcom":
        return bool(conf.get("enabled_prospective")) or bool(conf.get("enabled_historical"))
    if name == "cognee":
        return False  # build-time memory only; never a runtime component (22.8)
    return bool(conf.get("enabled", False))


def sponsor_block(cfg: Config | None, usage: dict | None = None) -> dict:
    """22.1 rule 7: every sponsor service in config, whether it is enabled, its plan/version and usage counts.

    ``usage`` maps sponsor name -> {"version": str, "usage": {counter: int}} (anything else is ignored).
    A sponsor is "active" only when enabled in config AND it reports non-zero usage.
    """
    conf_all = (cfg.get("sponsors", {}) if cfg is not None else {}) or {}
    usage = usage or {}
    out: dict[str, dict] = {}
    for name in sorted(set(conf_all) | set(usage)):
        conf = conf_all.get(name) or {}
        rep = usage.get(name) or {}
        counts = rep.get("usage", {}) if isinstance(rep, dict) else {}
        counts = {str(k): int(v) for k, v in counts.items()} if isinstance(counts, dict) else {}
        enabled = _sponsor_enabled(name, conf)
        entry: dict[str, Any] = {
            "enabled": enabled,
            "active": enabled and any(v > 0 for v in counts.values()),
            "plan": conf.get("tier") if name == "mongodb" else None,
            "version": str(rep["version"]) if isinstance(rep, dict) and rep.get("version") else None,
            "usage": counts,
        }
        if name == "youcom":
            entry["enabled_prospective"] = bool(conf.get("enabled_prospective", False))
            entry["enabled_historical"] = bool(conf.get("enabled_historical", False))
        if name == "cognee":
            entry["build_time_only"] = True
        if name not in conf_all:
            entry["note"] = "reported usage but absent from config"
        out[name] = entry
    return out


def _norm_adapters(adapters: dict | None) -> dict:
    out = {}
    for name, v in (adapters or {}).items():
        if isinstance(v, dict):
            out[str(name)] = {"impl": str(v.get("impl", "unknown")), "durable": bool(v.get("durable", False)),
                              **{str(k): v[k] for k in v if k not in ("impl", "durable")}}
        else:
            out[str(name)] = {"impl": str(v), "durable": False}
    return out


def _norm_money(d: dict | None) -> dict:
    out = {}
    for k, v in (d or {}).items():
        out[str(k)] = v if isinstance(v, Decimal) else Decimal(str(v))
    return out


def _secret_values() -> dict[str, str]:
    names = (*SECRET_VARS, DESK_OUTCOME_DB)
    return {n: os.environ[n] for n in names if len(os.environ.get(n, "")) >= _MIN_SECRET_LEN}


def assert_no_secrets(text: str) -> None:
    """Raise ValueError if ``text`` contains the value of a secret env var (the variable NAME is reported)."""
    leaked = sorted(n for n, v in _secret_values().items() if v in text)
    if leaked:
        raise ValueError(f"refusing to write: text contains the value of {', '.join(leaked)}")


def write_run_card(run_dir: str | Path, *, run_id: str, mode: Mode | str, cfg: Config | None, adapters: dict,
                   provider_costs: dict, model_artifact_ids: dict, sponsors: dict | None,
                   sealed_hashes: dict | None = None, notes: str = "",
                   created_at: datetime | None = None) -> Path:
    """Write ``<run_dir>/run.json`` (canonical-JSON RunCard, pretty-printed) and return its path."""
    rd = Path(run_dir)
    rd.mkdir(parents=True, exist_ok=True)
    dirty = git_dirty()
    note_parts = [notes] if notes else []
    if dirty:
        note_parts.append("git_dirty=true")
    card = RunCard(
        run_id=_check_run_id(run_id),
        mode=Mode(str(mode).upper()) if not isinstance(mode, Mode) else mode,
        created_at=created_at or datetime.now(UTC),
        git_sha=git_sha(),
        config_hash=cfg.hash if cfg is not None else "unknown",
        data_manifest_hash=data_manifest_hash(),
        model_artifact_ids=dict(model_artifact_ids or {}),
        adapters=_norm_adapters(adapters),
        provider_costs_usd=_norm_money(provider_costs),
        sponsors=sponsor_block(cfg, sponsors),
        sealed_hashes=dict(sealed_hashes or {}),
        notes="; ".join(note_parts),
    )
    text = json.dumps(to_jsonable(card), sort_keys=True, indent=2, ensure_ascii=False, allow_nan=False) + "\n"
    assert_no_secrets(text)
    path = rd / RUN_FILES["run_card"]
    path.write_text(text, encoding="utf-8")
    return path


def read_run_card(run_dir: str | Path) -> dict | None:
    p = Path(run_dir) / RUN_FILES["run_card"]
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
