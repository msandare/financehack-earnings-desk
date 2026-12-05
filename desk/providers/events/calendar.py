"""A1 event calendar -> $LAKE_ROOT/calendar/events.parquet (one row per event).

Deviation from plan 3.4 (recorded in every row's notes): no dated advance notices were scraped. The
decision-side planned class is the class resolved from EDGAR acceptance + Yahoo agreement (releases.py),
which is after-the-fact evidence. timing_class is INFERRED when the issuer's four most recent prior
releases were resolved (OK) in the same class (the history half of the 3.4 INFERRED rule), otherwise
UNCONFIRMED. Nothing is CONFIRMED.
"""
from __future__ import annotations

from datetime import date, time
from pathlib import Path

import pandas as pd

from desk.lake.paths import DATA_ROOT, calendar_dir

from .event_ids import FISCAL_PERIOD_APPROX, assign_event_ids
from .releases import resolve_all
from .sessions import ET, et_instant, session_close, window_for_planned

SIX = ["COST", "WMT", "TGT", "TXN", "NXPI", "ADI"]
PARTITIONS = [("train", date(2024, 1, 1), date(2025, 12, 31)),
              ("validation", date(2026, 1, 1), date(2026, 6, 30)),
              ("test", date(2026, 7, 1), date(2026, 11, 30))]
DEV_CASES = {("COST", date(2025, 9, 25)), ("TXN", date(2025, 10, 21)), ("NXPI", date(2025, 10, 27))}
PROSPECTIVE = [  # (ticker, release_date, class, basis) -- plan 3.5 / 8.6
    ("AVGO", date(2026, 12, 9), "AMC", "issuer notice (investors.broadcom.com) Dec 9, 2026, call 17:00 ET (plan 3.5)"),
    ("COST", date(2026, 12, 10), "AMC", "Q1 FY27 call listed Dec 10, 2026 14:00 PT = 17:00 ET (plan 3.1); Yahoo 2026-12-10 16:00"),
]
DEGRADED_DAYS = {date(2025, 10, 22)}  # Databento-marked degraded (DATA.md)
DEVIATION = ("DEVIATION 3.4: no dated advance notice scraped; planned class proxied by EDGAR acceptance + "
             "Yahoo agreement (after-the-fact); INFERRED uses only the 4-prior-same-class history rule")


def window_partition(d: date) -> str:
    if d < date(2024, 1, 1):
        return "history"
    for name, lo, hi in PARTITIONS:
        if lo <= d <= hi:
            return name
    return "post_window"


def _quote_manifest(root: Path) -> set[tuple[str, str]]:
    keys = set()
    for f, drop in (("MANIFEST_6issuers.csv", {("COST", "2024-06-06")}), ("MANIFEST_fix_cost.csv", set()),
                    ("MANIFEST_cohort.csv", set())):
        p = root / "databento" / f
        if p.exists():
            m = pd.read_csv(p)
            keys |= {(t, r) for t, r in zip(m["ticker"], m["release"]) if (t, r) not in drop}
    return keys


def _timing_class(prior_classes: list[str], cls: str) -> tuple[str, str]:
    last4 = prior_classes[-4:]
    if len(last4) == 4 and all(c == cls for c in last4):
        return "INFERRED", f"4 prior releases all {cls}"
    return "UNCONFIRMED", f"prior-4 history rule fails ({len(last4)} prior: {','.join(last4) or 'none'})"


