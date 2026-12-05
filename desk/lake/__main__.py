"""CLI: python -m desk.lake {verify,build,carryforward-check,gate-nxpi}."""
from __future__ import annotations

import argparse
import sys
from pathlib import Path


def _verify(args) -> int:
    from .paths import DATA_ROOT, MANIFEST_EXTRA
    from .verify import verify

    manifests = [Path(args.manifest)] + ([] if args.no_extra or not MANIFEST_EXTRA.exists() else [MANIFEST_EXTRA])
    all_ok = True
    for m in manifests:
        res = verify(m, Path(args.data_root) if args.data_root else DATA_ROOT)
        print(f"manifest={m}")
        print(f"  entries={res.total} pass={res.passed} missing={len(res.missing)} mismatch={len(res.mismatched)}")
        for r in res.missing[:20]:
            print("  MISSING", r)
        for r in res.mismatched[:20]:
            print("  MISMATCH", r)
        all_ok &= res.ok
    print("VERIFY", "PASS" if all_ok else "FAIL")
    return 0 if all_ok else 1


def _build(args) -> int:
    from .convert import build_lake

    return build_lake(tickers=args.tickers, force=args.force)


def _cf(args) -> int:
    from .carryforward import main as cf_main

    return cf_main(args.case)


def _gate(args) -> int:
    from .gate import main as gate_main

    return gate_main()


def main(argv=None) -> int:
    from .paths import MANIFEST

    p = argparse.ArgumentParser(prog="desk lake")
    sub = p.add_subparsers(dest="cmd", required=True)
    v = sub.add_parser("verify")
    v.add_argument("--manifest", default=str(MANIFEST))
    v.add_argument("--data-root", default=None)
    v.add_argument("--no-extra", action="store_true", help="skip desk/lake/MANIFEST_extra.sha256 (Saturday downloads)")
    v.set_defaults(fn=_verify)
    b = sub.add_parser("build", help="convert DBN files to Parquet partitions")
    b.add_argument("--tickers", nargs="*", default=None)
    b.add_argument("--force", action="store_true")
    b.set_defaults(fn=_build)
    c = sub.add_parser("carryforward-check")
    c.add_argument("--case", default="NXPI-2025Q3")
    c.set_defaults(fn=_cf)
    cv = sub.add_parser("coverage", help="parity spot + join dry-run for all events with quotes")
    cv.set_defaults(fn=lambda a: __import__("desk.lake.coverage", fromlist=["main"]).main())
    g = sub.add_parser("gate-nxpi")
    g.set_defaults(fn=_gate)
    args = p.parse_args(argv)
    return args.fn(args)


if __name__ == "__main__":
    sys.exit(main())
