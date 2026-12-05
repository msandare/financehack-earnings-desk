"""Document store (contracts.protocols.Repository) in SQLite and in memory (A7, section 11.2).

Documents are canonical-JSON dicts. put() is idempotent on (collection, key, content hash); a different hash
under the same key on an immutable put raises ConflictError. SQLite uses journal_mode=DELETE (WAL has caused
SIGBUS crashes on macOS).
"""
from __future__ import annotations

import json
import sqlite3
import threading
from pathlib import Path

from desk.contracts.canonical import canonical_json, sha256_hex, to_jsonable


class ConflictError(Exception):
    """Same key, different content, on an immutable collection/put."""


def _canon(doc: dict) -> tuple[str, str, dict]:
    if not isinstance(doc, dict):
        raise TypeError("documents must be dicts")
    text = canonical_json(doc)
    return text, sha256_hex(text), json.loads(text)


def _matches(doc: dict, equals: dict) -> bool:
    for k, v in equals.items():
        if k not in doc or doc[k] != to_jsonable(v):
            return False
    return True


class InMemoryDocStore:
    """Unit-test adapter (does not pass the restart gate)."""

    def __init__(self) -> None:
        self._data: dict[str, dict[str, tuple[str, str, bool]]] = {}

    def put(self, collection: str, key: str, doc: dict, *, immutable: bool = True) -> bool:
        text, h, _ = _canon(doc)
        coll = self._data.setdefault(collection, {})
        cur = coll.get(key)
        if cur is not None:
            if cur[1] == h:
                return False
            if immutable or cur[2]:
                raise ConflictError(f"{collection}/{key}: content hash differs from stored document")
        coll[key] = (text, h, immutable)
        return True

    def get(self, collection: str, key: str) -> dict | None:
        cur = self._data.get(collection, {}).get(key)
        return json.loads(cur[0]) if cur else None

    def all(self, collection: str) -> list[dict]:
        return [json.loads(v[0]) for _, v in sorted(self._data.get(collection, {}).items())]

    def find(self, collection: str, **equals: object) -> list[dict]:
        return [d for d in self.all(collection) if _matches(d, equals)]


class SqliteDocStore:
    def __init__(self, path: str | Path):
        self.path = str(path)
        if self.path != ":memory:":
            Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._conn = sqlite3.connect(self.path, check_same_thread=False)
        self._conn.execute("PRAGMA journal_mode=DELETE")
        self._conn.execute(
            "CREATE TABLE IF NOT EXISTS documents (collection TEXT NOT NULL, key TEXT NOT NULL, "
            "hash TEXT NOT NULL, immutable INTEGER NOT NULL, doc TEXT NOT NULL, PRIMARY KEY (collection, key))")
        self._conn.commit()

    def close(self) -> None:
        self._conn.close()

    def put(self, collection: str, key: str, doc: dict, *, immutable: bool = True) -> bool:
        text, h, _ = _canon(doc)
        with self._lock:
            row = self._conn.execute("SELECT hash, immutable FROM documents WHERE collection=? AND key=?",
                                     (collection, key)).fetchone()
            if row is not None:
                if row[0] == h:
                    return False
                if immutable or row[1]:
                    raise ConflictError(f"{collection}/{key}: content hash differs from stored document")
            self._conn.execute(
                "INSERT OR REPLACE INTO documents (collection, key, hash, immutable, doc) VALUES (?,?,?,?,?)",
                (collection, key, h, 1 if immutable else 0, text))
            self._conn.commit()
            return True

    def get(self, collection: str, key: str) -> dict | None:
        row = self._conn.execute("SELECT doc FROM documents WHERE collection=? AND key=?",
                                 (collection, key)).fetchone()
        return json.loads(row[0]) if row else None

    def all(self, collection: str) -> list[dict]:
        rows = self._conn.execute("SELECT doc FROM documents WHERE collection=? ORDER BY key",
                                  (collection,)).fetchall()
        return [json.loads(r[0]) for r in rows]

    def find(self, collection: str, **equals: object) -> list[dict]:
        return [d for d in self.all(collection) if _matches(d, equals)]
