"""Release resolution: EDGAR 8-K item 2.02 acceptance times reconciled with Yahoo earnings dates.

Neither source is an advance notice (plan 3.4); both are after-the-fact evidence of the release R.
EDGAR acceptance is an UPPER BOUND on R (filings can lag the wire). Rules, per filing accepted at instant a
on ET date d (Yahoo candidates are dates within +-10 calendar days of d):

* a classifies AMC on d and Yahoo lists d                         -> (d, AMC)  AGREE
* a classifies BMO on d and Yahoo lists d as BMO/unknown time     -> (d, BMO)  AGREE
* a is before the open / intraday / off-session on d, and Yahoo lists an AMC date y with
  prev_session(d) <= y < d                                        -> (y, AMC)  NEXT_DAY_FILING (NXPI pattern)
* a is intraday on d and Yahoo lists d as BMO                     -> (d, BMO)  AGREE_UPPER_BOUND
* Yahoo's nearest date is LATER than the filing (impossible: results already public) and the
  filing itself classifies AMC/BMO on d                           -> (d, class) YAHOO_DATE_ERROR (EDGAR kept)
* no Yahoo date within +-10 days                                  -> OFF_CYCLE (e.g. TGT 2026-02-11 pre-announcement)
* anything else (classes disagree, Yahoo earlier than filing)     -> AMBIGUOUS (excluded)
"""
from __future__ import annotations

from datetime import date, datetime, timedelta
from pathlib import Path

import pandas as pd

from desk.lake.paths import DATA_ROOT

from .sessions import ET, UTC, classify_release, prev_session

EDGAR_FILES = [
    "edgar/edgar_8k_202_calendar_2022-01-01_2026-12-04.csv",
    "edgar/extra/edgar_8k_202_calendar_2020-01-01_2021-12-31.csv",
    "edgar/extra/edgar_8k_202_calendar_2022-01-01_2026-12-04.csv",
    # BlackRock re-domiciled in Oct 2024 (new CIK); pre-2024 releases sit under BlackRock Finance CIK 1364742
    "edgar/extra/edgar_8k_202_calendar_BLK_cik1364742_2022-01-01_2026-12-04.csv",
]
# Yahoo/EDGAR conflicts verified by hand (DATA.md): EDGAR 8-K 2.02 with EX-99.1 accepted after close
VERIFIED_YAHOO_ERRORS = {
    ("COST", date(2024, 5, 30)): "verified in DATA.md (Q3 FY24; Yahoo 2024-06-06 wrong)",
    ("COST", date(2023, 5, 25)): "Q3 FY23 press release EX-99.1 in the 8-K; Yahoo 2023-06-01 wrong (same error pattern)",
}
YAHOO_FILES = ["yahoo/yahoo_earnings_dates.csv", "yahoo/yahoo_earnings_dates_extra.csv"]


def load_edgar(root: Path = DATA_ROOT) -> pd.DataFrame:
    frames = [pd.read_csv(root / f) for f in EDGAR_FILES if (root / f).exists()]
    df = pd.concat(frames, ignore_index=True)
    df = df[df["items"].astype(str).str.contains("2.02", regex=False)]
    df = df.drop_duplicates(subset=["ticker", "accession"]).copy()
    df["accept"] = df["acceptance_et"].map(lambda s: datetime.fromisoformat(s).astimezone(UTC))
    return df.sort_values(["ticker", "accept"]).reset_index(drop=True)


def yahoo_class(ts: pd.Timestamp) -> str:
    t = ts.hour * 60 + ts.minute
    if t >= 16 * 60:
        return "AMC"
    if t < 9 * 60 + 30:
        return "BMO"
    return "UNKNOWN"


def load_yahoo(root: Path = DATA_ROOT) -> pd.DataFrame:
    frames = [pd.read_csv(root / f) for f in YAHOO_FILES if (root / f).exists()]
    df = pd.concat(frames, ignore_index=True).dropna(subset=["earnings_ts"])
    df = df[df["earnings_ts"].astype(str).str.len() > 10].copy()
    ts = df["earnings_ts"].map(lambda s: pd.Timestamp(s).tz_convert(ET))
    df["ydate"] = ts.map(lambda t: t.date())
    df["ycls"] = ts.map(yahoo_class)
    return df.drop_duplicates(subset=["ticker", "ydate"])[["ticker", "ydate", "ycls"]].reset_index(drop=True)


