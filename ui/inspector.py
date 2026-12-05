"""Read-only replay inspector (A11; sections 12.2, 19.2, 19.3).

``build_inspector(run_dir, out_dir=None) -> Path`` writes a static, self-contained site (default
``<run_dir>/inspector/``): ``index.html`` (run card, files, opportunities, exhibits), ``portfolio.html`` (NAV paths,
ROI, exposure, completeness) and one ``opp-*.html`` page per (event, policy). Returns the index path.

Rules: reads ONLY run-directory files (run.json, opportunities.jsonl, decisions.csv, journal.csv, fills.csv,
nav.csv, event_rows.csv, scorecard.json, stress.json, and move_forecasts.parquet when present); missing files render
as "not available". No server, no network, no scripts, no external assets: inline CSS, inline SVG, and a CSP that
forbids everything else. Every string taken from data is HTML-escaped.
"""
from __future__ import annotations

import base64
import csv
import hashlib
import html
import json
import re
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any

from desk.contracts.canonical import intent_id, parse_dt
from desk.contracts.clock import to_et
from desk.contracts.env import RUN_FILES

ORDER_VALIDITY_S = 120  # 16.1 default; the run card carries only the config hash
ARM_ORDER = ("CASH", "ALWAYS_BUY", "PRICE_ONLY", "CHALLENGER", "RESEARCH", "ALWAYS_BUY_SHARED", "HIST_GATED",
             "AGENT_GATED", "SHORT_FLY_ALL", "SHORT_FLY_LOW")
MODE_BADGES = {"FIXTURE": "fixture", "HISTORICAL": "historical", "FORWARD_SHADOW": "forward",
               "EXTERNAL_PAPER": "paper"}
SOURCE_ORDER = ("AGENT", "HIST_BASELINE")
QKEYS = ("0.10", "0.25", "0.50", "0.75", "0.90")


# --------------------------------------------------------------------------- escaping primitives


class Raw(str):
    """Markup built by this module (already safe). Everything else goes through e()."""


def e(x: Any) -> Raw:
    if isinstance(x, Raw):
        return x
    if x is None:
        return Raw("")
    return Raw(html.escape(str(x), quote=True))


def dash(x: Any) -> Raw:
    if x is None or (isinstance(x, str) and not isinstance(x, Raw) and x.strip() == ""):
        return Raw('<span class="muted">&ndash;</span>')
    if isinstance(x, bool):
        return Raw("true" if x else "false")
    return e(x)


def join(parts: Iterable[Any], sep: str = "") -> Raw:
    return Raw(sep.join(e(p) for p in parts))


def table(headers: list[Any], rows: list[list[Any]], cls: str = "") -> Raw:
    if not rows:
        return na("no rows")
    head = "".join(f"<th>{e(h)}</th>" for h in headers)
    body = "".join("<tr>" + "".join(f"<td>{dash(c)}</td>" for c in r) + "</tr>" for r in rows)
    return Raw(f'<div class="tw"><table class="{e(cls)}"><thead><tr>{head}</tr></thead>'
               f"<tbody>{body}</tbody></table></div>")


def kv(pairs: list[tuple[Any, Any]]) -> Raw:
    rows = "".join(f"<tr><th>{e(k)}</th><td>{dash(v)}</td></tr>" for k, v in pairs)
    return Raw(f'<div class="tw"><table class="kv"><tbody>{rows}</tbody></table></div>')


def na(what: str = "not available") -> Raw:
    return Raw(f'<p class="na">{e(what)}</p>')


def badge(label: str, kind: str) -> Raw:
    return Raw(f'<span class="badge b-{e(kind)}">{e(label)}</span>')


def section(title: str, body: Any, anchor: str = "") -> Raw:
    aid = f' id="{e(anchor)}"' if anchor else ""
    return Raw(f"<section{aid}><h2>{e(title)}</h2>{e(body)}</section>")


# --------------------------------------------------------------------------- value helpers


def _int(x: Any) -> int | None:
    try:
        return int(str(x).strip())
    except (TypeError, ValueError):
        return None


def _dec(x: Any) -> Decimal | None:
    if x is None or str(x).strip() == "":
        return None
    try:
        d = Decimal(str(x).strip())
    except (InvalidOperation, ValueError):
        return None
    return d if d.is_finite() else None


def _bool(x: Any) -> bool | None:
    s = str(x).strip().lower()
    return True if s in ("true", "1", "yes") else False if s in ("false", "0", "no") else None


def _dt(x: Any) -> datetime | None:
    if isinstance(x, datetime):
        return x
    try:
        return parse_dt(str(x).strip())
    except (TypeError, ValueError):
        return None


def px(x: Any) -> str:
    """Package price USD/share with at least two decimals ('8.3' -> '8.30'); non-numbers pass through."""
    d = _dec(x)
    if d is None:
        return "" if x is None else str(x)
    return str(d.quantize(Decimal("0.01"))) if d.as_tuple().exponent > -2 else str(d)


def usd_cents(c: Any, signed: bool = False) -> str:
    v = _int(c)
    if v is None:
        return ""
    sign = "-" if v < 0 else ("+" if signed and v > 0 else "")
    v = abs(v)
    return f"{sign}${v // 100:,}.{v % 100:02d}"


def when(x: Any) -> Raw:
    """'Mon 2025-10-27 15:45:00 ET (19:45:00Z)'; raw text when unparseable."""
    dt = _dt(x)
    if dt is None:
        return dash(x)
    loc = to_et(dt)
    return Raw(f'<span class="ts">{e(loc.strftime("%a %Y-%m-%d %H:%M:%S"))} ET '
               f'<span class="muted">({e(dt.strftime("%Y-%m-%d %H:%M:%SZ"))})</span></span>')


def compact_when(x: Any) -> str:
    """'10-27 15:47:00 ET' for dense table cells (full ET + UTC instants are on the Clock section)."""
    dt = _dt(x)
    return to_et(dt).strftime("%m-%d %H:%M:%S ET") if dt else str(x or "")


def short_when(x: Any) -> str:
    dt = _dt(x)
    return to_et(dt).strftime("%m-%d %H:%M ET") if dt else str(x or "")


def flags_of(x: Any) -> list[str]:
    if isinstance(x, (list, tuple)):
        return [str(f) for f in x if str(f)]
    return [f for f in str(x or "").split("|") if f]


def slug(*parts: str) -> str:
    base = "-".join(re.sub(r"[^A-Za-z0-9_-]+", "_", p)[:40] for p in parts)
    h = hashlib.sha256("|".join(parts).encode("utf-8")).hexdigest()[:8]
    return f"opp-{base}-{h}.html"


def arm_of(account_id: str) -> str:
    return account_id.split(":", 1)[1] if ":" in account_id else account_id


def arm_rank(account_id: str) -> tuple[int, str]:
    a = arm_of(account_id)
    return (ARM_ORDER.index(a) if a in ARM_ORDER else len(ARM_ORDER), account_id)


def series_class(account_id: str) -> str:
    a = arm_of(account_id)
    return f"s{ARM_ORDER.index(a) + 1}" if a in ARM_ORDER[:8] else "s0"


# --------------------------------------------------------------------------- loading


@dataclass
class RunData:
    run_dir: Path
    files: dict[str, str] = field(default_factory=dict)       # file name -> status
    card: dict | None = None
    opportunities: list[dict] = field(default_factory=list)
    decisions: list[dict] = field(default_factory=list)
    journal: list[dict] = field(default_factory=list)
    fills: list[dict] = field(default_factory=list)
    nav: list[dict] = field(default_factory=list)
    event_rows: list[dict] = field(default_factory=list)
    scorecard: dict | None = None
    stress: Any = None
    move_forecasts: list[dict] = field(default_factory=list)

    @property
    def mode(self) -> str:
        return str((self.card or {}).get("mode") or "UNKNOWN")

    @property
    def run_id(self) -> str:
        return str((self.card or {}).get("run_id") or self.run_dir.name)


