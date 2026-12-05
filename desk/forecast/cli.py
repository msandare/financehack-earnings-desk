"""A10 CLI targets for A6 (docs/CLI_TARGETS.md): thin wrappers over `python -m desk.forecast`."""
from __future__ import annotations


def forecast_run(args, cfg) -> int:
    from desk.forecast.__main__ import main
    return main(["run", "--cohort", getattr(args, "cohort", None) or "shared"]) or 0


def seal_prospective(args, cfg) -> int:
    from desk.cli.dispatch import split_csv
    from desk.forecast.__main__ import main
    # CLI_TARGETS example uses "AVGO-FY2026Q4"; Workstream A event ids are WF-0 style "AVGO-2026Q4".
    ids = [e.replace("-FY", "-") for e in (split_csv(getattr(args, "events", None) or "") or [])]
    argv = ["seal-prospective"] + (["--events", ",".join(ids)] if ids else [])
    return main(argv) or 0


def canary(args, cfg) -> int:
    from desk.forecast.__main__ import main
    return main(["canary"]) or 0
