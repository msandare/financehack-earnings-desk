"""Config validation for config/hack.yaml (A10; sections 16.1, 22.1, 22.9).

``validate_config(cfg) -> (errors, warnings)``. Errors make every command exit 2 before it runs; warnings are
printed. The YAML must be secret-free: secret-looking keys with values, credentials embedded in URIs, or the value
of a set secret env var are errors.
"""
from __future__ import annotations

import os
import re
from datetime import date
from decimal import Decimal, InvalidOperation
from itertools import pairwise
from typing import Any

from desk.contracts.config import Config
from desk.contracts.env import SECRET_VARS

REQUIRED_TOP = ("version", "universe", "calendar", "timing", "selection", "models", "mandate", "evaluation")
_HHMM = re.compile(r"^([01]\d|2[0-3]):[0-5]\d$")
_SECRET_KEY = re.compile(r"(api[_-]?key|secret|token|password|passwd|credential)", re.IGNORECASE)
_URI_CREDS = re.compile(r"://[^/\s:@]+:[^/\s@]+@")


def _d(x: Any) -> Decimal | None:
    try:
        return Decimal(str(x))
    except (InvalidOperation, ValueError, TypeError):
        return None


def _date(x: Any) -> date | None:
    if isinstance(x, date):
        return x
    try:
        return date.fromisoformat(str(x))
    except ValueError:
        return None


def _walk(node: Any, path: str = ""):
    if isinstance(node, dict):
        for k, v in node.items():
            p = f"{path}.{k}" if path else str(k)
            yield p, str(k), v
            yield from _walk(v, p)
    elif isinstance(node, list):
        for i, v in enumerate(node):
            yield from _walk(v, f"{path}[{i}]")


def validate_config(cfg: Config) -> tuple[list[str], list[str]]:
    errors: list[str] = []
    warnings: list[str] = []
    raw = cfg.raw if isinstance(cfg.raw, dict) else {}

    for k in REQUIRED_TOP:
        if k not in raw:
            errors.append(f"missing top-level key '{k}'")

    uni = raw.get("universe")
    if not isinstance(uni, list) or not uni or not all(isinstance(u, str) and u.isupper() for u in uni):
        errors.append("universe must be a non-empty list of upper-case tickers")
    elif len(set(uni)) != len(uni):
        errors.append("universe has duplicate tickers")

    # calendar partitions: each [start, end], ordered and non-overlapping train < validation < test
    parts = cfg.get("calendar.partitions") or {}
    spans = []
    for name in ("train", "validation", "test"):
        span = parts.get(name)
        if not (isinstance(span, list) and len(span) == 2):
            errors.append(f"calendar.partitions.{name} must be [start, end]")
            continue
        a, b = _date(span[0]), _date(span[1])
        if a is None or b is None or a > b:
            errors.append(f"calendar.partitions.{name} must be two ISO dates with start <= end")
            continue
        spans.append((name, a, b))
    for (n1, _, e1), (n2, s2, _) in pairwise(spans):
        if not e1 < s2:
            errors.append(f"calendar.partitions: {n1} must end before {n2} starts")

    # mandate (Config already parsed the numbers; check ranges)
    m = cfg.mandate
    if m.starting_equity_usd <= 0:
        errors.append("mandate.starting_equity_usd must be > 0")
    if not (Decimal(0) < m.position_cap_fraction <= Decimal(1)):
        errors.append("mandate.position_cap_fraction must be in (0, 1]")
    if m.target_premium_usd <= 0 or m.target_premium_usd > m.position_cap_usd:
        errors.append("mandate.target_premium_usd must be > 0 and <= the position cap")
    if m.max_concurrent < 1:
        errors.append("mandate.max_concurrent must be >= 1")
    if m.fee_per_contract_side_usd < 0:
        errors.append("mandate.fee_per_contract_side_usd must be >= 0")
    if m.always_buy_limit_multiplier < 1:
        errors.append("mandate.always_buy_limit_multiplier must be >= 1")
    if m.surplus_min_usd < 0 or m.surplus_fraction_of_premium < 0:
        errors.append("mandate.surplus_* must be >= 0")

    # timing
    t = cfg.timing
    for label, v in (("timing.last_entry", t.last_entry), ("timing.research_start", t.research_start),
                     ("timing.runup.entry", t.runup_entry), ("timing.runup.exit", t.runup_exit),
                     ("timing.through.entry", t.through_entry),
                     ("timing.through.exit_next_session", t.through_exit_next_session),
                     ("timing.through.forecast_issue", t.through_forecast_issue)):
        if not _HHMM.match(v):
            errors.append(f"{label} must be HH:MM (got {v!r})")
    if t.order_validity_s <= 0:
        errors.append("timing.order_validity_s must be > 0")
    if t.schedule_refresh_before_t0_s <= 0:
        errors.append("timing.schedule_refresh_before_t0_s must be > 0")
    if _HHMM.match(t.through_entry) and _HHMM.match(t.last_entry) and not t.through_entry < t.last_entry:
        errors.append("timing.through.entry must be before timing.last_entry")
    if _HHMM.match(t.through_forecast_issue) and _HHMM.match(t.through_entry) \
            and not t.through_forecast_issue < t.through_entry:
        errors.append("timing.through.forecast_issue must be before timing.through.entry")

    # selection
    f, lab = _d(cfg.get("selection.funded_max_spread")), _d(cfg.get("selection.label_max_spread"))
    if f is None or lab is None or not (Decimal(0) < f <= lab <= Decimal(1)):
        errors.append("selection: need 0 < funded_max_spread <= label_max_spread <= 1")

    # evaluation
    ev = cfg.evaluation
    if not (Decimal(0) < ev.interval < Decimal(1)):
        errors.append("evaluation.bootstrap.interval must be in (0, 1)")
    if ev.resamples < 1:
        errors.append("evaluation.bootstrap.resamples must be >= 1")

    # sponsors: flags default false until qualification (22.1 rule 2)
    sponsors = raw.get("sponsors") or {}
    if not isinstance(sponsors, dict):
        errors.append("sponsors must be a mapping")
        sponsors = {}
    for name, conf in sponsors.items():
        if not isinstance(conf, dict):
            errors.append(f"sponsors.{name} must be a mapping")
            continue
        for k, v in conf.items():
            if k.startswith("enabled") and not isinstance(v, bool):
                errors.append(f"sponsors.{name}.{k} must be true or false")
            elif k.startswith("enabled") and v:
                warnings.append(f"sponsors.{name}.{k} is true: requires its 22.11 qualification test to pass")

    # secret hygiene (16.1: the YAML is secret-free)
    secret_vals = {n: os.environ[n] for n in SECRET_VARS if len(os.environ.get(n, "")) >= 8}
    for path, key, v in _walk(raw):
        if _SECRET_KEY.search(key) and isinstance(v, str) and v.strip():
            errors.append(f"{path}: secret-looking key with a value; secrets belong in env vars only")
        if isinstance(v, str):
            if _URI_CREDS.search(v):
                errors.append(f"{path}: URI with embedded credentials; use an env var")
            for n, sv in secret_vals.items():
                if sv in v:
                    errors.append(f"{path}: contains the value of {n}")
    return errors, warnings