def _read_text(rd: RunData, name: str) -> str | None:
    p = rd.run_dir / name
    if not p.is_file():
        rd.files[name] = "not available"
        return None
    try:
        text = p.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as ex:
        rd.files[name] = f"unreadable: {type(ex).__name__}"
        return None
    rd.files[name] = "ok"
    return text


def _load_json(rd: RunData, name: str) -> Any:
    text = _read_text(rd, name)
    if text is None:
        return None
    try:
        return json.loads(text)
    except ValueError as ex:
        rd.files[name] = f"unreadable: {ex}"
        return None


def _load_csv(rd: RunData, name: str) -> list[dict]:
    text = _read_text(rd, name)
    if text is None:
        return []
    try:
        rows = list(csv.DictReader(text.splitlines()))
    except csv.Error as ex:
        rd.files[name] = f"unreadable: {ex}"
        return []
    rd.files[name] = f"ok ({len(rows)} rows)"
    return rows


def _load_jsonl(rd: RunData, name: str) -> list[dict]:
    text = _read_text(rd, name)
    if text is None:
        return []
    out, bad = [], 0
    for line in text.splitlines():
        if not line.strip():
            continue
        try:
            obj = json.loads(line)
        except ValueError:
            bad += 1
            continue
        if isinstance(obj, dict):
            out.append(obj)
        else:
            bad += 1
    rd.files[name] = f"ok ({len(out)} lines" + (f", {bad} unreadable)" if bad else ")")
    return out


def _load_move_forecasts(rd: RunData) -> list[dict]:
    name = RUN_FILES["move_forecasts"]
    p = rd.run_dir / name
    if not p.is_file():
        rd.files[name] = "not available"
        return []
    try:
        import pandas as pd  # optional: parquet needs pyarrow
        df = pd.read_parquet(p)
    except Exception as ex:  # noqa: BLE001 - any parquet failure renders as unreadable
        rd.files[name] = f"unreadable: {type(ex).__name__}"
        return []
    rows = []
    for rec in df.to_dict(orient="records"):
        q = rec.get("quantiles")
        if isinstance(q, str):
            try:
                q = json.loads(q)
            except ValueError:
                q = None
        if not isinstance(q, dict):
            q = {k: rec.get(f"q{k}", rec.get(f"q_{k}")) for k in QKEYS}
        rec["quantiles"] = {str(k): v for k, v in q.items()} if isinstance(q, dict) else {}
        rows.append(rec)
    rd.files[name] = f"ok ({len(rows)} rows)"
    return rows


def load_run(run_dir: Path) -> RunData:
    rd = RunData(run_dir=Path(run_dir))
    card = _load_json(rd, RUN_FILES["run_card"])
    rd.card = card if isinstance(card, dict) else None
    rd.opportunities = _load_jsonl(rd, RUN_FILES["opportunities"])
    rd.decisions = _load_csv(rd, RUN_FILES["decisions"])
    rd.journal = _load_csv(rd, RUN_FILES["journal"])
    rd.fills = _load_csv(rd, RUN_FILES["fills"])
    rd.nav = _load_csv(rd, RUN_FILES["nav"])
    rd.event_rows = _load_csv(rd, RUN_FILES["event_rows"])
    sc = _load_json(rd, RUN_FILES["scorecard_json"])
    rd.scorecard = sc if isinstance(sc, dict) else None
    rd.stress = _load_json(rd, RUN_FILES["stress"])
    rd.move_forecasts = _load_move_forecasts(rd)
    return rd


# --------------------------------------------------------------------------- opportunities


@dataclass
class Opp:
    event_id: str
    policy: str
    plan: dict
    decisions: list[dict]
    accounts: list[str]
    page: str

    @property
    def snapshot(self) -> dict:
        s = self.plan.get("snapshot")
        return s if isinstance(s, dict) else {}

    @property
    def issuer(self) -> str:
        return str(self.plan.get("issuer") or (self.decisions[0].get("issuer") if self.decisions else "") or "")

    @property
    def partition(self) -> str:
        return str(self.plan.get("partition") or (self.decisions[0].get("partition") if self.decisions else "")
                   or "")

    @property
    def flags(self) -> list[str]:
        fl = flags_of(self.plan.get("flags"))
        for d in self.decisions:
            fl += [f for f in flags_of(d.get("flags")) if f not in fl]
        return fl

    def arm_decision(self, account_id: str) -> dict:
        for a in self.plan.get("arm_decisions") or []:
            if isinstance(a, dict) and a.get("account_id") == account_id:
                return a
        return {}

    def decision_row(self, account_id: str) -> dict:
        for d in self.decisions:
            if d.get("account_id") == account_id:
                return d
        return {}


def opportunities(rd: RunData) -> list[Opp]:
    keyed: dict[tuple[str, str], Opp] = {}
    for p in rd.opportunities:
        k = (str(p.get("event_id") or "?"), str(p.get("policy") or "?"))
        if k not in keyed:
            keyed[k] = Opp(k[0], k[1], p, [], [], slug(*k))
    for d in rd.decisions:
        k = (str(d.get("event_id") or "?"), str(d.get("policy") or "?"))
        if k not in keyed:
            keyed[k] = Opp(k[0], k[1], {}, [], [], slug(*k))
        keyed[k].decisions.append(d)
    for o in keyed.values():
        accts = [str(a.get("account_id")) for a in o.plan.get("arm_decisions") or []
                 if isinstance(a, dict) and a.get("account_id")]
        accts += [str(d.get("account_id")) for d in o.decisions if d.get("account_id")]
        o.accounts = sorted(dict.fromkeys(accts), key=arm_rank)
    return sorted(keyed.values(), key=lambda o: (str(o.plan.get("t0") or ""), o.event_id, o.policy))


def _leg_ids(o: Opp) -> list[int] | None:
    legs = o.plan.get("legs")
    if not isinstance(legs, list) or not legs:
        return None
    ids = [_int(leg.get("instrument_id")) for leg in legs if isinstance(leg, dict)]
    return [i for i in ids if i is not None] or None


def account_activity(rd: RunData, o: Opp, account_id: str) -> tuple[list[dict], list[dict]]:
    """(fills, journal rows) of one account for one opportunity.

    Fills match by the deterministic entry/exit intent ids (5.2) or by a broker_event_id the matching journal rows
    reference. Journal rows match by position_key "<event_id>|<policy>" or by ref/event_id to those intents/fills.
    """
    intents: set[str] = set()
    leg_ids = _leg_ids(o)
    run_id = str(o.plan.get("run_id") or rd.run_id)
    if leg_ids:
        for kind in ("ENTRY", "EXIT"):
            try:
                intents.add(intent_id(run_id, account_id, o.event_id, o.policy, leg_ids, kind))
            except (TypeError, ValueError):
                pass
    pkey = f"{o.event_id}|{o.policy}"
    jrows = [j for j in rd.journal if j.get("account_id") == account_id
             and (j.get("position_key") == pkey or j.get("ref") in intents)]
    refs = {j.get("ref") for j in jrows} | {j.get("event_id") for j in jrows}
    fills = [f for f in rd.fills if f.get("account_id") == account_id
             and (f.get("intent_id") in intents or f.get("broker_event_id") in refs)]
    fill_ids = {f.get("broker_event_id") for f in fills}
    extra = [j for j in rd.journal if j.get("account_id") == account_id and j not in jrows
             and (j.get("ref") in fill_ids or j.get("event_id") in fill_ids)]
    jrows = sorted(jrows + extra, key=lambda j: (_int(j.get("seq")) or 0))
    fills = sorted(fills, key=lambda f: (str(f.get("frame_end") or ""), _int(f.get("sequence")) or 0))
    return fills, jrows


