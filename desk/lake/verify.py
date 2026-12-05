"""`desk lake verify`: every MANIFEST.sha256 entry must exist under DATA_ROOT with a matching sha256."""
from __future__ import annotations

import hashlib
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path

from .paths import DATA_ROOT, MANIFEST


@dataclass(frozen=True)
class VerifyResult:
    total: int
    passed: int
    missing: list[str]
    mismatched: list[str]

    @property
    def ok(self) -> bool:
        return self.passed == self.total and self.total > 0


def parse_manifest(path: Path) -> list[tuple[str, str]]:
    rows = []
    for line in path.read_text().splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        digest, rel = line.split(None, 1)
        rows.append((digest.lower(), rel.strip().lstrip("*")))
    return rows


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def verify(manifest: Path = MANIFEST, data_root: Path = DATA_ROOT, workers: int = 8) -> VerifyResult:
    rows = parse_manifest(manifest)

    def check(row):
        digest, rel = row
        p = data_root / rel
        if not p.is_file():
            return rel, "missing"
        return rel, "ok" if sha256_file(p) == digest else "mismatch"

    with ThreadPoolExecutor(workers) as ex:
        results = list(ex.map(check, rows))
    missing = [r for r, s in results if s == "missing"]
    mism = [r for r, s in results if s == "mismatch"]
    return VerifyResult(len(rows), sum(1 for _, s in results if s == "ok"), missing, mism)
