"""Canonical JSON + sha256 used for snapshot_id, intent_id and training_row_hash.

PROVISIONAL: A0 owns canonical serialization (14.4). Rules here: keys sorted, no whitespace, UTF-8,
Decimal -> its exact str(), datetime -> ISO-8601 UTC with 'Z', date -> ISO, tuples -> lists, dataclasses -> dicts,
float is refused (money and prices must be Decimal at boundaries).
"""
from __future__ import annotations

import dataclasses
import hashlib
import json
from datetime import date, datetime, timezone
from decimal import Decimal


def _norm(o):
    if isinstance(o, bool) or o is None or isinstance(o, (int, str)):
        return o
    if isinstance(o, Decimal):
        return str(o)
    if isinstance(o, float):
        raise TypeError("float in canonical payload; convert to Decimal first")
    if isinstance(o, datetime):
        if o.tzinfo is None:
            raise TypeError("naive datetime in canonical payload")
        return o.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")
    if isinstance(o, date):
        return o.isoformat()
    if dataclasses.is_dataclass(o) and not isinstance(o, type):
        return {f.name: _norm(getattr(o, f.name)) for f in dataclasses.fields(o)}
    if isinstance(o, dict):
        return {str(k): _norm(v) for k, v in o.items()}
    if isinstance(o, (list, tuple)):
        return [_norm(v) for v in o]
    raise TypeError(f"cannot canonicalize {type(o).__name__}")


def canonical_json(obj) -> str:
    return json.dumps(_norm(obj), sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def sha256_hex(obj) -> str:
    return hashlib.sha256(canonical_json(obj).encode("utf-8")).hexdigest()


def to_jsonable(obj):
    return _norm(obj)
