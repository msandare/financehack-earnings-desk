"""Canonical JSON serialization and deterministic identifiers (A0).

Rules (every hash in the system depends on them):
- Keys sorted, separators (",", ":"), UTF-8, no NaN/Infinity.
- Decimal -> plain string without exponent, trailing zeros stripped ("35", "12.1").
- datetime -> UTC ISO-8601 with microseconds and "Z" ("2025-10-27T19:45:00.000000Z"); naive datetimes are rejected.
- date -> "YYYY-MM-DD". Enums -> value. tuples/lists/sets(sorted) -> lists. dataclasses -> dicts of fields.
"""
from __future__ import annotations

import dataclasses
import hashlib
import json
from datetime import date, datetime, timezone
from decimal import Decimal
from enum import Enum
from typing import Any


def _dec_str(d: Decimal) -> str:
    if not d.is_finite():
        raise ValueError(f"non-finite Decimal not allowed in canonical JSON: {d}")
    s = format(d, "f")
    if "." in s:
        s = s.rstrip("0").rstrip(".")
    if s in ("-0", ""):
        s = "0"
    return s


def dt_str(dt: datetime) -> str:
    if dt.tzinfo is None:
        raise ValueError("naive datetime not allowed; use timezone-aware UTC")
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def parse_dt(s: str) -> datetime:
    """Inverse of dt_str; also accepts '+00:00' offsets and second precision."""
    if s.endswith("Z"):
        s = s[:-1] + "+00:00"
    dt = datetime.fromisoformat(s)
    if dt.tzinfo is None:
        raise ValueError(f"timestamp without timezone: {s}")
    return dt.astimezone(timezone.utc)


def to_jsonable(obj: Any) -> Any:
    if obj is None or isinstance(obj, (bool, str)):
        return obj
    if isinstance(obj, Enum):
        return obj.value
    if isinstance(obj, int):
        return obj
    if isinstance(obj, float):
        raise TypeError("float not allowed in canonical JSON; use Decimal or int")
    if isinstance(obj, Decimal):
        return _dec_str(obj)
    if isinstance(obj, datetime):
        return dt_str(obj)
    if isinstance(obj, date):
        return obj.isoformat()
    if dataclasses.is_dataclass(obj) and not isinstance(obj, type):
        return {f.name: to_jsonable(getattr(obj, f.name)) for f in dataclasses.fields(obj)}
    if isinstance(obj, dict):
        out = {}
        for k, v in obj.items():
            key = k.value if isinstance(k, Enum) else k
            if not isinstance(key, str):
                key = str(key)
            out[key] = to_jsonable(v)
        return out
    if isinstance(obj, (list, tuple)):
        return [to_jsonable(v) for v in obj]
    if isinstance(obj, (set, frozenset)):
        return sorted(to_jsonable(v) for v in obj)
    raise TypeError(f"cannot canonicalize {type(obj).__name__}")


def canonical_json(obj: Any) -> str:
    return json.dumps(to_jsonable(obj), sort_keys=True, separators=(",", ":"), ensure_ascii=False,
                      allow_nan=False)


def canonical_bytes(obj: Any) -> bytes:
    return canonical_json(obj).encode("utf-8")


def sha256_hex(data: bytes | str) -> str:
    if isinstance(data, str):
        data = data.encode("utf-8")
    return hashlib.sha256(data).hexdigest()


def content_hash(obj: Any) -> str:
    """sha256 of the canonical JSON of obj."""
    return sha256_hex(canonical_bytes(obj))


def make_id(*parts: Any) -> str:
    """Deterministic id: sha256 of the canonical JSON array of parts (64 hex chars)."""
    return content_hash(list(parts))


def intent_id(run_id: str, account_id: str, event_id: str, policy: Any, leg_ids: tuple[int, ...] | list[int],
              kind: str) -> str:
    """Section 5.2: hash(run_id, account_id, event_id, policy, leg_ids, "ENTRY" | "EXIT")."""
    if kind not in ("ENTRY", "EXIT"):
        raise ValueError(kind)
    return make_id(run_id, account_id, event_id, policy, list(leg_ids), kind)


def broker_event_id(run_id: str, intent_id_: str, frame_end: datetime, sequence: int) -> str:
    """Section 10.1: sha256(run_id, intent_id, frame_end, sequence)."""
    return make_id(run_id, intent_id_, frame_end, sequence)


def snapshot_id_for(snapshot: Any) -> str:
    """sha256 of the snapshot's canonical serialization with snapshot_id excluded."""
    d = to_jsonable(snapshot)
    d.pop("snapshot_id", None)
    return sha256_hex(json.dumps(d, sort_keys=True, separators=(",", ":"), ensure_ascii=False))
