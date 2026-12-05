"""python -m desk.research run --partition train|validation|test|all [--reindex] [--no-llm]
python -m desk.research index
"""
from __future__ import annotations

import argparse
import json

from .config import ResearchPaths
from .index import build_index, write_index
from .run import PARTITION_SETS, run


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="desk.research")
    sub = ap.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("run", help="run research jobs and write parquet outputs + context manifest")
    r.add_argument("--partition", default="all", choices=sorted(PARTITION_SETS) + ["all"])
    r.add_argument("--reindex", action="store_true", help="rebuild documents.parquet from DATA_ROOT")
    r.add_argument("--no-llm", action="store_true", help="skip the optional LLM extractor")
    r.add_argument("--policies", default="RUNUP,THROUGH")
    sub.add_parser("index", help="rebuild the document index only")
    a = ap.parse_args(argv)
    if a.cmd == "index":
        p = ResearchPaths()
        meta, texts = build_index(p)
        write_index(meta, texts, p.out_dir)
        print(json.dumps(meta.groupby(["issuer", "kind"]).size().unstack(fill_value=0).to_dict(), indent=1))
        return 0
    s = run(a.partition, reindex=a.reindex, use_llm=not a.no_llm, policies=tuple(a.policies.split(",")))
    print(json.dumps(s, indent=1, default=str))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
