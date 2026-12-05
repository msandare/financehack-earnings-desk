"""A10 CLI targets for A1 (docs/CLI_TARGETS.md): thin wrappers over `python -m desk.providers.events`."""
from __future__ import annotations


def calendar_build(args, cfg) -> int:
    from desk.providers.events.__main__ import main
    return main(["build"]) or 0


def calendar_check(args, cfg) -> int:
    from desk.providers.events.__main__ import main
    return main(["check"]) or 0