def _row(ticker, rd, cls, partition, wpart, accession, accept_utc, basis, prior, notes, qkeys, universe, ids):
    w = window_for_planned(rd, cls)
    eid = ids[(ticker, rd)]
    if eid["approx"]:
        notes = "; ".join(x for x in (notes, f"{FISCAL_PERIOD_APPROX}: fiscal calendar unknown; quarter of release-25d") if x)
    tc, tc_basis = _timing_class(prior, cls)
    flags = [f"DEGRADED_{d:%Y-%m-%d}" for d in sorted(DEGRADED_DAYS) if d in (w.S_minus_3, w.S, w.N)]
    return dict(
        event_id=eid["event_id"], legacy_event_id=eid["legacy_event_id"], fiscal_period=eid["fiscal_period"],
        fiscal_flags=FISCAL_PERIOD_APPROX if eid["approx"] else "", ticker=ticker, release_date=rd, planned_class=cls, timing_class=tc,
        S=w.S, N=w.N, S_minus_3=w.S_minus_3, partition=partition, window_partition=wpart, universe=universe,
        early_close_flag=w.early_close_flag, runup_supported=w.runup_supported, through_supported=w.through_supported,
        unsupported_reasons=w.unsupported_reasons, data_quality_flags=";".join(flags),
        edgar_accession=accession, edgar_acceptance_utc=accept_utc,
        timing_basis=f"{basis} | timing_class: {tc_basis}", notes="; ".join([n for n in (notes, DEVIATION) if n]),
        t0_runup_utc=pd.Timestamp(et_instant(w.S_minus_3, time(15, 45))),
        t0_through_utc=pd.Timestamp(et_instant(w.S, time(15, 45))),
        exit_runup_utc=pd.Timestamp(et_instant(w.S, time(15, 45))),
        exit_through_utc=pd.Timestamp(et_instant(w.N, time(10, 0))),
        N_close_utc=pd.Timestamp(session_close(w.N)),
        quotes_available=(ticker, f"{rd:%Y-%m-%d}") in qkeys,
    )


def build_events(root: Path = DATA_ROOT) -> tuple[pd.DataFrame, pd.DataFrame]:
    rel = resolve_all(root)
    ok = rel[rel["status"] == "OK"].sort_values(["ticker", "release_date"])
    qkeys = _quote_manifest(root)
    cohort = pd.read_csv(root / "cohort/cohort_events.csv")
    cohort_keys = {(t, date.fromisoformat(r)): c for t, r, c in zip(cohort["ticker"], cohort["release"], cohort["cls"])}
    ids = release_ids(ok)
    rows = []
    prior: dict[str, list[str]] = {}
    for r in ok.itertuples(index=False):
        hist = prior.setdefault(r.ticker, [])
        key = (r.ticker, r.release_date)
        in_six = r.ticker in SIX and r.release_date <= date(2026, 11, 30)
        if in_six or key in cohort_keys:
            wpart = window_partition(r.release_date)
            notes = ""
            if key in cohort_keys:
                part, universe = "cohort", "cohort"
                if cohort_keys[key] != r.release_class:
                    notes = f"cohort_events.csv class {cohort_keys[key]} disagrees"
            else:
                universe = "six"
                part = "dev" if key in DEV_CASES else wpart
                if key in DEV_CASES:
                    notes = "development case (plan 3.5), inside Train window"
            if r.ticker == "NXPI":
                notes = "; ".join(x for x in (notes, "NXPI files 8-K next morning; AMC on issuer/Yahoo date") if x)
            rows.append(_row(r.ticker, r.release_date, r.release_class, part, wpart, r.accession,
                             r.edgar_acceptance_utc, r.timing_basis, list(hist), notes, qkeys, universe, ids))
        hist.append(r.release_class)
    for tk, rd, cls, basis in PROSPECTIVE:
        hist = list(ok[ok["ticker"] == tk].sort_values("release_date")["release_class"])
        rows.append(_row(tk, rd, cls, "prospective", "prospective", None, pd.NaT, basis, hist,
                         "prospective sealed-forecast target (plan 8.6)", qkeys, "prospective", ids))
    ev = pd.DataFrame(rows).sort_values(["release_date", "ticker"]).reset_index(drop=True)
    missing = set(cohort_keys) - {(t, d) for t, d in zip(ev["ticker"], ev["release_date"])}
    if missing:
        raise RuntimeError(f"cohort events not resolved: {sorted(missing)}")
    return ev, rel


def release_ids(ok_releases: pd.DataFrame) -> dict:
    """event ids for every OK release plus the prospective targets (one assignment shared by all A1 outputs)."""
    keys = list(zip(ok_releases["ticker"], ok_releases["release_date"]))
    keys += [(tk, rd) for tk, rd, _, _ in PROSPECTIVE]
    return assign_event_ids(keys)


def write_id_map(ids: dict, out: Path) -> pd.DataFrame:
    m = pd.DataFrame([dict(legacy_event_id=v["legacy_event_id"], event_id=v["event_id"], ticker=tk, release_date=rd,
                           fiscal_period=v["fiscal_period"], fiscal_period_approx=v["approx"])
                      for (tk, rd), v in ids.items()]).sort_values(["ticker", "release_date"]).reset_index(drop=True)
    m.to_parquet(out / "event_id_map.parquet", index=False)
    return m