def forecasts_for(rd: RunData, event_id: str) -> list[dict]:
    """Move forecasts (8.3) for an event: move_forecasts.parquet rows, else scorecard per-event rows."""
    rows = [r for r in rd.move_forecasts if str(r.get("event_id")) == event_id]
    if rows:
        return rows
    return [r for r in _scorecard_forecast_rows(rd.scorecard) if str(r.get("event_id")) == event_id]


def _scorecard_forecast_rows(sc: dict | None) -> list[dict]:
    if not isinstance(sc, dict):
        return []
    cands: list[Any] = []
    for key in ("forecast_intervals", "forecast_events", "coverage_table"):
        cands.append(sc.get(key))
    fc = sc.get("forecast") or sc.get("forecasts")
    if isinstance(fc, dict):
        for key in ("events", "intervals", "coverage_table", "forecast_intervals"):
            cands.append(fc.get(key))
    out = []
    for c in cands:
        if not isinstance(c, list):
            continue
        for r in c:
            if not isinstance(r, dict) or "event_id" not in r:
                continue
            r = dict(r)
            q = r.get("quantiles")
            if not isinstance(q, dict):
                q = {k: r.get(f"q{k}", r.get(f"q_{k}")) for k in QKEYS}
            r["quantiles"] = {str(k): v for k, v in q.items()}
            out.append(r)
        if out:
            break
    return out


def realized_move(rd: RunData, event_id: str) -> Decimal | None:
    """Realized |move| only when the evaluator published it in scorecard.json (never from the outcome store)."""
    for r in _scorecard_forecast_rows(rd.scorecard):
        if str(r.get("event_id")) == event_id:
            for k in ("m", "realized_m", "realized_move"):
                if _dec(r.get(k)) is not None:
                    return _dec(r.get(k))
    return None


# --------------------------------------------------------------------------- SVG charts


