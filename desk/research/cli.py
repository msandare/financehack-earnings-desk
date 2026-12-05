"""A10 CLI target for A3 (docs/CLI_TARGETS.md): `desk research run --partition train,validation`."""
from __future__ import annotations


def research_run(args, cfg) -> int:
    from desk.cli.dispatch import split_csv
    from desk.research.__main__ import main
    parts = split_csv(getattr(args, "partition", None) or "all") or ["all"]
    rc = 0
    for p in parts:
        rc = max(rc, main(["run", "--partition", p]) or 0)
    return rc
