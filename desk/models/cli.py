"""A10 CLI targets for A4 (docs/CLI_TARGETS.md). `train` is a dry run that prints support and tau
(14.4 acceptance); `models freeze` fits on the Train partition and writes the frozen artifacts."""
from __future__ import annotations


def _config_argv(args) -> list[str]:
    p = getattr(args, "config_path", None) or getattr(args, "config", None)
    return ["--config", str(p)] if p else []


def train(args, cfg) -> int:
    from desk.models.__main__ import main
    return main(["train", "--partition", getattr(args, "partition", None) or "train", "--dry-run",
                 *_config_argv(args)]) or 0


def models_freeze(args, cfg) -> int:
    from desk.models.__main__ import main
    return main(["train", "--partition", "train", *_config_argv(args)]) or 0
