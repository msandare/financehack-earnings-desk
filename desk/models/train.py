"""A4 trainer: Train-partition labels (released by A9) + t0 features -> frozen artifacts (7.8).

Inputs
  $LAKE_ROOT/labels/train_labels.parquet  event_id, policy, y, p0, b_exit, a_fill, label_available_at [, label_id]
  $LAKE_ROOT/policy/opportunities_train.parquet  (desk.policy features; t0 features only: p0, im0, ratio, ...)
  $LAKE_ROOT/research/features.parquet    event_id, G1 [, available_at]
  $LAKE_ROOT/calendar/events.parquet      partition
Outputs (non-dry-run)
  $LAKE_ROOT/models/<model_id>.json, $LAKE_ROOT/models/FROZEN_<policy>.json (bundle index, artifact sha256s)
"""
from __future__ import annotations

import json
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path

import pandas as pd

from desk.models.features import _dec, g1_from_frame, q12
from desk.models.pricing import TrainingRow, fit_all
from desk.policy.canonical import canonical_json, sha256_hex
from desk.policy.config import DeskConfig, lake_root

POLICIES = ("RUNUP", "THROUGH")


def _utc(x) -> datetime:
    t = pd.Timestamp(x)
    t = t.tz_localize("UTC") if t.tzinfo is None else t.tz_convert("UTC")
    return t.to_pydatetime()


def labels_path() -> Path:
    return lake_root() / "labels" / "train_labels.parquet"


def opportunities_path(partition: str = "train") -> Path:
    return lake_root() / "policy" / f"opportunities_{partition}.parquet"


def load_training_rows(policy: str, decision_cutoff: datetime, *, labels: pd.DataFrame | None = None,
                       feats: pd.DataFrame | None = None, research: pd.DataFrame | None = None,
                       events: pd.DataFrame | None = None, partitions=("train", "dev"),
                       max_spread: Decimal | None = Decimal("0.08")) -> tuple[list[TrainingRow], dict]:
    """Rows of `policy` whose label_available_at is strictly before decision_cutoff, Train partition only.

    Labels with 0.08 < s0 <= 0.25 are recorded for measuring the spread filter (7.1) but are NOT used to fit
    funded models (max_spread=None disables this exclusion for the filter-effect analysis).
    """
    if labels is None:
        labels = pd.read_parquet(labels_path())
    if feats is None:
        feats = pd.read_parquet(opportunities_path("train"))
    if research is None:
        rp = lake_root() / "research" / "features.parquet"
        research = pd.read_parquet(rp) if rp.exists() else None
    if events is None:
        ep = lake_root() / "calendar" / "events.parquet"
        events = pd.read_parquet(ep) if ep.exists() else None
    audit = {"labels_in": 0, "refused_not_before_cutoff": 0, "refused_partition": 0, "missing_features": 0,
             "missing_y": 0, "excluded_spread_above_funded": 0}
    lab = labels[labels["policy"] == policy]
    audit["labels_in"] = int(len(lab))
    audit["label_provenance"] = sorted(set(lab["provenance"].astype(str))) if "provenance" in lab.columns else ["A9"]
    if events is not None and "partition" in events.columns:
        part = dict(zip(events["event_id"], events["partition"]))
        keep = lab["event_id"].map(lambda e: part.get(e) in partitions)
        audit["refused_partition"] = int((~keep).sum())
        lab = lab[keep]
    la = pd.to_datetime(lab["label_available_at"], utc=True)
    ok = la < pd.Timestamp(_utc(decision_cutoff))   # strictly before the decision (4.6, 7.2)
    audit["refused_not_before_cutoff"] = int((~ok).sum())
    lab = lab[ok]
    f = feats[feats["policy"] == policy].set_index("event_id")
    rows = []
    for r in lab.itertuples(index=False):
        y = _dec(r.y)
        if y is None:
            audit["missing_y"] += 1
            continue
        if r.event_id not in f.index:
            audit["missing_features"] += 1
            continue
        fr = f.loc[r.event_id]
        if max_spread is not None and fr.get("s0") is not None and not pd.isna(fr.get("s0")) \
                and Decimal(str(fr["s0"])) > max_spread:
            audit["excluded_spread_above_funded"] += 1
            continue
        t0 = _utc(fr["t0"])
        g1 = g1_from_frame(research, r.event_id, t0, policy) if research is not None else None
        label_id = getattr(r, "label_id", None) or sha256_hex([r.event_id, policy, str(y), str(r.label_available_at)])[:16]
        im0 = Decimal(fr["im0"]) if fr["im0"] is not None and not pd.isna(fr["im0"]) else None
        rho = Decimal(fr["ratio"]) if fr["ratio"] is not None and not pd.isna(fr["ratio"]) else None
        p0 = Decimal(str(fr["p0"])) if fr["p0"] is not None and not pd.isna(fr["p0"]) else _dec(r.p0)
        rows.append(TrainingRow(r.event_id, policy, q12(y), p0, im0, rho, g1, str(label_id),
                                _utc(r.label_available_at)))
    return rows, audit