def write_calendar(root: Path = DATA_ROOT, out: Path | None = None) -> pd.DataFrame:
    out = out or calendar_dir()
    out.mkdir(parents=True, exist_ok=True)
    ev, rel = build_events(root)
    ev.to_parquet(out / "events.parquet", index=False)
    rel.to_parquet(out / "releases.parquet", index=False)
    write_id_map(release_ids(rel[rel["status"] == "OK"]), out)
    return ev


# --------------------------------------------------------------------------- contracts factory (A1)
# events.parquet partition -> contracts Partition. "dev" (plan 3.5 development cases) lie inside the Train window
# and map to TRAIN; "cohort" (broader forecast cohort, never funded) maps to SHARED. "history" (pre-2024 feature
# history) and "post_window" rows are not plannable and are never returned. See desk/lake/CONTRACT_REQUESTS.md.
PARTITION_MAP = {"train": "train", "validation": "validation", "test": "test", "dev": "train",
                 "cohort": "shared", "prospective": "prospective"}


def _partition_of(name) -> "Partition":
    from desk.contracts.enums import Partition

    v = getattr(name, "value", name)
    try:
        return Partition(v)
    except ValueError:
        if v in PARTITION_MAP:
            return Partition(PARTITION_MAP[v])
        raise ValueError(f"unknown partition {name!r}") from None


class LakeEventCalendar:
    """EventCalendar over $LAKE_ROOT/calendar/events.parquet.

    timing_class is the row's evidence class: INFERRED (4 prior releases resolved in the same class; history half
    of the 3.4 rule) or UNCONFIRMED; never CONFIRMED because no dated advance notice was scraped. For the same
    reason notice_id / notice_available_at are None: the EDGAR 8-K (item 2.02) accession is the release itself,
    accepted after the release instant, so it is kept in events.parquet (edgar_accession) as evidence but is
    not a notice available before t0.
    """

    def __init__(self, path: Path | None = None):
        self.path = path or (calendar_dir() / "events.parquet")
        if not self.path.exists():
            raise FileNotFoundError(f"{self.path} missing: run `python -m desk.providers.events build`")
        self.frame = pd.read_parquet(self.path)

    def planned(self, row) -> "PlannedEvent":
        from desk.contracts.enums import Flag, Policy, ReleaseClass, TimingClass
        from desk.contracts.types import PlannedEvent

        cls = ReleaseClass(row["planned_class"])
        unsupported = tuple(p for p, ok in ((Policy.RUNUP, row["runup_supported"]),
                                            (Policy.THROUGH, row["through_supported"])) if not bool(ok))
        return PlannedEvent(
            event_id=row["event_id"], issuer=row["ticker"], fiscal_period=row["fiscal_period"],
            release_date=row["release_date"], planned_class=cls, planned_s=row["S"], planned_n=row["N"],
            timing_class=TimingClass(row["timing_class"]), notice_id=None, notice_available_at=None,
            partition=_partition_of(row["partition"]), runup_s_minus_3=row["S_minus_3"],
            session_flags=(Flag.OFF_SESSION,) if cls == ReleaseClass.OFF_SESSION else (),
            unsupported_policies=unsupported)

    def events(self, partitions) -> list:
        if isinstance(partitions, str) or hasattr(partitions, "value"):
            partitions = [partitions]
        wanted = {_partition_of(p) for p in partitions}
        ev = self.frame[self.frame["partition"].isin(PARTITION_MAP)]
        out = [self.planned(r) for _, r in ev.iterrows()]
        out = [e for e in out if e.partition in wanted]
        return sorted(out, key=lambda e: (e.release_date, e.issuer))

    def event(self, event_id: str):
        hit = self.frame[(self.frame["event_id"] == event_id) | (self.frame["legacy_event_id"] == event_id)]
        if len(hit) != 1 or hit.iloc[0]["partition"] not in PARTITION_MAP:
            raise KeyError(event_id)
        return self.planned(hit.iloc[0])


def load_calendar(cfg) -> LakeEventCalendar:
    """Factory used by `desk replay --mode historical` (AGENTS.md). cfg is the loaded desk.contracts Config."""
    return LakeEventCalendar()
