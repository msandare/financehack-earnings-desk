"""Sealing (sections 4.6, 18.2): the test event list hash plus code/config/prompt/model/data hashes.

`desk evaluate` refuses to score a run whose recorded hashes differ from the seal.
"""
from __future__ import annotations

import json
import subprocess
from collections.abc import Iterable
from datetime import UTC, datetime
from pathlib import Path

from desk.contracts.canonical import canonical_json, content_hash, to_jsonable

SEAL_FILE = "manifest_seal.json"
HASH_KEYS = ("code", "config", "prompt", "model", "data")


def events_hash(events: Iterable) -> str:
    """sha256 of the canonical JSON list of events sorted by (event_id, canonical form)."""
    items = sorted((to_jsonable(e) for e in events),
                   key=lambda d: (str(d.get("event_id", "")) if isinstance(d, dict) else "", canonical_json(d)))
    return content_hash(items)


def seal_manifest(events: Iterable, partition: str, out_dir: str | Path, *, hashes: dict) -> dict:
    """Write out_dir/manifest_seal.json and return its content."""
    evs = list(events)
    doc = {
        "partition": str(getattr(partition, "value", partition)),
        "event_ids": sorted(str(to_jsonable(e)["event_id"]) for e in evs),
        "event_count": len(evs),
        "events_sha256": events_hash(evs),
        "hashes": {str(k): (None if v is None else str(v)) for k, v in sorted(hashes.items())},
        "sealed_at": to_jsonable(datetime.now(UTC)),
    }
    doc["seal_sha256"] = content_hash({k: v for k, v in doc.items() if k != "sealed_at"})
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    (out / SEAL_FILE).write_text(canonical_json(doc) + "\n", encoding="utf-8")
    return doc


def read_seal(path: str | Path) -> dict | None:
    p = Path(path)
    if p.is_dir():
        p = p / SEAL_FILE
    if not p.exists():
        return None
    return json.loads(p.read_text(encoding="utf-8"))


def verify_seal(run_dir: str | Path, current_hashes: dict, *, seal_path: str | Path | None = None) -> list[str]:
    """Problems comparing the seal with `current_hashes` ([] = consistent).

    Looks for `seal_path`, else run_dir/manifest_seal.json, else run.json `sealed_hashes`. A missing seal returns
    ["NO_SEAL: ..."] (callers treat that as an unsealed, development-data run, not as a mismatch).
    Every hash present in both is compared; `events_sha256` in current_hashes is compared to the sealed list.
    """
    seal = read_seal(seal_path) if seal_path else read_seal(run_dir)
    sealed: dict = {}
    if seal is not None:
        sealed = dict(seal.get("hashes") or {})
        if seal.get("events_sha256"):
            sealed["events_sha256"] = seal["events_sha256"]
    else:
        card = Path(run_dir) / "run.json"
        if card.exists():
            sealed = dict(json.loads(card.read_text(encoding="utf-8")).get("sealed_hashes") or {})
    if not sealed:
        return [f"NO_SEAL: no {SEAL_FILE} or run.json sealed_hashes for {run_dir}"]
    problems = []
    for k in sorted(sealed):
        if k not in current_hashes:
            continue
        cur = current_hashes[k]
        if (None if cur is None else str(cur)) != sealed[k]:
            problems.append(f"MISMATCH {k}: sealed {sealed[k]} != current {cur}")
    return problems


def is_mismatch(problems: list[str]) -> bool:
    return any(p.startswith("MISMATCH") for p in problems)


def git_sha(cwd: str | Path | None = None) -> str | None:
    try:
        r = subprocess.run(["git", "rev-parse", "HEAD"], cwd=cwd, capture_output=True, text=True, timeout=10)
        return (r.stdout.strip() or None) if r.returncode == 0 else None
    except (OSError, subprocess.SubprocessError):
        return None


def run_hashes(run_dir: str | Path) -> dict:
    """Hashes recorded on a run card (run.json), mapped to seal keys."""
    card = Path(run_dir) / "run.json"
    if not card.exists():
        return {}
    rc = json.loads(card.read_text(encoding="utf-8"))
    out = {}
    if rc.get("git_sha"):
        out["code"] = rc["git_sha"]
    if rc.get("config_hash"):
        out["config"] = rc["config_hash"]
    if rc.get("data_manifest_hash"):
        out["data"] = rc["data_manifest_hash"]
    if rc.get("model_artifact_ids"):
        out["model"] = content_hash(rc["model_artifact_ids"])
    return out