def default_cutoff(events: pd.DataFrame | None = None) -> datetime:
    """Earliest RUNUP/THROUGH decision instant in Validation (the first time a frozen model is used)."""
    from desk.policy.timing import policy_window
    if events is None:
        ep = lake_root() / "calendar" / "events.parquet"
        events = pd.read_parquet(ep) if ep.exists() else None
    if events is not None and "partition" in events.columns:
        v = events[events["partition"] == "validation"]
        t0s = []
        for e in v.itertuples(index=False):
            for p in POLICIES:
                try:
                    s3 = pd.Timestamp(e.S_minus_3).date() if p == "RUNUP" else None
                    t0s.append(policy_window(p, pd.Timestamp(e.S).date(), pd.Timestamp(e.N).date(), s3).t0)
                except Exception:
                    continue
        if t0s:
            return min(t0s)
    return datetime(2026, 1, 1, tzinfo=timezone.utc)


def write_artifacts(bundle: dict[str, dict], policy: str, out_dir: Path | None = None) -> dict:
    out = out_dir or lake_root() / "models"
    out.mkdir(parents=True, exist_ok=True)
    index = {"policy": policy, "artifacts": {}}
    for arm, art in bundle.items():
        text = canonical_json(art)
        p = out / f"{art['model_id']}.json"
        p.write_text(text)
        index["artifacts"][arm] = {"model_id": art["model_id"], "sha256": sha256_hex(art),
                                   "training_row_hash": art["training_row_hash"]}
    index["bundle_hash"] = sha256_hex(index["artifacts"])
    (out / f"FROZEN_{policy}.json").write_text(json.dumps(index, indent=2, sort_keys=True))
    return index


def load_frozen(policy: str, model_dir: Path | None = None) -> dict[str, dict] | None:
    d = model_dir or lake_root() / "models"
    ip = d / f"FROZEN_{policy}.json"
    if not ip.exists():
        return None
    index = json.loads(ip.read_text())
    bundle = {}
    for arm, meta in index["artifacts"].items():
        art = json.loads((d / f"{meta['model_id']}.json").read_text())
        if sha256_hex(art) != meta["sha256"]:
            raise RuntimeError(f"artifact hash mismatch for {meta['model_id']}")
        bundle[arm] = art
    return bundle


def support_summary(bundle: dict[str, dict]) -> dict:
    b, c, p, r = (bundle[k] for k in ("PRICE_ONLY", "CHALLENGER", "PREMIUM_ONLY", "RESEARCH"))
    return {
        "PRICE_ONLY": {"n_events": b["stats"]["n"], "retained": b["stats"]["retained"], "g": b["stats"]["g"],
                       "supported": b["supported"], "y_trim": b["stats"]["trimmed_mean"],
                       "y_mean": b["stats"]["mean"], "y_median": b["stats"]["median"], "model_id": b["model_id"]},
        "CHALLENGER": {"n_events": c["pooled"]["n"], "tau": c["tau"], "bin_counts": c["bin_counts"],
                       "supported": c["supported"], "y_hat": c["y_hat"],
                       "bin_trimmed_means": {k: v["trimmed_mean"] for k, v in c["bins"].items()},
                       "model_id": c["model_id"]},
        "PREMIUM_ONLY": {"n_events": p["pooled"]["n"], "tau_im0": p["tau"], "bin_counts": p["bin_counts"],
                         "supported": p["supported"], "y_hat": p["y_hat"], "model_id": p["model_id"]},
        "RESEARCH": {"n_g1_known": len(r["training_event_ids"]), "g1_median": r.get("g1_median"),
                     "bin_counts": r["bin_counts"], "supported": r["supported"], "adjust": r["adjust"],
                     "model_id": r["model_id"]},
    }


def train(partition: str = "train", dry_run: bool = True, cfg: DeskConfig = DeskConfig(),
          cutoff: datetime | None = None, **frames) -> dict:
    if partition != "train":
        raise SystemExit("fitting uses Train only (7.8)")
    cutoff = cutoff or default_cutoff(frames.get("events"))
    report = {"partition": partition, "label_cutoff_exclusive": cutoff.isoformat(), "dry_run": dry_run,
              "config": cfg.as_dict(), "policies": {}}
    for pol in POLICIES:
        rows, audit = load_training_rows(pol, cutoff, max_spread=cfg.funded_max_spread, **frames)
        meta = {"label_provenance": ",".join(audit["label_provenance"]),
                "decision_cutoff_exclusive": cutoff.isoformat(), "fitted_partition": "train(+dev)"}
        bundle = fit_all(rows, pol, cfg, meta)
        entry = {"audit": audit, "support": support_summary(bundle)}
        if not dry_run:
            entry["frozen"] = write_artifacts(bundle, pol)
        report["policies"][pol] = entry
    return report
