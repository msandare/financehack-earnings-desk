"""A4 trainer: Train-partition labels (released by A9) + t0 features -> frozen artifacts (7.8).

Labels (4.5, AGENTS.md): read ONLY via desk.contracts.released.read_released_labels() from $DESK_RELEASED_LABELS
(written by A9). If that file is absent, training stops and says so, unless the explicit opt-in
DESK_ALLOW_PROVISIONAL_LABELS=1 is set: then the A4 stand-in $LAKE_ROOT/labels/train_labels.parquet
(provenance PROVISIONAL_A4, Train only) is used with a loud warning, and every artifact records the provenance.

Inputs
  $LAKE_ROOT/policy/opportunities_train.parquet  (desk.policy features; t0 features only: p0, im0, ratio, ...)
  $LAKE_ROOT/research/features.parquet    event_id, G1 [, available_at]
  $LAKE_ROOT/calendar/events.parquet      partition
Outputs (non-dry-run)
  $LAKE_ROOT/models/<model_id>.json, $LAKE_ROOT/models/FROZEN_<policy>.json (bundle index, artifact sha256s)
"""
from __future__ import annotations

import json
import os
import sys
import warnings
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


ALLOW_PROVISIONAL_ENV = "DESK_ALLOW_PROVISIONAL_LABELS"
PROVISIONAL_BANNER = ("!!! PROVISIONAL_A4 LABELS IN USE: A9's released-labels file ($DESK_RELEASED_LABELS) is absent; "
                      "training on the A4 stand-in (Train only). Re-run when A9 publishes. !!!")


class LabelsUnavailable(RuntimeError):
    pass


def labels_path() -> Path:
    """PROVISIONAL A4 stand-in label file (fallback only)."""
    return lake_root() / "labels" / "train_labels.parquet"


def released_path() -> Path | None:
    from desk.contracts.env import DESK_RELEASED_LABELS
    v = os.environ.get(DESK_RELEASED_LABELS)
    return Path(v) if v else None


def provisional_allowed() -> bool:
    return os.environ.get(ALLOW_PROVISIONAL_ENV, "").strip().lower() in ("1", "true", "yes")


def labels_status() -> dict:
    rp = released_path()
    return {"released_path": str(rp) if rp else None, "released_exists": bool(rp and rp.exists()),
            "provisional_path": str(labels_path()), "provisional_exists": labels_path().exists(),
            "provisional_allowed": provisional_allowed()}


def load_label_frame() -> pd.DataFrame:
    """Train labels as a frame: event_id, policy, partition, y, p0, s0, label_available_at, label_id, provenance.

    Default and only normal path: A9's released labels (read_released_labels). Fallback only with the opt-in flag.
    """
    from desk.policy.event_ids import to_new
    rp = released_path()
    if rp is not None and rp.exists():
        from desk.contracts.canonical import content_hash
        from desk.contracts.released import read_released_labels
        rows = read_released_labels(rp)
        recs = [{"event_id": r.event_id, "policy": r.policy.value, "partition": r.partition.value,
                 "y": None if r.y is None else str(r.y), "p0": None if r.p0 is None else str(r.p0),
                 "s0": None if r.s0 is None else str(r.s0),
                 "label_available_at": r.y_available_at, "flags": ",".join(f.value for f in r.flags),
                 "label_id": content_hash(r)[:16], "provenance": "A9"} for r in rows]
        cols = ["event_id", "policy", "partition", "y", "p0", "s0", "label_available_at", "flags", "label_id",
                "provenance"]
        df = pd.DataFrame(recs, columns=cols)
        df["label_available_at"] = pd.to_datetime(df["label_available_at"], utc=True)
        return df
    where = f"{rp} does not exist" if rp else "DESK_RELEASED_LABELS is not set"
    if not provisional_allowed():
        raise LabelsUnavailable(f"A9 released labels unavailable ({where}). Training needs A9's file; to use the "
                                f"PROVISIONAL_A4 stand-in explicitly set {ALLOW_PROVISIONAL_ENV}=1.")
    if not labels_path().exists():
        raise LabelsUnavailable(f"A9 released labels unavailable ({where}) and no provisional file at {labels_path()}")
    warnings.warn(PROVISIONAL_BANNER, stacklevel=2)
    print(PROVISIONAL_BANNER, file=sys.stderr)
    df = pd.read_parquet(labels_path())
    if "provenance" not in df.columns or (df["provenance"] != "PROVISIONAL_A4").any():
        raise LabelsUnavailable(f"{labels_path()} is not a PROVISIONAL_A4 file; refusing")
    df = df.copy()
    df["event_id"] = df["event_id"].astype(str).map(to_new)
    df["partition"] = "train"          # the provisional builder refuses every other partition
    return df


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
    from desk.policy.event_ids import to_new
    if labels is None:
        labels = load_label_frame()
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
    if "partition" in lab.columns:       # released labels carry their partition: Train only
        keep = lab["partition"].astype(str).isin(partitions)
        audit["refused_partition"] = int((~keep).sum())
        lab = lab[keep]
    elif events is not None and "partition" in events.columns:
        part = dict(zip(events["event_id"], events["partition"]))
        keep = lab["event_id"].map(lambda e: part.get(e) in partitions)
        audit["refused_partition"] = int((~keep).sum())
        lab = lab[keep]
    la = pd.to_datetime(lab["label_available_at"], utc=True)
    ok = la < pd.Timestamp(_utc(decision_cutoff))   # strictly before the decision (4.6, 7.2)
    audit["refused_not_before_cutoff"] = int((~ok).sum())
    lab = lab[ok]
    f = feats[feats["policy"] == policy].copy()
    f["event_id"] = f["event_id"].astype(str).map(to_new)
    f = f.drop_duplicates("event_id", keep="last").set_index("event_id")
    rows = []
    for r in lab.itertuples(index=False):
        y = None if r.y is None or (isinstance(r.y, float) and pd.isna(r.y)) else Decimal(str(r.y))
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
        g1 = _g1(research, r.event_id, t0, policy)
        label_id = getattr(r, "label_id", None) or sha256_hex([r.event_id, policy, str(y), str(r.label_available_at)])[:16]
        im0 = Decimal(fr["im0"]) if fr["im0"] is not None and not pd.isna(fr["im0"]) else None
        rho = Decimal(fr["ratio"]) if fr["ratio"] is not None and not pd.isna(fr["ratio"]) else None
        p0 = Decimal(str(fr["p0"])) if fr["p0"] is not None and not pd.isna(fr["p0"]) else _dec(r.p0)
        rows.append(TrainingRow(r.event_id, policy, q12(y), p0, im0, rho, g1, str(label_id),
                                _utc(r.label_available_at)))
    return rows, audit


def _g1(research, event_id, t0, policy):
    if research is None:
        return None
    from desk.policy.event_ids import aliases
    ids = aliases(event_id)
    m = research["event_id"].isin(ids)
    if "legacy_event_id" in research.columns:
        m = m | research["legacy_event_id"].isin(ids)
    return g1_from_frame(research[m].assign(event_id=event_id), event_id, t0, policy)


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
