"""A10 CLI targets for A2 (docs/CLI_TARGETS.md): thin wrappers over `python -m desk.lake`."""
from __future__ import annotations


def lake_verify(args, cfg) -> int:
    from desk.lake.__main__ import main
    argv = ["verify"]
    if getattr(args, "manifest", None):
        argv += ["--manifest", str(args.manifest)]
    return main(argv)


def carryforward_check(args, cfg) -> int:
    from desk.lake.__main__ import main
    return main(["carryforward-check", "--case", getattr(args, "case", None) or "NXPI-2025Q3"])