def _nice_ticks(lo: float, hi: float, n: int = 4) -> list[float]:
    if hi <= lo:
        hi = lo + 1.0
    step = (hi - lo) / n
    mag = 10 ** len(str(int(step))) / 10 if step >= 1 else 1.0
    for m in (1, 2, 2.5, 5, 10):
        if step <= m * mag:
            step = m * mag
            break
    start = (lo // step) * step
    ticks, t = [], start
    while t <= hi + step * 0.001:
        ticks.append(t)
        t += step
    return ticks


def svg_nav(series: list[tuple[str, list[tuple[str, int, str]]]], title: str) -> Raw:
    """One line per account over the observed valuation grid (ordinal x: decision and exit frames only)."""
    series = [(a, pts) for a, pts in series if pts]
    if not series:
        return na("NAV path not available (nav.csv missing or empty)")
    xs = sorted({ts for _, pts in series for ts, _, _ in pts}, key=lambda t: (_dt(t) or datetime.min, t))
    xi = {t: i for i, t in enumerate(xs)}
    vals = [v for _, pts in series for _, v, _ in pts]
    lo, hi = min(vals), max(vals)
    pad = max((hi - lo) * 0.1, 100)
    ticks = _nice_ticks((lo - pad) / 100, (hi + pad) / 100)
    y0, y1 = ticks[0] * 100, ticks[-1] * 100
    W, H, L, R, T, B = 760, 280, 90, 20, 16, 46
    pw, ph = W - L - R, H - T - B

    def X(i: int) -> float:
        return L + (pw * i / (len(xs) - 1) if len(xs) > 1 else pw / 2)

    def Y(v: float) -> float:
        return T + ph - (v - y0) / (y1 - y0) * ph if y1 > y0 else T + ph / 2

    parts = [f'<svg class="chart" viewBox="0 0 {W} {H}" role="img" aria-label="{e(title)}">']
    for t in ticks:
        y = Y(t * 100)
        parts.append(f'<line class="grid" x1="{L}" x2="{W - R}" y1="{y:.1f}" y2="{y:.1f}"/>'
                     f'<text class="tick" x="{L - 6}" y="{y + 4:.1f}" text-anchor="end">'
                     f'{e(f"${t:,.0f}")}</text>')
    step = max(1, len(xs) // 6)
    for i, t in enumerate(xs):
        if i % step == 0 or i == len(xs) - 1:
            anchor = "start" if i == 0 and len(xs) > 1 else "end" if i == len(xs) - 1 and len(xs) > 1 else "middle"
            parts.append(f'<text class="tick" x="{X(i):.1f}" y="{H - B + 16}" text-anchor="{anchor}">'
                         f'{e(short_when(t))}</text>')
    for acct, pts in series:
        cls = series_class(acct)
        coords = [(X(xi[ts]), Y(v), ts, v, tip) for ts, v, tip in pts]
        d = " ".join(f"{'M' if k == 0 else 'L'}{x:.1f},{y:.1f}" for k, (x, y, *_r) in enumerate(coords))
        parts.append(f'<path class="line {cls}" d="{d}"/>')
        for x, y, ts, v, tip in coords:
            parts.append(f'<circle class="pt {cls}" cx="{x:.1f}" cy="{y:.1f}" r="4">'
                         f"<title>{e(acct)} {e(short_when(ts))}: NAV {e(usd_cents(v))}{e(tip)}</title></circle>")
    parts.append(f'<text class="axis" x="{L}" y="{H - 6}">observed valuation grid: decision and exit frames '
                 f"only (18.5); x is frame order, not elapsed time</text></svg>")
    legend = "".join(f'<span class="lg"><span class="sw {series_class(a)}"></span>{e(a)}</span>' for a, _ in series)
    return Raw(f'<figure><figcaption>{e(title)}</figcaption><div class="legend">{legend}</div>'
               f'{"".join(parts)}</figure>')


def svg_funnel(stages: list[tuple[str, int]], title: str) -> Raw:
    if not stages:
        return na("funnel not available")
    W, row, L = 760, 26, 260
    H = row * len(stages) + 10
    top = max(max(c for _, c in stages), 1)
    parts = [f'<svg class="chart" viewBox="0 0 {W} {H}" role="img" aria-label="{e(title)}">']
    for i, (name, c) in enumerate(stages):
        y = 4 + i * row
        w = (W - L - 70) * c / top
        parts.append(f'<text class="tick" x="{L - 8}" y="{y + 15}" text-anchor="end">{e(name)}</text>'
                     f'<rect class="bar" x="{L}" y="{y + 2}" width="{max(w, 1):.1f}" height="{row - 8}" rx="4">'
                     f"<title>{e(name)}: {e(c)}</title></rect>"
                     f'<text class="val" x="{L + w + 6:.1f}" y="{y + 15}">{e(c)}</text>')
    parts.append("</svg>")
    return Raw(f'<figure><figcaption>{e(title)}</figcaption>{"".join(parts)}</figure>')


def svg_intervals(rows: list[dict], im_f: Decimal | None, m: Decimal | None, title: str) -> Raw:
    """Agent and baseline 50% / 80% intervals of the reaction move, with IM_f and (if published) realized m."""
    rows = [r for r in rows if _dec((r.get("quantiles") or {}).get("0.10")) is not None
            and _dec((r.get("quantiles") or {}).get("0.90")) is not None]
    if not rows:
        return na("forecast intervals not available")
    vals = [float(_dec(r["quantiles"].get(k)) or 0) for r in rows for k in QKEYS if _dec(r["quantiles"].get(k))]
    for x in (im_f, m):
        if x is not None:
            vals.append(float(x))
    lo, hi = 0.0, max(vals) * 1.15 if vals else 1.0
    W, row, L, R = 760, 34, 140, 20
    H = row * len(rows) + 62
    pw = W - L - R

    def X(v: float) -> float:
        return L + (v - lo) / (hi - lo) * pw if hi > lo else L

    parts = [f'<svg class="chart" viewBox="0 0 {W} {H}" role="img" aria-label="{e(title)}">']
    for t in _nice_ticks(lo * 100, hi * 100, 5):
        if t / 100 > hi:
            continue
        x = X(t / 100)
        parts.append(f'<line class="grid" x1="{x:.1f}" x2="{x:.1f}" y1="8" y2="{H - 30}"/>'
                     f'<text class="tick" x="{x:.1f}" y="{H - 14}" text-anchor="middle">{e(f"{t:g}%")}</text>')
    for i, r in enumerate(rows):
        q = {k: float(_dec(r["quantiles"].get(k)) or 0) for k in QKEYS}
        src = str(r.get("source") or "?")
        cls = "s1" if src == "AGENT" else "s2" if src == "HIST_BASELINE" else "s0"
        y = 12 + i * row
        tip = f"{src}: 80% [{q['0.10']:.2%}, {q['0.90']:.2%}], 50% [{q['0.25']:.2%}, {q['0.75']:.2%}], " \
              f"median {q['0.50']:.2%}"
        parts.append(f'<text class="tick" x="{L - 8}" y="{y + 14}" text-anchor="end">{e(src)}</text>'
                     f'<rect class="band80 {cls}" x="{X(q["0.10"]):.1f}" y="{y + 6}" '
                     f'width="{max(X(q["0.90"]) - X(q["0.10"]), 1):.1f}" height="8" rx="4"><title>{e(tip)}</title></rect>'
                     f'<rect class="band50 {cls}" x="{X(q["0.25"]):.1f}" y="{y + 2}" '
                     f'width="{max(X(q["0.75"]) - X(q["0.25"]), 1):.1f}" height="16" rx="4"><title>{e(tip)}</title></rect>'
                     f'<line class="median" x1="{X(q["0.50"]):.1f}" x2="{X(q["0.50"]):.1f}" y1="{y}" y2="{y + 20}"/>')
    top_y = 12 + len(rows) * row + 4
    for val, cls, label, ly in ((im_f, "imf", "IM_f", top_y), (m, "realized", "realized m", top_y + 12)):
        if val is not None:
            x = X(float(val))
            parts.append(f'<line class="{cls}" x1="{x:.1f}" x2="{x:.1f}" y1="4" y2="{top_y - 8}">'
                         f"<title>{e(label)} {e(f'{float(val):.2%}')}</title></line>"
                         f'<text class="tick" x="{x + 4:.1f}" y="{ly}">{e(label)} {e(f"{float(val):.2%}")}</text>')
    parts.append("</svg>")
    legend = ('<span class="lg"><span class="sw s1"></span>AGENT</span>'
              '<span class="lg"><span class="sw s2"></span>HIST_BASELINE</span>'
              '<span class="lg">wide bar 50%, thin bar 80%, tick = median; dashed = IM_f</span>')
    return Raw(f'<figure><figcaption>{e(title)}</figcaption><div class="legend">{legend}</div>'
               f'{"".join(parts)}</figure>')


# --------------------------------------------------------------------------- page chrome

CSS = """
.viz-root{color-scheme:light;--surface-1:#fcfcfb;--surface-2:#f1f0ec;--border:#d9d8d2;--text-primary:#0b0b0b;
--text-secondary:#52514e;--muted:#7a7972;--series-1:#2a78d6;--series-2:#eb6834;--series-3:#1baf7a;
--series-4:#eda100;--series-5:#e87ba4;--series-6:#008300;--series-7:#6250d6;--series-8:#e34948;--series-0:#8a8984;
--critical:#c62828;--warning:#b26a00}
@media (prefers-color-scheme:dark){:root:where(:not([data-theme="light"])) .viz-root{color-scheme:dark;
--surface-1:#1a1a19;--surface-2:#252523;--border:#3a3a37;--text-primary:#f0efec;--text-secondary:#c3c2b7;
--muted:#9a998f;--series-1:#3987e5;--series-2:#d95926;--series-3:#199e70;--series-4:#c98500;--series-5:#d55181;
--series-6:#008300;--series-7:#9085e9;--series-8:#e66767;--series-0:#8a8984;--critical:#ef6b6b;--warning:#e0a040}}
*{box-sizing:border-box}
body{margin:0;background:var(--surface-1);color:var(--text-primary);
font:14px/1.45 -apple-system,BlinkMacSystemFont,"Segoe UI",Roboto,Helvetica,Arial,sans-serif}
main{max-width:1180px;margin:0 auto;padding:16px 20px 48px}
header.top{border-bottom:1px solid var(--border);padding-bottom:8px;margin-bottom:12px}
nav a{margin-right:14px}
a{color:var(--series-1)}
h1{font-size:20px;margin:6px 0}
h2{font-size:16px;margin:22px 0 8px;border-bottom:1px solid var(--border);padding-bottom:4px}
h3{font-size:14px;margin:14px 0 6px}
.muted,.na{color:var(--muted)}
.na{font-style:italic;margin:4px 0}
.tw{overflow-x:auto}
table{border-collapse:collapse;margin:4px 0 10px;font-variant-numeric:tabular-nums}
th,td{border-bottom:1px solid var(--border);padding:3px 8px;text-align:left;vertical-align:top;font-size:13px}
thead th{background:var(--surface-2);color:var(--text-secondary);font-weight:600}
table.kv th{color:var(--text-secondary);font-weight:600;white-space:nowrap}
code,.mono{font-family:ui-monospace,SFMono-Regular,Menlo,monospace;font-size:12px;word-break:break-all}
.badge{display:inline-block;border-radius:4px;padding:0 6px;margin-right:4px;font-size:11px;font-weight:700;
letter-spacing:.04em;border:1px solid currentColor}
.b-fixture{color:var(--series-7)}.b-historical{color:var(--series-1)}.b-forward{color:var(--series-6)}
.b-paper{color:var(--text-secondary)}.b-unknown{color:var(--muted)}
.b-synthetic{color:var(--series-2);border-style:dashed}
.b-incomplete{color:var(--critical)}.b-warn{color:var(--warning)}.b-ok{color:var(--series-6)}
.b-part{color:var(--text-secondary);font-weight:500}
figure{margin:8px 0 16px}
figcaption{font-weight:600;margin-bottom:4px}
.legend{display:flex;flex-wrap:wrap;gap:12px;margin:2px 0 6px;color:var(--text-secondary);font-size:12px}
.lg{display:inline-flex;align-items:center;gap:5px}
.sw{display:inline-block;width:14px;height:4px;border-radius:2px}
svg.chart{width:100%;max-width:760px;height:auto;display:block}
svg .grid{stroke:var(--border);stroke-width:1}
svg .tick,svg .axis,svg .val{fill:var(--text-secondary);font-size:11px}
svg .val{fill:var(--text-primary)}
svg .line{fill:none;stroke-width:2;stroke-linejoin:round}
svg .pt{stroke:var(--surface-1);stroke-width:2}
svg .bar{fill:var(--series-1)}
svg .band80{opacity:.55}
svg .median{stroke:var(--text-primary);stroke-width:2}
svg .imf{stroke:var(--text-primary);stroke-width:1.5;stroke-dasharray:4 3}
svg .realized{stroke:var(--critical);stroke-width:2}
.s1{stroke:var(--series-1);fill:var(--series-1)}.s2{stroke:var(--series-2);fill:var(--series-2)}
.s3{stroke:var(--series-3);fill:var(--series-3)}.s4{stroke:var(--series-4);fill:var(--series-4)}
.s5{stroke:var(--series-5);fill:var(--series-5)}.s6{stroke:var(--series-6);fill:var(--series-6)}
.s7{stroke:var(--series-7);fill:var(--series-7)}.s8{stroke:var(--series-8);fill:var(--series-8)}
.s0{stroke:var(--series-0);fill:var(--series-0)}
svg .line.s1,svg .line.s2,svg .line.s3,svg .line.s4,svg .line.s5,svg .line.s6,svg .line.s7,svg .line.s8,
svg .line.s0{fill:none}
.sw.s1{background:var(--series-1)}.sw.s2{background:var(--series-2)}.sw.s3{background:var(--series-3)}
.sw.s4{background:var(--series-4)}.sw.s5{background:var(--series-5)}.sw.s6{background:var(--series-6)}
.sw.s7{background:var(--series-7)}.sw.s8{background:var(--series-8)}.sw.s0{background:var(--series-0)}
td:first-child,table.dense td{white-space:nowrap}
details{margin:4px 0 10px}summary{cursor:pointer;color:var(--text-secondary)}
.arrow{color:var(--muted)}
p.note{color:var(--text-secondary);font-size:12px;margin:4px 0}
"""

CSS_HASH = base64.b64encode(hashlib.sha256(CSS.encode("utf-8")).digest()).decode("ascii")
# No scripts at all; the only style allowed is the inline stylesheet above (matched by hash).
CSP = f"default-src 'none'; style-src 'sha256-{CSS_HASH}'; img-src data:; base-uri 'none'; form-action 'none'"


def page(title: str, rd: RunData, body: Raw) -> str:
    badges = mode_badges(rd)
    return (
        "<!DOCTYPE html>\n<html lang=\"en\"><head><meta charset=\"utf-8\">"
        f'<meta http-equiv="Content-Security-Policy" content="{CSP}">'
        '<meta name="viewport" content="width=device-width, initial-scale=1">'
        '<meta name="robots" content="noindex">'
        f"<title>{e(title)}</title><style>{CSS}</style></head>"
        f'<body class="viz-root"><main><header class="top">'
        f'<nav><a href="index.html">Run</a><a href="portfolio.html">Portfolio</a></nav>'
        f"<h1>{e(title)}</h1><div>{badges} <span class=\"muted\">run {e(rd.run_id)} &middot; read-only "
        f"inspector; historical simulation, no real orders</span></div></header>{body}</main></body></html>\n"
    )


def mode_badges(rd: RunData, extra_flags: Iterable[str] = ()) -> Raw:
    m = rd.mode
    out = [badge(m, MODE_BADGES.get(m, "unknown"))]
    if "SYNTHETIC" in set(extra_flags):
        out.append(badge("SYNTHETIC", "synthetic"))
    return join(out, " ")


def row_badges(rd: RunData, o: Opp) -> Raw:
    out = [badge(rd.mode, MODE_BADGES.get(rd.mode, "unknown"))]
    if "SYNTHETIC" in o.flags:
        out.append(badge("SYNTHETIC", "synthetic"))
    if o.partition:
        out.append(badge(o.partition, "part"))
    if any(_bool(d.get("nav_complete")) is False for d in o.decisions):
        out.append(badge("! INCOMPLETE", "incomplete"))
    return join(out, " ")


# --------------------------------------------------------------------------- opportunity page


def _fmt_q(v: Any) -> str:
    d = _dec(v)
    return f"{float(d):.2%}" if d is not None else ""


def opp_page(rd: RunData, o: Opp) -> str:
    p, s = o.plan, o.snapshot
    t0 = _dt(p.get("t0") or s.get("t0"))
    deadline = t0 + timedelta(seconds=ORDER_VALIDITY_S) if t0 else None
    acts = {a: account_activity(rd, o, a) for a in o.accounts}
    body: list[Any] = []

    # 1 clock
    clock = [("schedule refresh (t0 - 60 s)", when(p.get("schedule_refresh_at"))),
             ("t0: decision snapshot, limit computed", when(p.get("t0") or s.get("t0"))),
             (f"entry deadline (t0 + {ORDER_VALIDITY_S} s, inclusive; 16.1 default)",
              when(deadline) if deadline else dash(None)),
             ("u: target exit", when(p.get("u")))]
    frames = []
    for a in o.accounts:
        for f in acts[a][0]:
            frames.append([when(f.get("frame_end")), a, f.get("kind"), f.get("side"), f.get("quantity"),
                           px(f.get("price"))])
    frames.sort(key=lambda r: str(r[0]))
    body.append(section("Clock", join([kv(clock), Raw("<h3>Fill and expiry frames</h3>"),
                                       table(["frame end", "account", "kind", "side", "qty", "price"], frames)]),
                        "clock"))

    # 2 release evidence and timing
    ev = [("issuer", o.issuer), ("event", o.event_id), ("policy", o.policy), ("partition", o.partition),
          ("timing class", s.get("timing_class") or p.get("timing_class")),
          ("research status", s.get("research_status")),
          ("eligibility reason", p.get("eligibility_reason")),
          ("schedule revised at t0 - 60 s", p.get("schedule_revised")),
          ("opportunity flags", join(flags_of(p.get("flags")), ", ")),
          ("skipped strikes", join(flags_of(p.get("skipped_strikes")), ", "))]
    for key in ("event", "release", "notice"):
        extra = p.get(key)
        if isinstance(extra, dict):
            ev += [(f"{key}.{k}", when(v) if str(k).endswith("_at") else v) for k, v in sorted(extra.items())
                   if not isinstance(v, (dict, list))]
    cited = flags_of(s.get("evidence_ids"))
    body.append(section("Release evidence and timing class", join([
        kv(ev), Raw("<h3>Cited evidence ids</h3>"),
        table(["evidence id"], [[c] for c in cited]) if cited else na("no evidence cited in the snapshot")]),
        "evidence"))

    # 3 package at t0
    legs = p.get("legs") or s.get("legs") or []
    leg_rows = [[leg.get("raw_symbol"), leg.get("right"), leg.get("strike"), leg.get("expiration"),
                 leg.get("instrument_id"), leg.get("multiplier")] for leg in legs if isinstance(leg, dict)]
    pkg = [("ask A0 at t0", p.get("a0") or s.get("a0")), ("bid B0 at t0", s.get("b0")),
           ("mid P0", p.get("p0") or s.get("p0")), ("spread S0 / P0", p.get("s0")),
           ("spot mid", s.get("spot_mid")), ("IM0 = P0 / spot", s.get("im0")),
           ("historical move", s.get("hist_move")), ("rho = hist / IM0", s.get("ratio")),
           ("research cost (RESEARCH account)", p.get("research_cost_usd")),
           ("snapshot id", Raw(f'<code>{e(s.get("snapshot_id"))}</code>') if s.get("snapshot_id") else None)]
    body.append(section("Package at t0", join([
        table(["leg", "right", "strike", "expiry", "instrument id", "multiplier"], leg_rows), kv(pkg)]), "package"))

    # 4 move forecast vs baseline vs IM_f
    fcs = sorted(forecasts_for(rd, o.event_id),
                 key=lambda r: SOURCE_ORDER.index(r.get("source")) if r.get("source") in SOURCE_ORDER else 9)
    if fcs:
        im_f = next((_dec(r.get("im_f")) for r in fcs if _dec(r.get("im_f")) is not None), None)
        m = realized_move(rd, o.event_id)
        frows = [[r.get("source"), r.get("status"), when(r.get("issued_at")) if r.get("issued_at") else None,
                  *[_fmt_q((r.get("quantiles") or {}).get(k)) for k in QKEYS], _fmt_q(r.get("im_f")),
                  r.get("p_exceed"), join(flags_of(r.get("evidence_ids")), ", "), r.get("contamination"),
                  r.get("cost_usd")] for r in fcs]
        body.append(section("Move forecast vs baseline vs IM_f", join([
            svg_intervals(fcs, im_f, m, f"{o.event_id}: reaction-move forecasts"),
            table(["source", "status", "issued", "Q.10", "Q.25", "Q.50", "Q.75", "Q.90", "IM_f", "P(m > IM_f)",
                   "evidence", "contamination", "cost USD"], frows),
            Raw('<p class="note">Realized move shown only when the evaluator published it in scorecard.json.</p>')]),
            "forecast"))
    else:
        body.append(section("Move forecast vs baseline vs IM_f",
                            na("not available (no move_forecasts.parquet rows or scorecard forecast rows "
                               "for this event)"), "forecast"))

    # 5 decision waterfall per arm: V -> L -> ask -> fill -> exit bids -> P&L
    wrows = []
    for a in o.accounts:
        ad, dr = o.arm_decision(a), o.decision_row(a)
        fills, _ = acts[a]
        entry = [f for f in fills if f.get("side") == "BUY" and f.get("kind") == "FILL"]
        expired = [f for f in fills if f.get("kind") == "EXPIRE"]
        exits = [f for f in fills if f.get("side") == "SELL" and f.get("kind") == "FILL"]
        if entry:
            ask = join([e(px(entry[0].get("price"))), Raw(" at "), e(compact_when(entry[0].get("frame_end")))])
        elif expired:
            ask = join([Raw("ask &gt; L in every frame; expired "), e(compact_when(expired[0].get("frame_end")))])
        else:
            ask = None
        exit_txt = join([join([e(f.get("quantity")), Raw(" @ "), e(px(f.get("price"))), Raw(" at "),
                               e(compact_when(f.get("frame_end")))]) for f in exits], "<br>") if exits else None
        flags = flags_of(dr.get("flags")) or flags_of(ad.get("flags"))
        wrows.append([
            Raw(f'<span class="sw {series_class(a)}"></span> {e(a)}'),
            dr.get("action") or ad.get("action"),
            px(dr.get("v") or ad.get("v")), px(dr.get("limit") or ad.get("limit")),
            dr.get("proposed_quantity") or ad.get("proposed_quantity"), dr.get("authorized_quantity"),
            ask, exit_txt,
            usd_cents(dr.get("entry_cost_cents")) if dr.get("entry_cost_cents") not in (None, "", "0") else None,
            usd_cents(dr.get("exit_proceeds_cents")) if dr.get("exit_proceeds_cents") not in (None, "", "0") else None,
            usd_cents(dr.get("realized_pnl_cents"), signed=True) if dr.get("realized_pnl_cents") not in (None, "") else None,
            Raw(f"<strong>{e(dr.get('primary_reason') or ad.get('primary_reason'))}</strong>"),
            join(flags, ", "),
            dr.get("model_id") or ad.get("model_id") or (s.get("model_ids") or {}).get(arm_of(a)),
            badge("! INCOMPLETE", "incomplete") if _bool(dr.get("nav_complete")) is False else None,
        ])
    body.append(section("Decision per arm: V, L, ask at the fill frame, fill or pass, exits, P&L", join([
        table(["account", "action", "V", "L", "q proposed", "q authorized", "ask at fill frame", "exit fills (bid)",
               "entry cost", "exit proceeds", "realized P&L", "fill or pass reason", "flags", "model",
               "complete"], wrows, cls="dense"),
        Raw('<p class="note">V = forecast exit value and L = limit, USD per share per package; prices are package '
            "sums of the two legs; cash = 100 &times; price &times; quantity plus fees.</p>")]), "decisions"))

    # 6 journal lines with cash after each
    jparts = []
    for a in o.accounts:
        _, jrows = acts[a]
        rows = [[j.get("seq"), when(j.get("ts")), j.get("kind"), j.get("quantity"), px(j.get("price")),
                 usd_cents(j.get("cash_delta_cents"), signed=True), usd_cents(j.get("reserved_delta_cents"), signed=True),
                 usd_cents(j.get("fee_cents")), usd_cents(j.get("cash_after_cents")),
                 usd_cents(j.get("reserved_after_cents")), j.get("note")] for j in jrows]
        jparts.append(Raw(f"<h3>{e(a)}</h3>"))
        jparts.append(table(["seq", "ts", "kind", "qty", "price", "cash delta", "reserved delta", "fee",
                             "cash after", "reserved after", "note"], rows, cls="dense") if rows
                      else na("no journal lines for this opportunity"))
    body.append(section("Journal lines and cash after each", join(jparts), "journal"))

    title = f"{o.issuer or '?'} {o.event_id} {o.policy}"
    head = Raw(f"<p>{row_badges(rd, o)}</p>")
    return page(title, rd, join([head, *body]))


# --------------------------------------------------------------------------- portfolio


@dataclass
class AccountSummary:
    account_id: str
    start_cents: int | None
    final_nav_cents: int | None
    nav_complete: bool
    research_usd: Decimal
    gross_premium_cents: int
    open_packages: int
    final_reserved_cents: int | None
    max_reserved_cents: int
    flags: list[str]
    nav_points: list[tuple[str, int, str]]

    @property
    def trading_roi_pct(self) -> Decimal | None:
        if not self.start_cents or self.final_nav_cents is None:
            return None
        return Decimal(100 * (self.final_nav_cents - self.start_cents)) / Decimal(self.start_cents)

    @property
    def economic_roi_pct(self) -> Decimal | None:
        t = self.trading_roi_pct
        if t is None or not self.start_cents:
            return None
        return t - Decimal(100) * self.research_usd * 100 / Decimal(self.start_cents)


def account_summaries(rd: RunData) -> list[AccountSummary]:
    accts = {r.get("account_id") for r in rd.nav} | {j.get("account_id") for j in rd.journal} | \
        {d.get("account_id") for d in rd.decisions}
    out = []
    for a in sorted((x for x in accts if x), key=arm_rank):
        nav = sorted((r for r in rd.nav if r.get("account_id") == a), key=lambda r: (_dt(r.get("ts")) or datetime.min))
        pts = [(str(r.get("ts")), v, "" if _bool(r.get("nav_complete")) is not False else " (INCOMPLETE mark)")
               for r in nav if (v := _int(r.get("nav_cents"))) is not None]
        jr = sorted((j for j in rd.journal if j.get("account_id") == a), key=lambda j: _int(j.get("seq")) or 0)
        start = next((_int(j.get("cash_delta_cents")) for j in jr if j.get("kind") == "OPEN_ACCOUNT"), None)
        if start is None and pts:
            start = pts[0][1]
        held: dict[str, int] = {}
        gross = 0
        max_res = 0
        for j in jr:
            k, q = j.get("kind"), _int(j.get("quantity")) or 0
            pk = str(j.get("position_key") or "")
            if k == "ENTRY_FILL":
                held[pk] = held.get(pk, 0) + q
                gross += -(_int(j.get("cash_delta_cents")) or 0)
            elif k == "EXIT_FILL":
                held[pk] = held.get(pk, 0) - q
            max_res = max(max_res, _int(j.get("reserved_after_cents")) or 0)
        drows = [d for d in rd.decisions if d.get("account_id") == a]
        research = sum((_dec(d.get("research_cost_usd")) or Decimal(0) for d in drows), Decimal(0))
        flags: list[str] = []
        for d in drows:
            for f in flags_of(d.get("flags")):
                if f in ("MISSING_EXIT", "EXIT_UNRESOLVED", "SYNTHETIC") and f not in flags:
                    flags.append(f)
            if d.get("primary_reason") == "FILLED_OPEN" and "FILLED_OPEN" not in flags:
                flags.append("FILLED_OPEN")
        complete = all(_bool(r.get("nav_complete")) is not False for r in nav) and \
            all(_bool(d.get("nav_complete")) is not False for d in drows)
        out.append(AccountSummary(
            account_id=a, start_cents=start, final_nav_cents=pts[-1][1] if pts else None, nav_complete=complete,
            research_usd=research, gross_premium_cents=gross, open_packages=sum(v for v in held.values() if v > 0),
            final_reserved_cents=_int(jr[-1].get("reserved_after_cents")) if jr else None, max_reserved_cents=max_res,
            flags=flags, nav_points=pts))
    return out


def _pct(d: Decimal | None) -> str:
    return "" if d is None else f"{d.quantize(Decimal('0.0001'))}%"


def nav_charts(rd: RunData, sums: list[AccountSummary]) -> Raw:
    if not rd.nav:
        return na("NAV paths not available (nav.csv missing or empty)")
    policies = sorted({s.account_id.split(":")[0] for s in sums if s.nav_points})
    return join(svg_nav([(s.account_id, s.nav_points) for s in sums
                         if s.account_id.split(":")[0] == pol], f"NAV path: {pol} accounts")
                for pol in policies)


def portfolio_page(rd: RunData) -> str:
    sums = account_summaries(rd)
    rows = []
    for s in sums:
        comp = badge("complete", "ok") if s.nav_complete else badge("! INCOMPLETE", "incomplete")
        roi = _pct(s.trading_roi_pct) if s.nav_complete else join([e(_pct(s.trading_roi_pct)), Raw(" "),
                                                                   badge("! INCOMPLETE", "incomplete")])
        rows.append([Raw(f'<span class="sw {series_class(s.account_id)}"></span> {e(s.account_id)}'),
                     usd_cents(s.start_cents), usd_cents(s.final_nav_cents), roi, _pct(s.economic_roi_pct),
                     str(s.research_usd), usd_cents(s.gross_premium_cents), s.open_packages,
                     usd_cents(s.max_reserved_cents), usd_cents(s.final_reserved_cents), comp,
                     join(s.flags, ", ")])
    sc_accts = (rd.scorecard or {}).get("accounts") if rd.scorecard else None
    body = [
        section("NAV paths", nav_charts(rd, sums), "nav"),
        section("Accounts: ROI, exposure, completeness", join([
            table(["account", "start", "final NAV", "trading ROI", "economic ROI", "research USD",
                   "gross premium deployed", "open packages", "max reserved", "final reserved", "marks",
                   "flags"], rows),
            Raw('<p class="note">Inspector recomputation from nav.csv and journal.csv (18.5 definitions); the '
                "evaluator's scorecard.json is authoritative. Accounts are never summed into one portfolio.</p>")]),
            "accounts"),
    ]
    if isinstance(sc_accts, (dict, list)):
        body.append(section("Scorecard accounts (evaluator)", render_json(sc_accts), "sc-accounts"))
    nav_tables = []
    for s in sums:
        nav_tables.append(Raw(f"<details><summary>{e(s.account_id)}: {len(s.nav_points)} NAV points</summary>"))
        nav_tables.append(table(["ts", "NAV", "note"], [[when(t), usd_cents(v), tip] for t, v, tip in s.nav_points]))
        nav_tables.append(Raw("</details>"))
    body.append(section("NAV table view", join(nav_tables) if sums else na(), "nav-table"))
    return page("Portfolio", rd, join(body))


# --------------------------------------------------------------------------- generic JSON and index


def render_json(obj: Any, depth: int = 0) -> Raw:
    if depth > 4:
        return Raw(f"<code>{e(json.dumps(obj, default=str)[:400])}</code>")
    if isinstance(obj, dict):
        if not obj:
            return dash(None)
        return Raw('<div class="tw"><table class="kv"><tbody>' + "".join(
            f"<tr><th>{e(k)}</th><td>{render_json(v, depth + 1)}</td></tr>" for k, v in obj.items())
            + "</tbody></table></div>")
    if isinstance(obj, list):
        if obj and all(isinstance(x, dict) for x in obj[:200]):
            keys = list(dict.fromkeys(k for x in obj[:200] for k in x))
            rows = [[render_json(x.get(k), depth + 1) for k in keys] for x in obj[:200]]
            more = na(f"{len(obj) - 200} more rows not shown") if len(obj) > 200 else Raw("")
            return join([table(keys, rows), more])
        return join([e(", ".join(json.dumps(x, default=str) if isinstance(x, (dict, list)) else str(x)
                                 for x in obj[:200]))])
    return dash(obj)


FUNNEL_ORDER = ("expected_releases", "schedule_recovered", "timing_confirmed_or_inferred", "timing_confirmed",
                "session_supported", "definitions_standard", "matched_t0_frame", "spread_ok", "affordable",
                "model_supported", "buy_or_pass", "decided", "buy", "filled", "closed_or_open", "closed", "open")


def _funnel_sorted(st: list[tuple[str, int]]) -> list[tuple[str, int]]:
    known = [x for x in st if x[0] in FUNNEL_ORDER]
    if len(known) < 2:
        return st
    return sorted(known, key=lambda x: FUNNEL_ORDER.index(x[0])) + [x for x in st if x[0] not in FUNNEL_ORDER]


def _funnels(sc: dict | None) -> list[tuple[str, list[tuple[str, int]]]]:
    if not isinstance(sc, dict):
        return []
    out = []

    def stages(x: Any) -> list[tuple[str, int]]:
        if isinstance(x, dict) and x and all(_int(v) is not None for v in x.values()):
            return [(str(k), _int(v) or 0) for k, v in x.items()]
        if isinstance(x, list) and x and all(isinstance(r, dict) for r in x):
            res = []
            for r in x:
                name = r.get("stage") or r.get("name")
                c = _int(r.get("count", r.get("n")))
                if name is not None and c is not None:
                    res.append((str(name), c))
            return res
        return []

    def nested(x: Any) -> list[tuple[str, int]]:
        # A9 shape: {"stages": [{"stage", "count", "denominator"}], "counts": {...}, "accounts": {...}}
        if not isinstance(x, dict):
            return []
        return stages(x.get("stages")) or stages(x.get("counts"))

    variants = (("primary", "primary, CONFIRMED timing"), ("sensitivity", "sensitivity, adds INFERRED"))
    f = sc.get("funnel")
    if stages(f):
        out.append(("Population funnel", stages(f)))
    elif isinstance(f, dict):
        for pol, v in f.items():
            if stages(v):
                out.append((f"Population funnel: {pol}", stages(v)))
            elif isinstance(v, dict):
                for key, label in variants:
                    if nested(v.get(key)):
                        out.append((f"Population funnel: {pol} ({label})", nested(v.get(key))))
    for k, v in sc.items():
        if k.startswith("funnel_") and stages(v):
            out.append((f"Population funnel: {k[len('funnel_'):].upper()}", stages(v)))
    return out


def _funnel_accounts(sc: dict | None) -> list[tuple[str, dict]]:
    """Per-account terminal stages (buy, pass, filled, closed, open) from funnel[policy].primary.accounts."""
    f = (sc or {}).get("funnel") if isinstance(sc, dict) else None
    if not isinstance(f, dict):
        return []
    out = []
    for pol, v in f.items():
        accts = (v.get("primary") or {}).get("accounts") if isinstance(v, dict) and isinstance(v.get("primary"), dict) \
            else None
        if isinstance(accts, dict) and accts:
            out.append((str(pol), accts))
    return out


def index_page(rd: RunData, opps: list[Opp]) -> str:
    card = rd.card or {}
    body: list[Any] = []
    if rd.card is None:
        body.append(section("Run card", na("run.json not available"), "card"))
    else:
        body.append(section("Run card", join([
            kv([("run id", card.get("run_id")), ("mode", card.get("mode")), ("created", when(card.get("created_at"))),
                ("git SHA", Raw(f"<code>{e(card.get('git_sha'))}</code>")),
                ("config hash", Raw(f"<code>{e(card.get('config_hash'))}</code>")),
                ("data manifest hash", Raw(f"<code>{e(card.get('data_manifest_hash'))}</code>")
                 if card.get("data_manifest_hash") else "not available (no data/MANIFEST.sha256)"),
                ("sealed at", when(card.get("sealed_at")) if card.get("sealed_at") else None),
                ("notes", card.get("notes"))]),
            Raw("<h3>Adapters and durability</h3>"),
            table(["adapter", "impl", "durable"],
                  [[k, (v or {}).get("impl") if isinstance(v, dict) else v,
                    (v or {}).get("durable") if isinstance(v, dict) else None]
                   for k, v in (card.get("adapters") or {}).items()]),
            Raw("<h3>Sponsor services (22.1 rule 7)</h3>"),
            table(["service", "enabled", "active", "plan", "version", "usage"],
                  [[k, v.get("enabled"), v.get("active"), v.get("plan"), v.get("version"),
                    ", ".join(f"{a}={b}" for a, b in (v.get("usage") or {}).items())]
                   for k, v in (card.get("sponsors") or {}).items() if isinstance(v, dict)]),
            Raw("<h3>Provider costs (USD)</h3>"), render_json(card.get("provider_costs_usd") or {}),
            Raw("<h3>Model artifact ids</h3>"), render_json(card.get("model_artifact_ids") or {}),
            Raw("<h3>Sealed hashes</h3>"), render_json(card.get("sealed_hashes") or {})]), "card"))

    body.append(section("Run files", table(["file", "status"], [[k, v] for k, v in rd.files.items()]), "files"))

    orows = []
    for o in opps:
        reasons = []
        for a in o.accounts:
            dr, ad = o.decision_row(a), o.arm_decision(a)
            reasons.append(f"{arm_of(a)}: {dr.get('primary_reason') or ad.get('primary_reason') or ad.get('action') or '?'}")
        orows.append([Raw(f'<a href="{e(o.page)}">{e(o.event_id)}</a>'), o.issuer, o.policy, row_badges(rd, o),
                      when(o.plan.get("t0")) if o.plan.get("t0") else None,
                      (o.snapshot.get("timing_class") or None), Raw("<br>".join(e(r) for r in reasons))])
    body.append(section("Opportunities", table(["event", "issuer", "policy", "badges", "t0", "timing",
                                                "primary reason per account"], orows)
                        if opps else na("no opportunities (opportunities.jsonl and decisions.csv not available)"),
                        "opps"))

    # 19.3 exhibits
    ex: list[Any] = []
    funnels = _funnels(rd.scorecard)
    ex.append(join(svg_funnel(_funnel_sorted(st), t) for t, st in funnels) if funnels
              else na("Population funnel: not available (scorecard.json has no funnel)"))
    for pol, accts in _funnel_accounts(rd.scorecard):
        keys = list(dict.fromkeys(k for v in accts.values() if isinstance(v, dict) for k in v))
        ex.append(Raw(f"<h3>{e(pol)}: terminal stages per account</h3>"))
        ex.append(table(["account", *keys], [[a, *[(v or {}).get(k) for k in keys]]
                                             for a, v in sorted(accts.items(), key=lambda kv_: arm_rank(kv_[0]))]))
    sums = account_summaries(rd)
    ex.append(nav_charts(rd, sums))
    ex.append(Raw('<p class="note">Table view and ROI: <a href="portfolio.html">portfolio page</a>.</p>'))
    wf = []
    for o in opps:
        for a in o.accounts:
            dr, ad = o.decision_row(a), o.arm_decision(a)
            fills, _ = account_activity(rd, o, a)
            entry = next((f for f in fills if f.get("side") == "BUY" and f.get("kind") == "FILL"), None)
            exits = [f for f in fills if f.get("side") == "SELL" and f.get("kind") == "FILL"]
            wf.append([Raw(f'<a href="{e(o.page)}">{e(o.event_id)}</a>'), a, px(dr.get("v") or ad.get("v")),
                       px(dr.get("limit") or ad.get("limit")), px(o.plan.get("a0")),
                       f"{px(entry.get('price'))} at {compact_when(entry.get('frame_end'))}" if entry else None,
                       ", ".join(f"{f.get('quantity')}@{px(f.get('price'))}" for f in exits) or None,
                       usd_cents(dr.get("realized_pnl_cents"), signed=True) if dr.get("realized_pnl_cents") else None,
                       dr.get("primary_reason") or ad.get("primary_reason")])
    ex.append(Raw("<h3>Decision waterfall: V &rarr; L &rarr; ask &rarr; fill &rarr; exit bid &rarr; P&amp;L</h3>"))
    ex.append(table(["event", "account", "V", "L", "ask at t0", "fill", "exit bids", "P&L", "reason"], wf)
              if wf else na("decision waterfall: not available"))
    fc_rows = _scorecard_forecast_rows(rd.scorecard) or rd.move_forecasts
    ex.append(Raw("<h3>Forecast intervals</h3>"))
    if fc_rows:
        for ev_id in dict.fromkeys(str(r.get("event_id")) for r in fc_rows):
            rows = [r for r in fc_rows if str(r.get("event_id")) == ev_id]
            im_f = next((_dec(r.get("im_f")) for r in rows if _dec(r.get("im_f")) is not None), None)
            ex.append(svg_intervals(rows, im_f, realized_move(rd, ev_id), f"{ev_id}"))
    else:
        ex.append(na("forecast intervals: not available"))
    body.append(section("Exhibits (19.3)", join(ex), "exhibits"))

    if rd.scorecard is not None:
        body.append(section("Scorecard (scorecard.json)", render_json(rd.scorecard), "scorecard"))
    else:
        body.append(section("Scorecard", na("scorecard.json not available (run desk evaluate)"), "scorecard"))
    body.append(section("Stress set (stress.json)", render_json(rd.stress) if rd.stress is not None
                        else na("stress.json not available (run desk stress)"), "stress"))
    if rd.event_rows:
        body.append(section("Event rows: one sized position if admitted (18.4)", table(
            list(rd.event_rows[0].keys()), [list(r.values()) for r in rd.event_rows]), "event-rows"))
    return page(f"Run {rd.run_id}", rd, join(body))


# --------------------------------------------------------------------------- entry point


def build_inspector(run_dir: Path, out_dir: Path | None = None) -> Path:
    """Render the run directory into a static site; returns the path of index.html."""
    run_dir = Path(run_dir)
    if not run_dir.is_dir():
        raise FileNotFoundError(f"run directory not found: {run_dir}")
    out = Path(out_dir) if out_dir else run_dir / "inspector"
    out.mkdir(parents=True, exist_ok=True)
    rd = load_run(run_dir)
    opps = opportunities(rd)
    for o in opps:
        (out / o.page).write_text(opp_page(rd, o), encoding="utf-8")
    (out / "portfolio.html").write_text(portfolio_page(rd), encoding="utf-8")
    index = out / "index.html"
    index.write_text(index_page(rd, opps), encoding="utf-8")
    return index
