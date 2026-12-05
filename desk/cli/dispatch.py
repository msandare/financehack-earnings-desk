"""Lazy target resolution shared by the CLI entry point, its handlers and doctor (A10)."""
from __future__ import annotations

import ast
import importlib
import importlib.util
import sys
from collections.abc import Callable

NOT_IMPLEMENTED_RC = 3


def split_csv(value: str | None) -> list[str]:
    """'a, b,,c' -> ['a', 'b', 'c']; None -> []."""
    return [p.strip() for p in (value or "").split(",") if p.strip()]


def resolve_target(spec: str) -> Callable | None:
    """Import ``module`` from ``"module:function"`` and return the function, or None if either is missing.

    Only a missing target module (or its package) counts as "missing"; an ImportError raised from inside an
    existing module is a real bug and propagates.
    """
    mod_name, _, fn_name = spec.partition(":")
    try:
        mod = importlib.import_module(mod_name)
    except ModuleNotFoundError as e:
        if e.name and (mod_name == e.name or mod_name.startswith(e.name + ".")):
            return None
        raise
    fn = getattr(mod, fn_name, None)
    return fn if callable(fn) else None


def not_implemented(command: str, spec: str, owner: str) -> int:
    print(f"desk {command}: not implemented yet (owner {owner}): {spec}", file=sys.stderr)
    return NOT_IMPLEMENTED_RC


def target_status(spec: str) -> str:
    """'present' | 'missing module' | 'missing function' WITHOUT importing the target module.

    Uses find_spec (imports parent packages only) and parses the module source for a top-level definition.
    """
    mod_name, _, fn_name = spec.partition(":")
    if mod_name in sys.modules:
        return "present" if callable(getattr(sys.modules[mod_name], fn_name, None)) else "missing function"
    try:
        found = importlib.util.find_spec(mod_name)
    except (ModuleNotFoundError, ValueError):
        found = None
    if found is None:
        return "missing module"
    origin = found.origin
    if not origin or not origin.endswith(".py"):
        return "present"  # compiled/namespace module: cannot inspect cheaply; assume present
    try:
        with open(origin, encoding="utf-8") as fh:
            tree = ast.parse(fh.read(), filename=origin)
    except (OSError, SyntaxError, ValueError):
        return "unparseable module"
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)) and node.name == fn_name:
            return "present"
        if isinstance(node, (ast.Assign, ast.AnnAssign)):
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            if any(isinstance(t, ast.Name) and t.id == fn_name for t in targets):
                return "present"
        if isinstance(node, (ast.Import, ast.ImportFrom)) and any(
                (a.asname or a.name.split(".")[0]) == fn_name for a in node.names):
            return "present"
    return "missing function"
