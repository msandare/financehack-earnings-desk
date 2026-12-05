"""python -m desk.models {train,provisional-labels}

  train --partition train --dry-run      print support counts and tau per policy (no files written)
        [--allow-provisional]            opt in to the PROVISIONAL_A4 labels when A9's $DESK_RELEASED_LABELS is absent
  train --partition train                write frozen artifacts to $LAKE_ROOT/models (G3)
  provisional-labels                     PROVISIONAL A9 stand-in (needs DESK_ALLOW_PROVISIONAL_LABELS=1):
                                         TRAIN labels -> $LAKE_ROOT/labels/train_labels.parquet
"""
from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime


def _print_report(rep: dict) -> None:
    print(f"partition={rep['partition']} dry_run={rep['dry_run']} labels strictly before {rep['label_cutoff_exclusive']}")
    for pol, e in rep["policies"].items():
        s, a = e["support"], e["audit"]
        if any("PROVISIONAL" in x for x in a.get("label_provenance", [])):
            print(f"!!! [{pol}] trained on PROVISIONAL_A4 labels (stand-in for A9); re-run when A9 publishes labels !!!")
        print(f"\n[{pol}] labels_in={a['labels_in']} refused_not_before_cutoff={a['refused_not_before_cutoff']} "
              f"refused_partition={a['refused_partition']} missing_features={a['missing_features']} "
              f"excluded_spread>0.08={a['excluded_spread_above_funded']} label_provenance={a['label_provenance']}")
        b = s["PRICE_ONLY"]
        print(f"  PRICE_ONLY   n={b['n_events']} g={b['g']} retained={b['retained']} supported={b['supported']} "
              f"y_trim={b['y_trim']} mean={b['y_mean']} median={b['y_median']}")
        c = s["CHALLENGER"]
        print(f"  CHALLENGER   n={c['n_events']} tau={c['tau']} bins(retained)={c['bin_counts']} "
              f"supported={c['supported']} bin_trim={c['bin_trimmed_means']} y_hat={c['y_hat']}")
        p = s["PREMIUM_ONLY"]
        print(f"  PREMIUM_ONLY n={p['n_events']} tau_im0={p['tau_im0']} bins={p['bin_counts']} "
              f"supported={p['supported']} y_hat={p['y_hat']}")
        r = s["RESEARCH"]
        print(f"  RESEARCH     n_g1_known={r['n_g1_known']} g1_median={r['g1_median']} bins={r['bin_counts']} "
              f"supported={r['supported']} adjust={r['adjust']}")
        if "frozen" in e:
            print(f"  FROZEN bundle_hash={e['frozen']['bundle_hash']}")
            for arm, m in e["frozen"]["artifacts"].items():
                print(f"    {arm:<12} {m['model_id']}  sha256={m['sha256']}")


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="python -m desk.models")
    sub = ap.add_subparsers(dest="cmd", required=True)
    t = sub.add_parser("train")
    t.add_argument("--partition", default="train")
    t.add_argument("--dry-run", action="store_true")
    t.add_argument("--config", default=None)
    t.add_argument("--cutoff", default=None, help="ISO UTC; labels must be available strictly before it")
    t.add_argument("--json", action="store_true")
    t.add_argument("--allow-provisional", action="store_true",
                   help="use PROVISIONAL_A4 labels if A9's released labels are absent (sets DESK_ALLOW_PROVISIONAL_LABELS=1)")
    pl = sub.add_parser("provisional-labels")
    pl.add_argument("--partition", default="train")
    pl.add_argument("--config", default=None)
    a = ap.parse_args(argv)
    from desk.policy.config import load_config
    cfg = load_config(a.config)
    if a.cmd == "train":
        import os
        from desk.models.train import ALLOW_PROVISIONAL_ENV, LabelsUnavailable, labels_status, train
        if a.allow_provisional:
            os.environ[ALLOW_PROVISIONAL_ENV] = "1"
        cutoff = datetime.fromisoformat(a.cutoff) if a.cutoff else None
        try:
            rep = train(a.partition, dry_run=a.dry_run, cfg=cfg, cutoff=cutoff)
        except LabelsUnavailable as e:
            print(f"train: {e}", file=sys.stderr)
            print(f"train: label status {labels_status()}", file=sys.stderr)
            return 2
        print(json.dumps(rep, indent=2, default=str) if a.json else "", end="")
        if not a.json:
            _print_report(rep)
        return 0
    if a.cmd == "provisional-labels":
        import os
        from desk.models.train import ALLOW_PROVISIONAL_ENV, PROVISIONAL_BANNER
        if os.environ.get(ALLOW_PROVISIONAL_ENV, "").strip().lower() not in ("1", "true", "yes"):
            print(f"provisional-labels is an explicit opt-in stand-in for A9: set {ALLOW_PROVISIONAL_ENV}=1",
                  file=sys.stderr)
            return 2
        print(PROVISIONAL_BANNER, file=sys.stderr)
        import pandas as pd
        from desk.models.provisional_labels import build_train_labels
        from desk.models.train import opportunities_path
        from desk.policy.lake_port import get_lake
        lake = get_lake()
        op = opportunities_path("train")
        if not op.exists():
            from desk.policy.run import build_opportunities
            build_opportunities("train", lake, cfg)
        df = build_train_labels(lake, pd.read_parquet(op), a.partition, cfg)
        print("PROVISIONAL labels (A4 stand-in for A9):")
        print(df.groupby("policy")["y"].describe().to_string() if len(df) else "no labels")
        return 0
    return 2


if __name__ == "__main__":
    sys.exit(main())