def resolve_filing(accept: datetime, ycands: list[tuple[date, str]]) -> tuple[date | None, str | None, str, str]:
    """Return (release_date, class, status, basis) for one EDGAR filing and its Yahoo candidates."""
    d = accept.astimezone(ET).date()
    ac = classify_release(accept)
    hhmm = accept.astimezone(ET).strftime("%H:%M")
    if not ycands:
        return None, None, "OFF_CYCLE", f"EDGAR 2.02 accepted {d} {hhmm} ET; no Yahoo earnings date within 10 days"
    ymap = dict(ycands)
    if ac == "AMC" and d in ymap:
        if ymap[d] in ("AMC", "UNKNOWN"):
            return d, "AMC", "OK", f"EDGAR accepted {hhmm} ET after close; Yahoo same date ({ymap[d]})"
        return None, None, "AMBIGUOUS", f"EDGAR accepted {d} {hhmm} after close; Yahoo says {ymap[d]} same date"
    if ac == "BMO" and d in ymap and ymap[d] in ("BMO", "UNKNOWN"):
        return d, "BMO", "OK", f"EDGAR accepted {hhmm} ET before open; Yahoo same date ({ymap[d]})"
    if ac in ("BMO", "INTRADAY", "OFF_SESSION"):
        lo = prev_session(d)
        prior = [y for y, c in ycands if lo <= y < d and c == "AMC"]
        if prior:
            y = max(prior)
            return y, "AMC", "OK", (f"EDGAR accepted next day {d} {hhmm} ET ({ac}, upper bound on R); "
                                    f"Yahoo {y} after close")
    if ac == "INTRADAY" and d in ymap and ymap[d] == "BMO":
        return d, "BMO", "OK", f"EDGAR accepted {hhmm} ET intraday (upper bound on R); Yahoo same date before open"
    later = [y for y, _ in ycands if y > d]
    same_or_earlier = [y for y, _ in ycands if y <= d]
    if ac in ("AMC", "BMO") and later and not same_or_earlier:
        return d, ac, "OK_YAHOO_DATE_ERROR", (f"EDGAR accepted {d} {hhmm} ET ({ac}); Yahoo lists {min(later)} which is "
                                              "after the results filing, so Yahoo date is wrong; EDGAR kept")
    return None, None, "AMBIGUOUS", f"EDGAR accepted {d} {hhmm} ET ({ac}); Yahoo candidates {sorted(ycands)} disagree"


def resolve_all(root: Path = DATA_ROOT) -> pd.DataFrame:
    """One row per EDGAR 2.02 filing with its resolution; OK rows deduped to one per (ticker, release_date)."""
    ed, yh = load_edgar(root), load_yahoo(root)
    ygroups = {tk: list(zip(g["ydate"], g["ycls"])) for tk, g in yh.groupby("ticker")}
    out = []
    for r in ed.itertuples(index=False):
        d = r.accept.astimezone(ET).date()
        cands = [(y, c) for y, c in ygroups.get(r.ticker, []) if abs((y - d).days) <= 10]
        rd, cls, status, basis = resolve_filing(r.accept, cands)
        out.append(dict(ticker=r.ticker, filing_date=r.filing_date, accession=r.accession, form=r.form,
                        edgar_acceptance_utc=pd.Timestamp(r.accept), edgar_accept_class=classify_release(r.accept),
                        release_date=rd, release_class=cls, status=status, timing_basis=basis))
    df = pd.DataFrame(out)
    # second pass on Yahoo-date conflicts: a filing whose "later" Yahoo date is itself matched by another
    # filing is an off-cycle 2.02 (pre-announcement, resegmentation); otherwise the conflict is AMBIGUOUS
    # unless the release is in the manually verified list.
    okset = set(zip(df.loc[df["status"] == "OK", "ticker"], df.loc[df["status"] == "OK", "release_date"]))
    for i in df.index[df["status"] == "OK_YAHOO_DATE_ERROR"]:
        tk, rd = df.at[i, "ticker"], df.at[i, "release_date"]
        d = df.at[i, "edgar_acceptance_utc"].tz_convert(ET).date()
        later = [y for y, _ in ygroups.get(tk, []) if 0 < (y - d).days <= 10]
        if any((tk, y) in okset for y in later):
            df.loc[i, ["status", "release_date", "release_class"]] = ["OFF_CYCLE", None, None]
            df.at[i, "timing_basis"] += "; later Yahoo date matched by another 2.02 filing -> off-cycle"
        elif (tk, rd) in VERIFIED_YAHOO_ERRORS:
            df.at[i, "status"] = "OK"
            df.at[i, "timing_basis"] += "; " + VERIFIED_YAHOO_ERRORS[(tk, rd)]
        else:
            df.loc[i, ["status", "release_date", "release_class"]] = ["AMBIGUOUS", None, None]
    ok = df["status"].str.startswith("OK")
    dup = ok & df.duplicated(subset=["ticker", "release_date"], keep="first")
    df.loc[dup, "status"] = "DUPLICATE_FILING"
    return df.reset_index(drop=True)
