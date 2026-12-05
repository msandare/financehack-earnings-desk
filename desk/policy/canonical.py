"""Thin re-export of A0's canonical JSON / hashing (desk.contracts.canonical). Nothing is re-implemented here."""
from desk.contracts.canonical import (canonical_json, content_hash, intent_id, snapshot_id_for,  # noqa: F401
                                      to_jsonable)


def sha256_hex(obj) -> str:
    """sha256 of the canonical JSON of obj (A0 rules)."""
    return content_hash(obj)
