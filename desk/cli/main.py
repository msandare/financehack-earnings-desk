"""CLI entry (A10 replaces this stub with the section 16.2 command surface)."""
from __future__ import annotations

import sys


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    print("desk CLI: A10 in progress; commands per TDD section 16.2", file=sys.stderr)
    return 2 if argv else 0
