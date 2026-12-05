"""python -m desk.policy {decide,features}

  decide   --event NXPI-2025Q3 --policy THROUGH [--models auto|pit|frozen|none] [--cash 5000] [--json]
           (legacy ids such as NXPI-2025-10-27 are accepted via $LAKE_ROOT/calendar/event_id_map.parquet)
  features --partition train          writes $LAKE_ROOT/policy/opportunities_<partition>.parquet
"""
from __future__ import annotations

import argparse
import json
import sys
from decimal import Decimal

from desk.policy.config import load_config


def _print_human(rec: dict) -> None:
    print(f"event {rec['event_id']}  policy {rec['policy']}  partition {rec['partition']}")
    print(f"  t0 {rec['t0']}  u {rec['u']}  entry_deadline {rec['entry_deadline']}")
    print(f"  eligibility: {rec['eligibility_reason'] or 'OK'}  flags: {rec['flags']}")
    sel = rec["selection"]
    if sel:
        print(f"  spot {sel['spot']}")
        if sel["legs"]:
            c, p = sel["legs"]
            print(f"  expiry {c['expiration']}  strike {c['strike']}  call {c['raw_symbol']!r} ({c['instrument_id']})"
                  f"  put {p['raw_symbol']!r} ({p['instrument_id']})")
            print(f"  A0 {sel['a0']}  B0 {sel['b0']}  P0 {sel['p0']}  s0 {sel['s0']}  funded_ok {sel['funded_eligible']}")
    if rec["skipped_strikes"]:
        print(f"  skipped strikes: {rec['skipped_strikes']}")
    f = rec["features"]
    print(f"  IM0 {f['im0']}  hist_move {f['hist_move']} (n={f['hist_n']})  ratio {f['ratio']}")
    s = rec["snapshot"]
    if s:
        print(f"  snapshot_id {s['snapshot_id']}")
    print(f"  models: {rec['model_note']}")
    r = rec["research"]
    print(f"  research {r['status']}  G1 {r['g1']}  vetoes {r['vetoes']}  cost {r['cost_usd']}")
    print(f"  {'account':<20} {'action':<6} {'V':>12} {'L':>9} {'q':>3}  reason / flags")
    for a in rec["arms"]:
        print(f"  {a['account_id']:<20} {a['action']:<6} {str(a['V'] or '-'):>12} {str(a['L'] or '-'):>9} "
              f"{a['q']:>3}  {a['reason'] or 'PROPOSED'} {a['flags'] or ''}")
    cmp_ = rec["comparators"]["PREMIUM_ONLY"]
    if cmp_:
        print(f"  comparator PREMIUM_ONLY V {cmp_['V']} {cmp_['flags']} {cmp_['reason'] or ''}")


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="python -m desk.policy")
    sub = ap.add_subparsers(dest="cmd", required=True)
    d = sub.add_parser("decide")
    d.add_argument("--event", required=True)
    d.add_argument("--policy", required=True, choices=["RUNUP", "THROUGH"])
    d.add_argument("--models", default="auto", choices=["auto", "pit", "frozen", "none"])
    d.add_argument("--run-id", default="adhoc")
    d.add_argument("--mode", default="HISTORICAL")
    d.add_argument("--cash", default=None)
    d.add_argument("--config", default=None)
    d.add_argument("--json", action="store_true")
    da = sub.add_parser("decide-all", help="decision records for every event x policy of a partition (JSONL)")
    da.add_argument("--partition", required=True)
    da.add_argument("--models", default="auto", choices=["auto", "pit", "frozen", "none"])
    da.add_argument("--run-id", default="adhoc")
    da.add_argument("--mode", default="HISTORICAL")
    da.add_argument("--config", default=None)
    da.add_argument("--out", default=None)
    da.add_argument("--allow-sealed", action="store_true", help="required for partition=test (G4 sealed run only)")
    f = sub.add_parser("features")
    f.add_argument("--partition", default="train")
    f.add_argument("--config", default=None)
    a = ap.parse_args(argv)
    cfg = load_config(a.config)
    from desk.policy.lake_port import get_lake
    lake = get_lake()
    if a.cmd == "decide":
        from desk.policy.run import decide_event
        rec = decide_event(a.event, a.policy, lake, run_id=a.run_id, mode=a.mode,
                           models=a.models,
                           cfg=cfg, cash=Decimal(a.cash) if a.cash else None)
        if a.json:
            print(json.dumps(rec, indent=2, sort_keys=True))
        else:
            _print_human(rec)
        return 0
    if a.cmd == "decide-all":
        if a.partition == "test" and not a.allow_sealed:
            print("partition=test is sealed (G4); pass --allow-sealed only inside the sealed run", file=sys.stderr)
            return 2
        from collections import Counter
        from desk.policy.config import lake_root
        from desk.policy.run import decide_event, load_events
        from desk.policy.snapshot import load_moves
        events, moves = load_events((a.partition,)), load_moves()
        out = a.out or str(lake_root() / "policy" / f"decisions_{a.partition}_{a.run_id}.jsonl")
        tally = Counter()
        with open(out, "w") as fh:
            for eid in [e.event_id for e in sorted(events, key=lambda e: (e.planned_s, e.event_id))]:
                for pol in ("RUNUP", "THROUGH"):
                    rec = decide_event(eid, pol, lake, run_id=a.run_id, mode=a.mode, models=a.models, cfg=cfg,
                                       events=events, moves=moves)
                    fh.write(json.dumps(rec, sort_keys=True) + "\n")
                    for arm in rec["arms"]:
                        tally[(pol, arm["arm"], arm["reason"] or "PROPOSED")] += 1
        for k in sorted(tally):
            print(f"{k[0]:<8} {k[1]:<11} {k[2]:<22} {tally[k]}")
        print(f"wrote {out}")
        return 0
    if a.cmd == "features":
        from desk.policy.run import build_opportunities
        df = build_opportunities(a.partition, lake, cfg)
        print(df.groupby(["policy"])["reason"].apply(lambda s: s.fillna("OK").value_counts().to_dict()).to_string())
        print(f"rows={len(df)}")
        return 0
    return 2


if __name__ == "__main__":
    sys.exit(main())
