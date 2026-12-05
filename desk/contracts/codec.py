"""Decode canonical-JSON dicts back into contract dataclasses (inverse of canonical.to_jsonable)."""
from __future__ import annotations

import dataclasses
import types
import typing
from datetime import date, datetime
from decimal import Decimal
from enum import Enum
from typing import Any, TypeVar

from desk.contracts.canonical import parse_dt

T = TypeVar("T")
_HINTS: dict[type, dict[str, Any]] = {}


def _hints(cls: type) -> dict[str, Any]:
    if cls not in _HINTS:
        _HINTS[cls] = typing.get_type_hints(cls)
    return _HINTS[cls]


def _decode(tp: Any, v: Any) -> Any:
    if v is None:
        return None
    origin = typing.get_origin(tp)
    args = typing.get_args(tp)
    if origin in (typing.Union, types.UnionType):
        non_none = [a for a in args if a is not type(None)]
        last_err: Exception | None = None
        for a in non_none:
            try:
                return _decode(a, v)
            except (TypeError, ValueError, KeyError) as e:  # try next member
                last_err = e
        if last_err:
            raise last_err
        return v
    if origin is typing.Literal:
        return v
    if origin is tuple:
        if len(args) == 2 and args[1] is Ellipsis:
            return tuple(_decode(args[0], x) for x in v)
        if args:
            return tuple(_decode(a, x) for a, x in zip(args, v))
        return tuple(v)
    if origin is list:
        return [_decode(args[0] if args else Any, x) for x in v]
    if origin is dict or tp is dict:
        return dict(v)
    if tp is Any:
        return v
    if isinstance(tp, type):
        if issubclass(tp, Enum):
            return tp(v)
        if tp is Decimal:
            return Decimal(str(v))
        if tp is datetime:
            return parse_dt(v) if isinstance(v, str) else v
        if tp is date:
            return date.fromisoformat(v) if isinstance(v, str) else v
        if tp is bool:
            return bool(v)
        if tp is int:
            return int(v)
        if tp is str:
            return str(v)
        if dataclasses.is_dataclass(tp):
            return from_dict(tp, v)
    return v


def from_dict(cls: type[T], d: dict) -> T:
    """Build dataclass `cls` from a canonical dict. Unknown keys are ignored (additive contracts)."""
    hints = _hints(cls)
    kwargs = {}
    for f in dataclasses.fields(cls):  # type: ignore[arg-type]
        if f.name in d:
            kwargs[f.name] = _decode(hints[f.name], d[f.name])
    return cls(**kwargs)  # type: ignore[call-arg]
