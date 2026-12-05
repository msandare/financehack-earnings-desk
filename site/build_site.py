#!/usr/bin/env python3
"""Build the static showcase site and walkthrough video for the Autonomous Earnings-Options Desk.

    uv run python site/build_site.py [--run <run_dir>] [--out site/dist] [--no-shots] [--no-video] [--keep-frames]

Writes <out>/index.html (one self-contained page: inline CSS, JS and SVG; no fonts, CDNs or network requests),
<out>/assets/screens/*.png (headless-Chrome screenshots) and <out>/assets/walkthrough.mp4 (silent H.264, 1080p30).

Content sources:
  site/content.yaml           team, members, tools, sponsors, repo link (editable copy)
  fixtures/wf0/wf0.json       the synthetic WF-0 event used for "One decision, end to end" (always)
  <run>/scorecard.json        Results section when --run is given and the file exists; otherwise WF-0 fixture results
  <run>/nav.csv, run.json     NAV paths and active sponsor services for that run (optional)
  ui.inspector                read-only inspector pages, screenshotted when --run is given and the module exists

The build never reads secret values except to verify that none of them leaked into the output, never opens a
network port (Chrome is driven over --remote-debugging-pipe) and leaves no process running.
"""
from __future__ import annotations

import argparse
import base64
import csv
import html
import json
import math
import os
import re
import select
import shutil
import subprocess
import sys
import tempfile
import time
from datetime import date, datetime, timedelta, timezone
from decimal import ROUND_FLOOR, Decimal
from pathlib import Path
from zoneinfo import ZoneInfo

SITE = Path(__file__).resolve().parent
ROOT = SITE.parent
SRC = SITE / "src"
WF0_PATH = ROOT / "fixtures" / "wf0" / "wf0.json"
ET = ZoneInfo("America/New_York")
CHROME = os.environ.get("CHROME_BIN") or "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"
FFMPEG = shutil.which("ffmpeg") or "/opt/homebrew/bin/ffmpeg"
FFPROBE = shutil.which("ffprobe") or "/opt/homebrew/bin/ffprobe"
W, H = 1920, 1080
FPS = 30

ARM_ORDER = ["CASH", "ALWAYS_BUY", "PRICE_ONLY", "CHALLENGER", "RESEARCH", "ALWAYS_BUY_SHARED", "HIST_GATED",
             "AGENT_GATED", "SHORT_FLY_ALL", "SHORT_FLY_LOW"]
# Categorical slots validated for the dark surface (fixed order, never cycled); CASH is the neutral reference.
ARM_COLOR = {"CASH": "#8f98a8", "ALWAYS_BUY": "#3987e5", "PRICE_ONLY": "#d95926", "CHALLENGER": "#199e70",
             "RESEARCH": "#c98500"}
EXTRA_COLORS = ["#d55181", "#008300", "#9085e9", "#e66767"]
ARM_LABEL = {"CASH": "Cash", "ALWAYS_BUY": "Always-buy", "PRICE_ONLY": "Price-only", "CHALLENGER": "Challenger",
             "RESEARCH": "Research"}
SECRET_FALLBACK = ("DATABENTO_API_KEY", "APCA_API_KEY_ID", "APCA_API_SECRET_KEY", "LLM_API_KEY", "TYPESAFE_API_KEY",
                   "MONGODB_URI_DECISION", "MONGODB_URI_EVAL", "MONGODB_URI_VIEWER", "YDC_API_KEY",
                   "ARCHIL_MOUNT_TOKEN_LAKE", "ARCHIL_MOUNT_TOKEN_ORACLE", "ANTHROPIC_API_KEY")
EMAIL_RE = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9-]+\.[A-Za-z0-9.-]+")


# =============================================================================================== small helpers


def esc(x) -> str:
    return html.escape("" if x is None else str(x), quote=True)


def dec(x) -> Decimal | None:
    if x is None or x == "":
        return None
    try:
        return Decimal(str(x))
    except Exception:  # noqa: BLE001
        return None


def ts(s: str) -> datetime:
    return datetime.fromisoformat(str(s).replace("Z", "+00:00"))


def et(s: str) -> datetime:
    return ts(s).astimezone(ET)


def hhmm(s: str) -> str:
    return et(s).strftime("%H:%M")


def day(s: str | date, short: bool = False) -> str:
    d = et(s) if isinstance(s, str) else s
    return f"{d.strftime('%a %b')} {d.day}" + ("" if short else f", {d.year}")


def money(cents: int | Decimal, signed: bool = False) -> str:
    v = Decimal(cents) / 100
    sign = ""
    if v < 0:
        sign = "−"
    elif signed and v > 0:
        sign = "+"
    return f"{sign}${abs(v):,.2f}"


def usd(x: Decimal | str | None, dp: int = 2) -> str:
    v = dec(x)
    if v is None:
        return "–"
    return f"{'−' if v < 0 else ''}${abs(v):,.{dp}f}"


def px(x: Decimal | str | None, dp: int = 2) -> str:
    v = dec(x)
    return "–" if v is None else f"{v:.{dp}f}"


def pct(x: Decimal | str | None, dp: int = 2, signed: bool = False, scale100: bool = False) -> str:
    v = dec(x)
    if v is None:
        return "–"
    if scale100:
        v = v * 100
    if v == 0:
        return f"{Decimal(0):.{dp}f}%"
    sign = "−" if v < 0 else ("+" if signed else "")
    return f"{sign}{abs(v):.{dp}f}%"


def pp(x) -> str:
    v = dec(x)
    if v is None:
        return "–"
    return f"{'−' if v < 0 else '+' if v > 0 else ''}{abs(v):.4f} pp"


def floor_cent(x: Decimal) -> Decimal:
    return (x * 100).to_integral_value(rounding=ROUND_FLOOR) / 100


def initials(name: str) -> str:
    parts = [p for p in re.split(r"\s+", name.strip()) if p]
    return "".join(p[0] for p in parts[:2]).upper() or "?"


def read_text(p: Path) -> str:
    return p.read_text(encoding="utf-8")


def log(msg: str) -> None:
    print(f"[site] {msg}", flush=True)


# =============================================================================================== WF-0 model


class WF0:
    """Everything the timeline shows, read from fixtures/wf0/wf0.json and re-derived where the rules allow."""

    def __init__(self, raw: dict):
        self.raw = raw
        self.plan = raw["plans"][0]
        self.snap = self.plan["snapshot"]
        self.exp = raw["expected"]
        self.event = raw["events"][0]
        self.notice = raw["notice"]
        self.actual = raw["actual_releases"][0]
        self.t = self.exp["timestamps"]
        self.issuer = self.plan["issuer"]
        legs = self.plan["legs"]
        self.call = next(lg for lg in legs if lg["right"] == "C")
        self.put = next(lg for lg in legs if lg["right"] == "P")
        bench = raw["legs"]["benchmark"]
        self.bcall = next(lg for lg in bench if lg["right"] == "C")
        self.bput = next(lg for lg in bench if lg["right"] == "P")
        self.q = {(r["frame_end"], r["instrument_id"]): r for r in raw["leg_quotes"]}
        frames = sorted({r["frame_end"] for r in raw["leg_quotes"]})
        t0, u = ts(self.t["t0"]), ts(self.t["u"])
        s_date = date.fromisoformat(self.event["planned_s"])
        self.s_date, self.n_date = s_date, date.fromisoformat(self.event["planned_n"])
        self.bench = self.pkg(self.t["t_f"], self.bcall, self.bput)
        self.entry = [self.pkg(f, self.call, self.put) for f in frames
                      if ts(f) >= t0 and et(f).date() == s_date]
        self.exits = [self.pkg(f, self.call, self.put) for f in frames if ts(f) > u]
        self.spot = {r["ts"]: dec(r["mid"]) for r in raw["spot"]}
        self.closes = {r["session"]: dec(r["close"]) for r in raw["daily_closes"]}
        self.fc = {m["source"]: m for m in raw["move_forecasts"]}
        self.label = self.exp["labels"][0]
        self.p0, self.a0, self.b0 = dec(self.snap["p0"]), dec(self.snap["a0"]), dec(self.snap["b0"])
        self.spot_t0 = dec(self.snap["spot_mid"])
        self.im0, self.ratio, self.hist = dec(self.snap["im0"]), dec(self.snap["ratio"]), dec(self.snap["hist_move"])
        self.s0 = dec(self.plan["s0"])
        self.im_f = dec(self.exp["im_f"])
        self.deadline = self.t["entry_deadline"]
        self.research_cost = dec(self.plan["research_cost_usd"])
        self.c0 = 5_000_000
        self.arms = []
        fee_pkg = None
        for ad in self.plan["arm_decisions"]:
            acct = self.exp["accounts"][ad["account_id"]]
            jr = acct["journal"]
            fill = next((j for j in jr if j["kind"] == "ENTRY_FILL"), None)
            if fill and fill["quantity"]:
                fee_pkg = Decimal(fill["fee_cents"]) / 100 / fill["quantity"]
            reserve = next((j for j in jr if j["kind"] == "RESERVE"), None)
            flags = list(dict.fromkeys(list(ad.get("flags") or []) + list(acct.get("flags") or [])))
            self.arms.append({
                "arm": ad["arm"], "account_id": ad["account_id"], "action": ad["action"], "v": dec(ad["v"]),
                "limit": dec(ad["limit"]), "q": ad["proposed_quantity"], "flags": flags,
                "reason": acct["primary_reason"], "journal": jr, "fill": fill,
                "exits": [j for j in jr if j["kind"] == "EXIT_FILL"],
                "reserved_cents": reserve["reserved_delta_cents"] if reserve else 0,
                "pnl_cents": acct["realized_pnl_cents"], "final_cash": acct["final_cash_cents"],
                "troi": dec(acct["trading_roi_pct"]), "eroi": dec(acct["economic_roi_pct"]),
            })
        self.fee_pkg = fee_pkg if fee_pkg is not None else Decimal("1.40")
        self.hurdle = max(Decimal(5), Decimal("0.03") * 100 * self.p0)
        self.deduct = (2 * self.fee_pkg + self.hurdle) / 100
        self.warnings: list[str] = []
        self._check()

    def pkg(self, frame: str, c: dict, p: dict) -> dict | None:
        cq, pq = self.q.get((frame, c["instrument_id"])), self.q.get((frame, p["instrument_id"]))
        if not cq or not pq:
            return None
        return {"frame": frame, "call": cq, "put": pq, "A": dec(cq["ask"]) + dec(pq["ask"]),
                "B": dec(cq["bid"]) + dec(pq["bid"]), "ask_size": min(cq["ask_size"], pq["ask_size"]),
                "bid_size": min(cq["bid_size"], pq["bid_size"]),
                "mid": (dec(cq["ask"]) + dec(cq["bid"]) + dec(pq["ask"]) + dec(pq["bid"])) / 2}

    def arm(self, name: str) -> dict:
        return next(a for a in self.arms if a["arm"] == name)

    def _check(self) -> None:
        """Re-derive limits, fills and cash from the rules and compare with the hand-computed expectations."""
        t0, dl = ts(self.t["t0"]), ts(self.deadline)
        for a in self.arms:
            if a["arm"] == "CASH":
                continue
            want = floor_cent(self.a0 * Decimal("1.02")) if a["arm"] == "ALWAYS_BUY" else floor_cent(a["v"] - self.deduct)
            if a["limit"] != want:
                self.warnings.append(f"{a['arm']}: limit {a['limit']} != re-derived {want}")
            hit = next((f for f in self.entry if t0 < ts(f["frame"]) <= dl and f["A"] <= a["limit"]
                        and f["ask_size"] >= a["q"]), None)
            got = a["fill"]
            if (hit is None) != (got is None) or (hit and got and (hit["frame"] != got["ts"] or hit["A"] != dec(got["price"]))):
                self.warnings.append(f"{a['arm']}: re-derived fill {hit and (hit['frame'], hit['A'])} != fixture {got and (got['ts'], got['price'])}")
            if a["final_cash"] != self.c0 + a["pnl_cents"]:
                self.warnings.append(f"{a['arm']}: C0 + P&L != cash")
        b = self.bench
        if b and self.spot.get(self.t["t_f"]):
            imf = b["mid"] / self.spot[self.t["t_f"]]
            if abs(imf - self.im_f) > Decimal("1e-9"):
                self.warnings.append(f"IM_f {imf} != fixture {self.im_f}")

    def nav_paths(self) -> dict[str, list[tuple[str, int]]]:
        """NAV on the observed valuation grid (decision frame and exit frames), bid-marked inventory."""
        grid = [self.t["t0"]] + [f["frame"] for f in self.exits]
        bid = {f["frame"]: f["B"] for f in self.exits}
        out = {}
        for a in self.arms:
            pts = []
            for g in grid:
                cash = self.c0
                held = 0
                for j in a["journal"]:
                    if ts(j["ts"]) <= ts(g):
                        cash = j["cash_after"]
                        if j["kind"] == "ENTRY_FILL":
                            held += j["quantity"]
                        if j["kind"] == "EXIT_FILL":
                            held -= j["quantity"]
                inv = int(held * 100 * bid.get(g, 0) * 100) if held else 0
                pts.append((g, cash + inv))
            out[a["account_id"]] = pts
        return out


# =============================================================================================== SVG/HTML parts

BRAND = ('<svg class="brand-mark" viewBox="0 0 32 32" aria-hidden="true"><rect x="1" y="1" width="30" height="30" '
         'rx="9" fill="#141a27" stroke="rgba(143,163,255,.5)"/><path d="M7 21 L13 11 L16 16 L19 11 L25 21" fill="none" '
         'stroke="#8fa3ff" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round"/><circle cx="16" cy="16" '
         'r="2" fill="#f0c36a"/></svg>')

ICONS = {
    "clock": '<path d="M12 7v5l3 2" /><circle cx="12" cy="12" r="8.5" />',
    "seal": '<rect x="5" y="10.5" width="14" height="9.5" rx="2.5" /><path d="M8.5 10.5V8a3.5 3.5 0 0 1 7 0v2.5" />',
    "spread": '<path d="M4 16h16M7 12l-3 4 3 4M17 12l3 4-3 4" /><path d="M12 4v8" />',
    "ledger": '<rect x="5" y="4" width="14" height="16" rx="2.5" /><path d="M9 9h6M9 13h6M9 17h3" />',
    "lock": '<rect x="5" y="10.5" width="14" height="9.5" rx="2.5" /><path d="M8.5 10.5V8a3.5 3.5 0 0 1 7 0v2.5" />',
}


def icon(name: str, size: int = 22, color: str = "currentColor") -> str:
    return (f'<svg width="{size}" height="{size}" viewBox="0 0 24 24" fill="none" stroke="{color}" stroke-width="1.7" '
            f'stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">{ICONS[name]}</svg>')


VERDICT_CLASS = [("EFFECT ABOVE", "v-effect"), ("POSITIVE EFFECT", "v-positive"),
                 ("NO ECONOMICALLY MEANINGFUL EDGE", "v-noedge"), ("INCONCLUSIVE", "v-inconclusive"),
                 ("INCOMPLETE", "v-incomplete")]
VERDICT_ICON = {"v-effect": '<path d="M5 12.5l4 4 10-10"/>', "v-positive": '<path d="M12 19V5M6 11l6-6 6 6"/>',
                "v-noedge": '<path d="M5 12h14"/>', "v-inconclusive": '<path d="M9.5 9a2.5 2.5 0 1 1 3.5 2.3c-.8.4-1 1-1 1.7"/><path d="M12 17h.01"/>',
                "v-incomplete": '<circle cx="12" cy="12" r="7" stroke-dasharray="3 3"/>', "v-neutral": '<circle cx="12" cy="12" r="3"/>'}


def verdict_chip(v: str | None) -> str:
    v = v or "NOT SCORED"
    cls = next((c for k, c in VERDICT_CLASS if str(v).upper().startswith(k)), "v-neutral")
    ic = (f'<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.4" '
          f'stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">{VERDICT_ICON[cls]}</svg>')
    return f'<span class="v-chip {cls}">{ic}{esc(v)}</span>'


def arm_color(arm: str, extra: list[str] | None = None) -> str:
    if arm in ARM_COLOR:
        return ARM_COLOR[arm]
    pool = extra if extra is not None else EXTRA_COLORS
    i = ARM_ORDER.index(arm) if arm in ARM_ORDER else len(ARM_ORDER)
    return pool[i % len(pool)]


def sw(color: str, line: bool = False) -> str:
    return f'<i class="sw{" line" if line else ""}" style="background:{esc(color)}"></i>'


# ----------------------------------------------------------------------------------------------- timeline visuals


def viz_notice(m: WF0) -> str:
    n = m.notice
    # session strip: S-3 .. N plus one session either side (weekdays; the fixture window has no holidays)
    s3 = date.fromisoformat(m.event["runup_s_minus_3"])
    days, d = [], s3 - timedelta(days=1)
    while d <= m.n_date + timedelta(days=1):
        if d.weekday() < 5:
            days.append(d)
        d += timedelta(days=1)
    bw, gap, x0 = 66, 12, 8
    parts = ['<svg class="vz" viewBox="0 0 600 132" role="img" aria-label="Session calendar: S minus 3, decision '
             'session S and reaction session N">']
    xs = {}
    for i, dd in enumerate(days):
        x = x0 + i * (bw + gap)
        xs[dd] = x
        role = "S−3" if dd == s3 else "S" if dd == m.s_date else "N" if dd == m.n_date else ""
        hl = role != ""
        parts.append(f'<rect x="{x}" y="40" width="{bw}" height="44" rx="8" fill="{"#1d2433" if hl else "#141a25"}" '
                     f'stroke="{"rgba(143,163,255,.55)" if role in ("S", "N") else "rgba(255,255,255,.10)"}"/>')
        parts.append(f'<text x="{x + bw / 2}" y="58" text-anchor="middle" class="t-muted" font-size="10.5">'
                     f'{esc(dd.strftime("%a"))}</text>')
        parts.append(f'<text x="{x + bw / 2}" y="75" text-anchor="middle" class="t-strong" font-size="13">'
                     f'{esc(dd.strftime("%b"))} {dd.day}</text>')
        if role:
            parts.append(f'<text x="{x + bw / 2}" y="104" text-anchor="middle" '
                         f'class="{"t-accent" if role in ("S", "N") else "t-strong"} t-mono" font-size="12.5">{role}</text>')
    xs_s, xs_n = xs[m.s_date], xs[m.n_date]
    rx = xs_s + bw + gap / 2
    parts.append(f'<line x1="{rx}" y1="30" x2="{rx}" y2="92" stroke="#f0c36a" stroke-width="2"/>')
    parts.append(f'<text x="{rx}" y="22" text-anchor="middle" class="t-warm" font-size="11.5">release after the close</text>')
    parts.append(f'<path d="M{xs[s3] + bw / 2} 118 H{xs_s + bw / 2}" stroke="#8f98a8" stroke-width="2" '
                 f'stroke-linecap="round"/><text x="{(xs[s3] + xs_s) / 2 + bw / 2}" y="128" text-anchor="middle" '
                 f'class="t-muted" font-size="10.5">run-up window</text>')
    parts.append(f'<path d="M{xs_s + bw / 2} 118 H{xs_n + bw / 2}" stroke="#8fa3ff" stroke-width="2" '
                 f'stroke-linecap="round"/>')
    parts.append("</svg>")
    return (f'<div class="doc"><div class="doc-h"><span>SYNTHETIC NOTICE · {esc(n["notice_id"])}</span>'
            f'<span>{esc(n["issuer"])}</span></div><blockquote>“{esc(n["text"])}”</blockquote>'
            f'<span class="stamp">available_at {esc(day(n["available_at"]))} · {esc(hhmm(n["available_at"]))} ET</span></div>'
            f'<div style="margin-top:14px">{"".join(parts)}</div>'
            f'<div class="kvs"><div class="kv"><div class="k">Release class</div><div class="v">{esc(m.event["planned_class"])}</div>'
            f'<div class="s">after the close</div></div><div class="kv"><div class="k">Decision session S</div>'
            f'<div class="v">{esc(day(m.s_date, True))}</div><div class="s">last close before release</div></div>'
            f'<div class="kv ok"><div class="k">Timing class</div><div class="v">{esc(m.event["timing_class"])}</div>'
            f'<div class="s">dated issuer notice</div></div></div>')


def viz_research(m: WF0) -> str:
    # 09:30 -> 16:00 session axis; research window t_r -> t0 - 5 min
    t_r, t_f, t0 = et(m.t["t_r"]), et(m.t["t_f"]), et(m.t["t0"])
    open_, close = t_r.replace(hour=9, minute=30), t_r.replace(hour=16, minute=0)
    span = (close - open_).total_seconds()
    x0, x1 = 30, 570

    def X(d: datetime) -> float:
        return x0 + (x1 - x0) * (d - open_).total_seconds() / span

    dl = t0 - timedelta(minutes=5)
    p = ['<svg class="vz" viewBox="0 0 600 150" role="img" aria-label="Research window on the decision session">',
         f'<rect x="{x0}" y="62" width="{x1 - x0}" height="16" rx="4" fill="#1a2030"/>',
         f'<rect x="{X(t_r):.1f}" y="62" width="{X(dl) - X(t_r):.1f}" height="16" rx="4" fill="rgba(143,163,255,.35)"/>',
         f'<line x1="{X(t_r):.1f}" y1="40" x2="{X(t_r):.1f}" y2="96" stroke="#8fa3ff" stroke-width="2"/>',
         f'<text x="{X(t_r):.1f}" y="30" class="t-accent t-mono" font-size="12">t_r {t_r:%H:%M}</text>',
         f'<text x="{X(t_r):.1f}" y="114" class="t-muted" font-size="11">as-of cutoff = {t_r:%H:%M}</text>',
         f'<text x="{(X(t_r) + X(dl)) / 2:.1f}" y="55" text-anchor="middle" class="t-strong" font-size="12">research window</text>',
         f'<line x1="{X(dl):.1f}" y1="56" x2="{X(dl):.1f}" y2="96" stroke="#f0c36a" stroke-width="2"/>',
         f'<text x="{X(dl):.1f}" y="114" text-anchor="end" class="t-warm t-mono" font-size="11.5">must finish {dl:%H:%M}</text>',
         f'<text x="{X(dl):.1f}" y="130" text-anchor="end" class="t-muted" font-size="10.5">t0 − 5 min, else RESEARCH_LATE</text>',
         f'<line x1="{X(t0):.1f}" y1="40" x2="{X(t0):.1f}" y2="80" stroke="#e9edf4" stroke-width="2"/>',
         f'<text x="{X(t0):.1f}" y="30" text-anchor="end" class="t-strong t-mono" font-size="12">t0 {t0:%H:%M}</text>',
         f'<text x="{x0}" y="146" class="t-muted t-mono" font-size="10">09:30 open</text>',
         f'<text x="{x1}" y="146" text-anchor="end" class="t-muted t-mono" font-size="10">16:00 close</text>',
         "</svg>"]
    status = m.snap.get("research_status", "")
    res = m.arm("RESEARCH")
    nf = "NO_FEATURE_SUPPORT" in res["flags"]
    return ("".join(p) +
            f'<div class="kvs"><div class="kv ok"><div class="k">Research status</div><div class="v">{esc(status)}</div>'
            f'<div class="s">finished before the deadline</div></div><div class="kv"><div class="k">Research cost</div>'
            f'<div class="v">{esc(usd(m.research_cost))}</div><div class="s">billed outside NAV</div></div>'
            f'<div class="kv"><div class="k">Research features</div><div class="v">{"unsupported" if nf else "supported"}</div>'
            f'<div class="s">{"NO_FEATURE_SUPPORT → vetoes only" if nf else "adjusts V"}</div></div></div>'
            f'<div class="lock">{icon("lock", 22, "#8fa3ff")}<div>The as-of view has no method that returns data after its '
            f'cutoff, and the storage layer re-checks every query bound. Language models write evidence and forecasts; '
            f'only deterministic code moves simulated money.</div></div>')


def viz_forecast(m: WF0) -> str:
    rows = [("AGENT", "Agent forecast", "#8fa3ff"), ("HIST_BASELINE", "Historical baseline", "#8f98a8")]
    lo, hi = Decimal(0), Decimal("0.12")
    x0, x1 = 150, 580

    def X(v: Decimal) -> float:
        return float(x0 + (x1 - x0) * (v - lo) / (hi - lo))

    p = ['<svg class="vz" viewBox="0 0 600 232" role="img" aria-label="Move forecast quantiles versus implied move">']
    for i in range(0, 13, 2):
        v = Decimal(i) / 100
        p.append(f'<line class="grid" x1="{X(v):.1f}" y1="28" x2="{X(v):.1f}" y2="186"/>')
        p.append(f'<text x="{X(v):.1f}" y="204" text-anchor="middle" class="t-muted t-mono" font-size="10.5">{i}%</text>')
    for k, (src, name, col) in enumerate(rows):
        f = m.fc.get(src)
        if not f:
            continue
        qd = {kk: dec(vv) for kk, vv in f["quantiles"].items()}
        y = 70 + k * 74
        tip = (f"{name}: p10 {pct(qd['0.10'], 1, scale100=True)} · p25 {pct(qd['0.25'], 1, scale100=True)} · "
               f"p50 {pct(qd['0.50'], 1, scale100=True)} · p75 {pct(qd['0.75'], 1, scale100=True)} · "
               f"p90 {pct(qd['0.90'], 1, scale100=True)}")
        p.append(f'<g data-tip="{esc(tip)}" tabindex="0">')
        p.append(f'<rect class="hit" x="{x0 - 6}" y="{y - 22}" width="{x1 - x0 + 12}" height="44"/>')
        p.append(f'<text x="8" y="{y + 4}" class="t-strong" font-size="12.5">{esc(name)}</text>')
        p.append(f'<line x1="{X(qd["0.10"]):.1f}" y1="{y}" x2="{X(qd["0.90"]):.1f}" y2="{y}" stroke="{col}" '
                 f'stroke-width="2" stroke-linecap="round"/>')
        p.append(f'<rect x="{X(qd["0.25"]):.1f}" y="{y - 7}" width="{X(qd["0.75"]) - X(qd["0.25"]):.1f}" height="14" '
                 f'rx="4" fill="{col}" opacity=".55"/>')
        p.append(f'<circle cx="{X(qd["0.50"]):.1f}" cy="{y}" r="6" fill="{col}" stroke="#121722" stroke-width="2"/>')
        p.append(f'<text x="{X(qd["0.50"]):.1f}" y="{y - 14}" text-anchor="middle" class="t-strong t-mono" '
                 f'font-size="11.5">p50 {pct(qd["0.50"], 1, scale100=True)}</text>')
        p.append("</g>")
    xi = X(m.im_f)
    p.append(f'<line x1="{xi:.1f}" y1="22" x2="{xi:.1f}" y2="186" stroke="#f0c36a" stroke-width="2"/>')
    p.append(f'<text x="{xi + 6:.1f}" y="30" class="t-warm t-mono" font-size="11.5">implied IM_f {pct(m.im_f, 2, scale100=True)}</text>')
    p.append(f'<text x="{x0}" y="226" class="t-muted" font-size="10.5">bars: 25–75% · whiskers: 10–90% · next-session '
             f'absolute move</text></svg>')
    b = m.bench
    return ("".join(p) +
            f'<div class="kvs"><div class="kv"><div class="k">Benchmark call K={esc(m.bcall["strike"])}</div>'
            f'<div class="v">{px(b["call"]["bid"])} / {px(b["call"]["ask"])}</div><div class="s">bid / ask, 15:30</div></div>'
            f'<div class="kv"><div class="k">Benchmark put K={esc(m.bput["strike"])}</div>'
            f'<div class="v">{px(b["put"]["bid"])} / {px(b["put"]["ask"])}</div><div class="s">bid / ask, 15:30</div></div>'
            f'<div class="kv"><div class="k">Implied move</div><div class="v">{pct(m.im_f, 2, scale100=True)}</div>'
            f'<div class="s">mid {px(b["mid"], 3)} ÷ spot {px(m.spot.get(m.t["t_f"]))}</div></div></div>'
            f'<div class="lock">{icon("lock", 22, "#8fa3ff")}<div>The realized move is sealed in the outcome store until '
            f'{esc(hhmm(m.label["m_available_at"]))} ET on {esc(day(m.n_date, True))}.</div></div>')


def viz_snapshot(m: WF0) -> str:
    f0 = m.entry[0]
    rows = [("Call", m.call, f0["call"]), ("Put", m.put, f0["put"])]
    body = "".join(
        f'<tr><td>{esc(n)}</td><td class="m">{esc(lg["strike"])}</td><td class="m">{esc(lg["expiration"])}</td>'
        f'<td class="r m">{px(q["bid"])}</td><td class="r m">{px(q["ask"])}</td><td class="r m">{esc(q["ask_size"])}</td></tr>'
        for n, lg, q in rows)
    body += (f'<tr class="hl"><td><b>Straddle</b></td><td class="m">{esc(m.call["strike"])}</td>'
             f'<td class="m">{esc(m.call["expiration"])}</td><td class="r m"><b>{px(m.b0)}</b></td>'
             f'<td class="r m"><b>{px(m.a0)}</b></td><td class="r m">{esc(f0["ask_size"])}</td></tr>')
    sid = m.snap["snapshot_id"]
    return (f'<div class="tw"><table class="tbl"><thead><tr><th>Leg</th><th>Strike</th><th>Expiry</th><th class="r">Bid</th>'
            f'<th class="r">Ask</th><th class="r">Size</th></tr></thead><tbody>{body}</tbody></table></div>'
            f'<div class="kvs"><div class="kv"><div class="k">Package mid P0</div><div class="v">{px(m.p0, 3)}</div>'
            f'<div class="s">(bid + ask) ÷ 2</div></div><div class="kv ok"><div class="k">Spread / mid</div>'
            f'<div class="v">{pct(m.s0, 2, scale100=True)}</div><div class="s">funded gate ≤ 8%</div></div>'
            f'<div class="kv"><div class="k">Spot</div><div class="v">{px(m.spot_t0)}</div><div class="s">mid at t0</div></div>'
            f'<div class="kv"><div class="k">Implied move IM0</div><div class="v">{pct(m.im0, 2, scale100=True)}</div>'
            f'<div class="s">P0 ÷ spot</div></div><div class="kv"><div class="k">Historical mean move</div>'
            f'<div class="v">{pct(m.hist, 1, scale100=True)}</div><div class="s">resolved before t0</div></div>'
            f'<div class="kv"><div class="k">Ratio ρ</div><div class="v">{px(m.ratio, 2)}</div>'
            f'<div class="s">historical ÷ implied</div></div></div>'
            f'<div class="lock">{icon("seal", 22, "#8fa3ff")}<div>Snapshot <span class="mono">{esc(sid[:8])}…{esc(sid[-4:])}</span> '
            f'is frozen and hashed at {esc(hhmm(m.t["t0"]))} ET. Schedule refresh at {esc(hhmm(m.t["schedule_refresh"]))}: '
            f'{"revised" if m.plan.get("schedule_revised") else "no revision"}.</div></div>')


def viz_limits(m: WF0) -> str:
    arms = [m.arm(a) for a in ("PRICE_ONLY", "CHALLENGER", "RESEARCH", "ALWAYS_BUY")]
    lo, hi = Decimal("8.12"), Decimal("8.68")
    y0, y1 = 222, 26

    def Y(v: Decimal) -> float:
        return float(y0 + (y1 - y0) * (v - lo) / (hi - lo))

    p = ['<svg class="vz" viewBox="0 0 600 250" role="img" aria-label="Forecast value V and limit L per arm">']
    ya = Y(m.a0)
    p.append(f'<line x1="20" y1="{ya:.1f}" x2="590" y2="{ya:.1f}" stroke="#e9edf4" stroke-width="1.5" opacity=".7"/>')
    p.append(f'<text x="22" y="{ya - 7:.1f}" class="t-strong t-mono" font-size="11.5">ask A0 {px(m.a0)}</text>')
    for i, a in enumerate(arms):
        cx = 150 + i * 118
        col = ARM_COLOR[a["arm"]]
        tip = f"{a['arm']}: V {px(a['v'])} → L {px(a['limit'])} · q {a['q']}" if a["v"] else \
            f"{a['arm']}: L = A0 × 1.02 → {px(a['limit'])} · q {a['q']}"
        p.append(f'<g data-tip="{esc(tip)}" tabindex="0"><rect class="hit" x="{cx - 50}" y="20" width="100" height="215"/>')
        yl = Y(a["limit"])
        if a["v"] is not None:
            yv = Y(a["v"])
            p.append(f'<line x1="{cx}" y1="{yv + 7:.1f}" x2="{cx}" y2="{yl - 9:.1f}" stroke="{col}" stroke-width="2"/>')
            p.append(f'<path d="M{cx - 5} {yl - 14:.1f} L{cx} {yl - 7:.1f} L{cx + 5} {yl - 14:.1f}" fill="none" '
                     f'stroke="{col}" stroke-width="2" stroke-linecap="round"/>')
            p.append(f'<circle cx="{cx}" cy="{yv:.1f}" r="6" fill="#121722" stroke="{col}" stroke-width="2.5"/>')
            p.append(f'<text x="{cx + 12}" y="{yv + 4:.1f}" class="t-mono" font-size="11.5">V {px(a["v"])}</text>')
        else:
            p.append(f'<line x1="{cx}" y1="{ya:.1f}" x2="{cx}" y2="{yl + 9:.1f}" stroke="{col}" stroke-width="2" '
                     f'stroke-dasharray="3 3"/>')
            p.append(f'<text x="{cx + 12}" y="{(ya + yl) / 2 + 4:.1f}" class="t-muted" font-size="10.5">× 1.02</text>')
        p.append(f'<circle cx="{cx}" cy="{yl:.1f}" r="6" fill="{col}" stroke="#121722" stroke-width="2"/>')
        p.append(f'<text x="{cx + 12}" y="{yl + 4:.1f}" class="t-strong t-mono" font-size="11.5">L {px(a["limit"])}</text>')
        p.append(f'<text x="{cx}" y="244" text-anchor="middle" class="t-strong" font-size="11.5">'
                 f'{esc(ARM_LABEL[a["arm"]])}</text></g>')
    p.append("</svg>")
    rows = "".join(
        f'<tr><td>{sw(ARM_COLOR[a["arm"]])}{esc(ARM_LABEL[a["arm"]])}</td><td class="r m">{px(a["v"]) if a["v"] else "–"}</td>'
        f'<td class="r m">{px(a["limit"])}</td><td class="r m">{a["q"]}</td>'
        f'<td class="r m">{money(a["reserved_cents"])}</td></tr>' for a in arms)
    return ("".join(p) +
            f'<div class="tw" style="margin-top:8px"><table class="tbl"><thead><tr><th>Arm</th><th class="r">V</th>'
            f'<th class="r">L</th><th class="r">q</th><th class="r">Reserved</th></tr></thead><tbody>{rows}</tbody></table></div>'
            f'<p class="note">L = ⌊V − (2 × {usd(m.fee_pkg)} + H) ÷ 100⌋ with H = max($5, 3% × 100 × P0) = '
            f'{usd(m.hurdle, 3)}, so (2 × {px(m.fee_pkg)} + {px(m.hurdle, 3)}) ÷ 100 = {m.deduct.normalize()} per share '
            f'is subtracted. Cash never trades. A0 above L is flagged '
            f'ASK_ABOVE_LIMIT_AT_T0; the order still rests.</p>')


def viz_ladder(m: WF0, upto: int) -> str:
    """Package ask per frame against each arm's limit; upto = number of post-t0 frames revealed."""
    frames = m.entry
    lo, hi = Decimal("8.14"), Decimal("8.58")
    y0, y1 = 214, 40
    cols = [200 + i * 116 for i in range(len(frames))]

    def Y(v: Decimal) -> float:
        return float(y0 + (y1 - y0) * (v - lo) / (hi - lo))

    dl = ts(m.deadline)
    p = ['<svg class="vz" viewBox="0 0 600 262" role="img" aria-label="Package ask per minute frame against limits">']
    win_l = (cols[0] + cols[1]) / 2
    win_r = (cols[2] + cols[3]) / 2 if len(cols) > 3 else 590
    p.append(f'<rect x="{win_l}" y="28" width="{win_r - win_l}" height="196" rx="8" fill="rgba(143,163,255,.07)" '
             f'stroke="rgba(143,163,255,.28)"/>')
    p.append(f'<text x="{(win_l + win_r) / 2}" y="20" text-anchor="middle" class="t-accent" font-size="11">order window '
             f'(t0, t0 + 120 s]</text>')
    if len(cols) > 3:
        p.append(f'<rect x="{win_r + 4}" y="28" width="{596 - win_r - 4}" height="196" rx="8" fill="rgba(255,255,255,.025)"/>')
        p.append(f'<text x="{(win_r + 596) / 2}" y="20" text-anchor="middle" class="t-muted" font-size="11">outside window</text>')
    lines = [("ALWAYS_BUY", m.arm("ALWAYS_BUY")["limit"], "Always-buy"),
             ("CHALLENGER", m.arm("CHALLENGER")["limit"], "Challenger · Research"),
             ("PRICE_ONLY", m.arm("PRICE_ONLY")["limit"], "Price-only")]
    for arm, lim, name in lines:
        y = Y(lim)
        p.append(f'<line x1="14" y1="{y:.1f}" x2="596" y2="{y:.1f}" stroke="{ARM_COLOR[arm]}" stroke-width="2" opacity=".9"/>')
        p.append(f'<text x="14" y="{y - 6:.1f}" class="t-mono" font-size="10.5">L {px(lim)}</text>'
                 f'<text x="14" y="{y + 14:.1f}" class="t-muted" font-size="10">{esc(name)}</text>')
    pts = []
    for i, f in enumerate(frames):
        if i > upto:
            break
        pts.append((cols[i], Y(f["A"])))
    if len(pts) > 1:
        dpath = " ".join(f"{'M' if k == 0 else 'L'}{x:.1f} {y:.1f}" for k, (x, y) in enumerate(pts))
        p.append(f'<path d="{dpath}" fill="none" stroke="#b9c1cf" stroke-width="2" stroke-linejoin="round"/>')
    fills = {}
    for a in m.arms:
        if a["fill"]:
            fills.setdefault(a["fill"]["ts"], []).append(a)
    for i, f in enumerate(frames):
        x = cols[i]
        p.append(f'<text x="{x}" y="244" text-anchor="middle" class="t-strong t-mono" font-size="12">{esc(hhmm(f["frame"]))}</text>')
        sub = "t0 snapshot" if i == 0 else f'ask size {f["call"]["ask_size"]}/{f["put"]["ask_size"]}'
        p.append(f'<text x="{x}" y="258" text-anchor="middle" class="t-muted" font-size="10">{esc(sub)}</text>')
        if i > upto:
            continue
        y = Y(f["A"])
        outside = ts(f["frame"]) > dl
        tip = f"{hhmm(f['frame'])} package ask {px(f['A'])} (call {px(f['call']['ask'])} + put {px(f['put']['ask'])})"
        if i == 0:
            p.append(f'<g data-tip="{esc(tip)}"><circle cx="{x}" cy="{y:.1f}" r="7" fill="#121722" stroke="#e9edf4" stroke-width="2"/></g>')
        elif outside:
            p.append(f'<g data-tip="{esc(tip + " · outside the window: never counts")}"><circle cx="{x}" cy="{y:.1f}" r="7" fill="#121722" '
                     f'stroke="#8f98a8" stroke-width="2" stroke-dasharray="2 2"/>'
                     f'<path d="M{x - 4} {y - 4:.1f} l8 8 M{x + 4} {y - 4:.1f} l-8 8" stroke="#ec835a" stroke-width="2"/></g>')
        else:
            p.append(f'<g data-tip="{esc(tip)}"><circle cx="{x}" cy="{y:.1f}" r="7" fill="#e9edf4" stroke="#121722" stroke-width="2"/></g>')
        last = i == len(frames) - 1
        p.append(f'<text x="{x - 12 if last else x + 12}" y="{y - 10:.1f}" text-anchor="{"end" if last else "start"}" '
                 f'class="t-strong t-mono" font-size="12">A {px(f["A"])}</text>')
        for k, a in enumerate(fills.get(f["frame"], [])):
            p.append(f'<circle cx="{x}" cy="{y:.1f}" r="{12 + 5 * k}" fill="none" stroke="{ARM_COLOR[a["arm"]]}" stroke-width="2"/>')
    p.append("</svg>")
    chips = []
    cut = ts(frames[min(upto, len(frames) - 1)]["frame"])
    for a in m.arms:
        if a["arm"] == "CASH":
            continue
        if a["fill"] and ts(a["fill"]["ts"]) <= cut:
            c = f'<span class="chip fill">filled {a["fill"]["quantity"]} @ {px(a["fill"]["price"])}</span>'
        elif cut >= dl and not a["fill"]:
            c = f'<span class="chip exp">{esc(a["reason"])}</span>'
        else:
            c = '<span class="chip rest">resting · ask &gt; L</span>'
        chips.append(f'<tr><td>{sw(ARM_COLOR[a["arm"]])}{esc(ARM_LABEL[a["arm"]])}</td><td class="r m">L {px(a["limit"])}</td>'
                     f'<td class="r">{c}</td></tr>')
    return "".join(p) + f'<div class="tw" style="margin-top:6px"><table class="tbl"><tbody>{"".join(chips)}</tbody></table></div>'


def viz_release(m: WF0) -> str:
    rows = []
    for a in m.arms:
        if a["fill"]:
            cost = -a["fill"]["cash_delta_cents"]
            rows.append(f'<tr><td>{sw(ARM_COLOR[a["arm"]])}{esc(ARM_LABEL[a["arm"]])}</td><td class="r m">'
                        f'{a["fill"]["quantity"]} @ {px(a["fill"]["price"])}</td><td class="r m">{money(cost)}</td>'
                        f'<td class="r"><span class="chip fill">holding</span></td></tr>')
        else:
            rows.append(f'<tr><td>{sw(ARM_COLOR[a["arm"]])}{esc(ARM_LABEL[a["arm"]])}</td><td class="r m">–</td>'
                        f'<td class="r m">–</td><td class="r"><span class="chip">{esc(a["reason"])}</span></td></tr>')
    r = m.actual
    held = sum(a["fill"]["quantity"] for a in m.arms if a["fill"])
    svg = ('<svg class="vz" viewBox="0 0 600 120" role="img" aria-label="The release goes only to the outcome store">'
           '<rect x="10" y="14" width="250" height="92" rx="12" fill="#141a25" stroke="rgba(255,255,255,.12)"/>'
           '<text x="30" y="44" class="t-strong" font-size="13">Decision side</text>'
           f'<text x="30" y="66" class="t-muted" font-size="11.5">holds {held} packages overnight</text>'
           '<text x="30" y="86" class="t-muted" font-size="11.5">sees the planned release only</text>'
           '<line x1="300" y1="8" x2="300" y2="112" stroke="#8fa3ff" stroke-width="2" stroke-dasharray="5 5"/>'
           '<rect x="340" y="14" width="250" height="92" rx="12" fill="rgba(143,163,255,.08)" stroke="rgba(143,163,255,.4)"/>'
           '<text x="360" y="44" class="t-strong" font-size="13">Outcome store</text>'
           f'<text x="360" y="66" class="t-mono" font-size="11.5">R = {esc(hhmm(r["actual_r"]))} ET ({esc(r["actual_class"])})</text>'
           '<text x="360" y="86" class="t-muted" font-size="11.5">evaluator-only access</text></svg>')
    return (svg + f'<div class="tw" style="margin-top:12px"><table class="tbl"><thead><tr><th>Account</th><th class="r">Position</th>'
            f'<th class="r">Entry cost</th><th class="r">State</th></tr></thead><tbody>{"".join(rows)}</tbody></table></div>'
            f'<p class="note">Entry cost = 100 × price × quantity + {usd(m.fee_pkg)} per package. Exit quotes, reaction prices '
            f'and the realized move are written only to the outcome store.</p>')


def viz_exit(m: WF0) -> str:
    cards = []
    ch = m.arm("CHALLENGER")
    for i, f in enumerate(m.exits):
        ex = ch["exits"][i] if i < len(ch["exits"]) else None
        sold = ex["quantity"] if ex else 0
        boxes = "".join(
            f'<rect x="{18 + k * 34}" y="14" width="28" height="28" rx="6" '
            f'fill="{"#199e70" if k < sold else "#1d2433"}" stroke="#121722" stroke-width="2"/>' for k in range(ch["q"]))
        cards.append(
            f'<div class="kv" style="padding:16px"><div class="k">Frame ending {esc(hhmm(f["frame"]))} ET · {esc(day(m.n_date, True))}</div>'
            f'<div class="v" style="font-size:22px">B {px(f["B"])}</div>'
            f'<div class="s">call bid {px(f["call"]["bid"])} × {f["call"]["bid_size"]} · put bid {px(f["put"]["bid"])} × '
            f'{f["put"]["bid_size"]}</div><svg class="vz" viewBox="0 0 160 56" style="margin-top:6px;max-width:200px">{boxes}</svg>'
            f'<div class="s">sells <b>{sold}</b> of {ch["q"]} · {money(ex["cash_delta_cents"], True) if ex else "–"} after fees</div></div>')
    lab = m.label
    return (f'<div class="grid g2" style="gap:12px">{"".join(cards)}</div>'
            f'<div class="kvs"><div class="kv"><div class="k">Exit rule</div><div class="v">u = {esc(hhmm(m.t["u"]))}</div>'
            f'<div class="s">first frame strictly after, at the bid</div></div><div class="kv"><div class="k">Size limit</div>'
            f'<div class="v">min(bid sizes)</div><div class="s">remainder next frame</div></div>'
            f'<div class="kv"><div class="k">Label y = B ÷ P0</div><div class="v">{px(lab["y"], 3)}</div>'
            f'<div class="s">{px(lab["b_exit"])} ÷ {px(lab["p0"], 3)}</div></div></div>'
            f'<p class="note">Same two frames for every holder: always-buy, challenger and research each sell 3 + 1. '
            f'No midpoint fills, no price improvement.</p>')


def viz_journal(m: WF0) -> str:
    a = m.arm("CHALLENGER")
    rows = []
    for j in a["journal"]:
        t = "open" if j["kind"] == "OPEN_ACCOUNT" else hhmm(j["ts"])
        dt_ = et(j["ts"]).date()
        dlab = "" if j["kind"] == "OPEN_ACCOUNT" else ("S" if dt_ == m.s_date else "N")
        detail = ""
        if j["price"]:
            detail = f'{j["quantity"]} @ {px(j["price"])}' + (f' · fee {money(j["fee_cents"])}' if j["fee_cents"] else "")
        elif j["kind"] in ("RESERVE", "EXIT_RESERVE"):
            detail = f'{j["quantity"]} packages'
        rows.append(
            f'<tr class="{"hl" if "FILL" in j["kind"] else ""}"><td class="m nw">{esc(dlab)} {esc(t)}</td>'
            f'<td class="m">{esc(j["kind"])}<span class="dt">{esc(detail)}</span></td>'
            f'<td class="r m nw">{money(j["cash_delta_cents"], True) if j["cash_delta_cents"] else "0"}</td>'
            f'<td class="r m nw">{money(j["reserved_after"])}</td><td class="r m nw"><b>{money(j["cash_after"])}</b></td></tr>')
    return (f'<div class="tw"><table class="tbl jr"><thead><tr><th>When</th><th>Line</th><th class="r">Cash Δ</th>'
            f'<th class="r">Reserved</th><th class="r">Cash after</th></tr></thead>'
            f'<tbody>{"".join(rows)}</tbody></table></div>'
            f'<div class="kvs"><div class="kv"><div class="k">Starting equity C0</div><div class="v">{money(m.c0)}</div></div>'
            f'<div class="kv"><div class="k">Realized P&amp;L</div><div class="v">{money(a["pnl_cents"], True)}</div></div>'
            f'<div class="kv ok"><div class="k">C0 + P&amp;L = cash</div><div class="v">{money(a["final_cash"])}</div></div></div>'
            f'<p class="note">Challenger account, signed integer cents. Reservations hold cash for working orders and are '
            f'released at fill time; balances are a fold of these lines.</p>')


def roi_bars(items: list[tuple[str, str, Decimal | None, str]], width: int = 600) -> str:
    """Horizontal bars from one zero baseline. items: (label, color, value_pct, note)."""
    vals = [v for _, _, v, _ in items if v is not None]
    vmax = max([abs(v) for v in vals] + [Decimal("0.01")])
    neg = any(v < 0 for v in vals)
    lab_w = 150
    txt_w = 16 + 7.0 * max([len(pct(v, 4, signed=True) + (f"  {n}" if n else "")) for _, _, v, n in items] + [8])
    x_zero = lab_w + (width - lab_w) / 2 if neg else lab_w + 6
    span = (width - lab_w) / 2 - txt_w if neg else (width - lab_w - 6 - txt_w)
    rh = 34
    h = 16 + rh * len(items)
    p = [f'<svg class="vz" viewBox="0 0 {width} {h}" role="img" aria-label="Return on starting equity per account">']
    p.append(f'<line class="axis" x1="{x_zero:.1f}" y1="6" x2="{x_zero:.1f}" y2="{h - 6}"/>')
    for i, (lab, col, v, note) in enumerate(items):
        y = 12 + i * rh
        p.append(f'<g data-tip="{esc(lab + ": " + (pct(v, 4, signed=True) if v is not None else "n/a") + (" · " + note if note else ""))}" tabindex="0">')
        p.append(f'<rect class="hit" x="0" y="{y - 4}" width="{width}" height="{rh}"/>')
        p.append(f'<text x="0" y="{y + 15}" class="t-strong" font-size="12.5">{esc(lab)}</text>')
        if v is None:
            p.append(f'<text x="{x_zero + 8:.1f}" y="{y + 15}" class="t-muted" font-size="11.5">n/a</text></g>')
            continue
        w = float(abs(v) / vmax) * span
        if v == 0:
            p.append(f'<rect x="{x_zero - 1:.1f}" y="{y + 3}" width="3" height="18" rx="1.5" fill="{col}"/>')
            tx, anchor = x_zero + 10, "start"
        elif v > 0:
            p.append(f'<path d="M{x_zero:.1f} {y + 3} h{w - 4:.1f} a4 4 0 0 1 4 4 v10 a4 4 0 0 1 -4 4 h{-(w - 4):.1f} z" fill="{col}"/>')
            tx, anchor = x_zero + w + 8, "start"
        else:
            p.append(f'<path d="M{x_zero:.1f} {y + 3} h{-(w - 4):.1f} a4 4 0 0 0 -4 4 v10 a4 4 0 0 0 4 4 h{w - 4:.1f} z" fill="{col}"/>')
            tx, anchor = x_zero - w - 8, "end"
        txt = pct(v, 4, signed=True) + (f"  {note}" if note else "")
        p.append(f'<text x="{tx:.1f}" y="{y + 16}" text-anchor="{anchor}" class="t-mono" font-size="11.5">{esc(txt)}</text></g>')
    p.append("</svg>")
    return "".join(p)


def viz_roi(m: WF0) -> str:
    items = []
    for a in m.arms:
        note = ""
        if a["arm"] == "RESEARCH" and a["eroi"] != a["troi"]:
            note = f"economic {pct(a['eroi'], 4, signed=True)}"
        elif a["reason"] in ("LIMIT_EXPIRED", "CASH_ACCOUNT"):
            note = a["reason"]
        items.append((ARM_LABEL[a["arm"]], ARM_COLOR[a["arm"]], a["troi"], note))
    lab = m.label
    move = dec(lab["m"])
    wa, wb = dec(m.exp["wis"]["AGENT"]), dec(m.exp["wis"]["HIST_BASELINE"])
    return (roi_bars(items) +
            f'<div class="kvs"><div class="kv"><div class="k">Realized move m</div><div class="v">{pct(move, 1, scale100=True)}</div>'
            f'<div class="s">vs implied {pct(m.im_f, 2, scale100=True)}</div></div><div class="kv"><div class="k">WIS agent / baseline</div>'
            f'<div class="v">{px(wa, 4)} / {px(wb, 5)}</div><div class="s">lower is better · 1 event</div></div>'
            f'<div class="kv"><div class="k">Challenger − price-only</div><div class="v">{pp(m.exp["incremental_roi_pp"]["CHALLENGER_minus_PRICE_ONLY"])}</div>'
            f'<div class="s">incremental ROI</div></div></div>'
            f'<div class="lock" style="justify-content:space-between;flex-wrap:wrap">{verdict_chip("INCONCLUSIVE")}'
            f'<div style="flex:1 1 260px">Rule 2 of the rubric: fewer than 5 closed positions. One synthetic event proves '
            f'the mechanics, not an edge. <b>Fixture mechanics, not a backtest result.</b></div></div>')


def build_steps(m: WF0) -> list[dict]:
    ch, po, ab = m.arm("CHALLENGER"), m.arm("PRICE_ONLY"), m.arm("ALWAYS_BUY")
    f46, f47 = m.entry[1], m.entry[2]
    f48 = m.entry[3] if len(m.entry) > 3 else None
    x1, x2 = m.exits[0], m.exits[1]
    agent, base = m.fc["AGENT"]["quantiles"], m.fc["HIST_BASELINE"]["quantiles"]
    S, N = day(m.s_date), day(m.n_date)
    held = sum(a["fill"]["quantity"] for a in m.arms if a["fill"])
    holders = sum(1 for a in m.arms if a["fill"])
    steps = [
        dict(clock=hhmm(m.notice["available_at"]), date=day(m.notice["available_at"]), tag="release evidence",
             title="The issuer says when it will report",
             body=[f"Three weeks ahead, {m.issuer} announces Q3 results “after the close of normal trading” on "
                   f"{day(m.s_date)}. The notice is dated, so the desk may use it from "
                   f"{hhmm(m.notice['available_at'])} ET on {day(m.notice['available_at'], True)}.",
                   f"That fixes the release class ({m.event['planned_class']}), the decision session S = {day(m.s_date, True)} "
                   f"and the reaction session N = {day(m.n_date, True)}. Timing: {m.event['timing_class']}."],
             caption=f"A dated issuer notice fixes the release class ({m.event['planned_class']}), the decision session S "
                     f"and the reaction session N.",
             viz=viz_notice(m)),
        dict(clock=hhmm(m.t["t_r"]), date=f"{S} · session S", tag="research",
             title="Research agents start at the open",
             body=[f"At t_r = {hhmm(m.t['t_r'])} the research agents get an as-of view whose cutoff is "
                   f"{hhmm(m.t['t_r'])}: documents available by then, nothing later.",
                   f"Research must finish five minutes before the decision or the desk proceeds without it, labeled. "
                   f"Here it completes for {usd(m.research_cost)}, but no research feature has enough training support, so "
                   f"the research arm prices like the challenger and can only veto."],
             caption=f"Agents research with an as-of view cut at {hhmm(m.t['t_r'])}; they must finish before t0 − 5 min.",
             viz=viz_research(m)),
        dict(clock=hhmm(m.t["t_f"]), date=f"{S} · session S", tag="move forecast",
             title="A move forecast, against what options imply",
             body=[f"At t_f = {hhmm(m.t['t_f'])} the forecaster issues quantiles of the next-session move. The 15:30 "
                   f"benchmark straddle (K = {m.bcall['strike']}) implies {pct(m.im_f, 2, scale100=True)}.",
                   f"Agent median {pct(dec(agent['0.50']), 1, scale100=True)} (80% interval "
                   f"{pct(dec(agent['0.10']), 1, scale100=True)}–{pct(dec(agent['0.90']), 1, scale100=True)}); historical baseline "
                   f"median {pct(dec(base['0.50']), 1, scale100=True)}. Both are scored later, against an outcome neither can see."],
             caption=f"Agent median move {pct(dec(agent['0.50']), 1, scale100=True)} vs option-implied "
                     f"{pct(m.im_f, 2, scale100=True)}. The realized move stays sealed.",
             viz=viz_forecast(m)),
        dict(clock=hhmm(m.t["t0"]), date=f"{S} · t0", tag="decision snapshot",
             title="Freeze the decision snapshot",
             body=[f"At t0 = {hhmm(m.t['t0'])} the desk picks execution legs independently of the benchmark: the "
                   f"K = {m.call['strike']} call and put expiring {m.call['expiration']}. Package bid {px(m.b0)}, ask "
                   f"{px(m.a0)}, mid {px(m.p0, 3)}; the spread is {pct(m.s0, 2, scale100=True)} of mid, inside the 8% gate.",
                   f"Implied move IM0 = {pct(m.im0, 2, scale100=True)}; {m.issuer}'s mean historical move is "
                   f"{pct(m.hist, 1, scale100=True)}, so the history-to-implied ratio ρ = {px(m.ratio, 2)}. The snapshot is "
                   f"hashed; nothing in it is later than t0."],
             caption=f"Straddle {px(m.b0)} / {px(m.a0)}, spread {pct(m.s0, 2, scale100=True)} of mid, ratio ρ = "
                     f"{px(m.ratio, 2)}. Frozen and hashed at t0.",
             viz=viz_snapshot(m)),
        dict(clock=hhmm(m.t["t0"]), date=f"{S} · t0", tag="V and L per arm",
             title="Each arm turns a forecast into a limit",
             body=[f"Each pricing arm forecasts the exit value V, then subtracts fees and a required surplus to get its "
                   f"limit L: price-only {px(po['v'])} → {px(po['limit'])}, challenger and research {px(ch['v'])} → "
                   f"{px(ch['limit'])}. Always-buy ignores V: L = A0 × 1.02 = {px(ab['limit'])}.",
                   f"Quantity comes after the limit: {ch['q']} packages (about $4,000 of premium, capped at $5,000), with "
                   f"cash reserved, {money(ch['reserved_cents'])} for the challenger."],
             caption=f"Limits: price-only {px(po['limit'])}, challenger {px(ch['limit'])}, always-buy {px(ab['limit'])}. "
                     f"The ask ({px(m.a0)}) is above both forecasting limits.",
             viz=viz_limits(m)),
        dict(clock=hhmm(f46["frame"]), date=f"{S} · first frame after t0", tag="ask above limit",
             title="The next frame: ask above the limit",
             body=[f"Fills happen only on later minute frames, crossing the full spread. At {hhmm(f46['frame'])} the "
                   f"package ask is {px(f46['A'])}.",
                   f"Always-buy (L {px(ab['limit'])}) fills {ab['fill']['quantity']} at {px(f46['A'])}. Price-only and the "
                   f"challenger keep resting: their limits are below the ask."],
             caption=f"{hhmm(f46['frame'])}: ask {px(f46['A'])}. Always-buy fills; the forecasting arms keep resting.",
             viz=viz_ladder(m, 1)),
        dict(clock=hhmm(f47["frame"]), date=f"{S} · order deadline", tag="deadline-inclusive fill",
             title=f"A deadline-inclusive fill at {hhmm(f47['frame'])}",
             body=[f"Orders are valid for frames ending in (t0, t0 + 120 s]. The {hhmm(f47['frame'])} frame ends exactly at "
                   f"the deadline and counts: ask {px(f47['A'])} ≤ {px(ch['limit'])} with enough size, so the challenger and "
                   f"research fill {ch['fill']['quantity']} at {px(f47['A'])}.",
                   f"Price-only expires ({po['reason']})."
                   + (f" At {hhmm(f48['frame'])} the ask drops to {px(f48['A'])}, below its limit, but that frame is outside "
                      f"the window and never counts." if f48 else "")],
             caption=f"{hhmm(f47['frame'])} is the deadline and is eligible: the challenger fills at {px(f47['A'])}. "
                     f"Price-only expires; {hhmm(f48['frame']) if f48 else ''} is too late.",
             viz=viz_ladder(m, len(m.entry) - 1)),
        dict(clock=hhmm(m.actual["actual_r"]), date=f"{S} · after the close", tag="release",
             title="The release happens. The desk holds.",
             body=[f"{m.issuer} releases at {hhmm(m.actual['actual_r'])} ET, after the close as planned. The desk holds "
                   f"{held} straddle packages across {holders} accounts overnight.",
                   "The actual release time and every later price go only to the outcome store, which decision code can "
                   "neither configure nor import."],
             caption=f"Release at {hhmm(m.actual['actual_r'])} ET. {held} packages held overnight; the outcome goes only "
                     f"to the evaluator's store.",
             viz=viz_release(m)),
        dict(clock=f"{hhmm(x1['frame'])} / {hhmm(x2['frame'])}", date=f"{N} · session N", tag="two-frame exit",
             title="A two-frame exit the next morning",
             body=[f"The exit fires at the first frame after u = {hhmm(m.t['u'])} and sells at the bid. At "
                   f"{hhmm(x1['frame'])} the package bid is {px(x1['B'])}, but the call bid shows only "
                   f"{x1['call']['bid_size']} contracts, so {ch['exits'][0]['quantity']} packages sell.",
                   f"At {hhmm(x2['frame'])} the bid is {px(x2['B'])} and the last package sells. No midpoint fills, "
                   f"no price improvement."],
             caption=f"Sell at the bid: {ch['exits'][0]['quantity']} at {px(x1['B'])} ({hhmm(x1['frame'])}), "
                     f"{ch['exits'][1]['quantity']} at {px(x2['B'])} ({hhmm(x2['frame'])}). Bid size limits the first frame.",
             viz=viz_exit(m)),
        dict(clock=hhmm(x2["frame"]), date=f"{N} · journal", tag="journal",
             title="Every dollar is a journal line",
             body=["The challenger account's append-only journal in signed cents. Cash moves only on fills and fees; "
                   "reservations are tracked beside it; balances are a fold of the lines.",
                   f"Starting equity {money(m.c0)} plus realized P&L {money(ch['pnl_cents'], True)} equals ending cash "
                   f"{money(ch['final_cash'])}, to the cent."],
             caption=f"Seven journal lines. {money(m.c0)} + {money(ch['pnl_cents'], True)} = {money(ch['final_cash'])}, "
                     f"reconciled to the cent.",
             viz=viz_journal(m)),
        dict(clock=hhmm(m.label["m_available_at"]), date=f"{N} · evaluation after sealing", tag="ROI and verdict",
             title="ROI per account, and the verdict it earns",
             body=[f"Challenger and research {money(ch['pnl_cents'], True)} ({pct(ch['troi'], 4, signed=True)} of "
                   f"{money(m.c0)}; research {pct(m.arm('RESEARCH')['eroi'], 4, signed=True)} after its "
                   f"{usd(m.research_cost)} bill). Always-buy {money(ab['pnl_cents'], True)}. Price-only and cash: 0.",
                   "On one event the rubric says INCONCLUSIVE: fewer than five closed positions. That is the right "
                   "answer. Fixture mechanics, not a backtest result."],
             caption="ROI per account on one synthetic event. Verdict: INCONCLUSIVE (fewer than 5 closed positions).",
             viz=viz_roi(m)),
    ]
    for i, s in enumerate(steps):
        s["i"] = i
        s["rail"] = s["clock"].split(" / ")[0]
    steps[0]["rail"] = et(m.notice["available_at"]).strftime("%b ") + str(et(m.notice["available_at"]).day)
    return steps


# ----------------------------------------------------------------------------------------------- page sections


def windows_svg() -> str:
    names = ["S−3", "S−2", "S−1", "S", "N"]
    bw, gap, x0 = 140, 56, 30
    xs = [x0 + i * (bw + gap) for i in range(len(names))]

    def at(i: int, minutes_after_open: float) -> float:
        return xs[i] + bw * minutes_after_open / 390

    p = ['<svg class="vz windows" viewBox="0 18 1000 170" role="img" aria-label="Run-up and through-release windows">']
    for i, n in enumerate(names):
        p.append(f'<rect x="{xs[i]}" y="86" width="{bw}" height="30" rx="7" fill="#161c28" stroke="rgba(255,255,255,.1)"/>')
        p.append(f'<text x="{xs[i] + bw / 2}" y="106" text-anchor="middle" class="t-strong t-mono" font-size="13">{n}</text>')
        p.append(f'<text x="{xs[i] + 4}" y="132" class="t-muted t-mono" font-size="10">09:30</text>')
        p.append(f'<text x="{xs[i] + bw - 4}" y="132" text-anchor="end" class="t-muted t-mono" font-size="10">16:00</text>')
    r = xs[3] + bw + gap * 0.3
    p.append(f'<line x1="{r}" y1="28" x2="{r}" y2="182" stroke="#f0c36a" stroke-width="2"/>')
    p.append(f'<text x="{r + 8}" y="40" class="t-warm" font-size="12.5">earnings release (AMC)</text>')
    a, b = at(0, 375), at(3, 375)
    p.append(f'<path d="M{a} 70 V60 H{b} V70" fill="none" stroke="#b9c1cf" stroke-width="2"/>')
    p.append(f'<circle cx="{a}" cy="70" r="4" fill="#b9c1cf"/><circle cx="{b}" cy="70" r="4" fill="#b9c1cf"/>')
    p.append(f'<text x="{(a + b) / 2}" y="50" text-anchor="middle" class="t-strong" font-size="13">Run-up · buy S−3 15:45 → sell S '
             f'15:45 · exits before the release</text>')
    c, d = at(3, 375), at(4, 30)
    p.append(f'<path d="M{c} 142 V156 H{d} V142" fill="none" stroke="#8fa3ff" stroke-width="2"/>')
    p.append(f'<circle cx="{c}" cy="142" r="4" fill="#8fa3ff"/><circle cx="{d}" cy="142" r="4" fill="#8fa3ff"/>')
    p.append(f'<text x="{c - 14}" y="176" text-anchor="end" class="t-accent" font-size="13">Through-release · buy S 15:45 → '
             f'sell N 10:00 · holds through the release</text>')
    p.append("</svg>")
    return "".join(p)


def node(x, y, w, h, title, sub, kind="det"):
    fill = {"det": "#151b27", "llm": "rgba(143,163,255,.10)", "eval": "#151b27"}[kind]
    stroke = {"det": "rgba(255,255,255,.16)", "llm": "rgba(143,163,255,.6)", "eval": "rgba(255,255,255,.16)"}[kind]
    return (f'<g><rect x="{x}" y="{y}" width="{w}" height="{h}" rx="12" fill="{fill}" stroke="{stroke}" stroke-width="1.3"/>'
            f'<text x="{x + w / 2}" y="{y + h / 2 - 3}" text-anchor="middle" class="t-strong" font-size="14">{esc(title)}</text>'
            f'<text x="{x + w / 2}" y="{y + h / 2 + 15}" text-anchor="middle" class="t-muted" font-size="11">{esc(sub)}</text></g>')


def pill(x, y, w, name, sub, active=False):
    col = "#0ca30c" if active else "#f0c36a"
    return (f'<g><rect x="{x}" y="{y}" width="{w}" height="40" rx="20" fill="rgba(240,195,106,.06)" stroke="{col}" '
            f'stroke-width="1.2" stroke-dasharray="{"0" if active else "4 3"}"/>'
            f'<text x="{x + w / 2}" y="{y + 17}" text-anchor="middle" font-size="12" font-weight="650" fill="#f3d79a">{esc(name)}</text>'
            f'<text x="{x + w / 2}" y="{y + 31}" text-anchor="middle" font-size="10" fill="#b9c1cf">{esc(sub)}</text></g>')


def arch_svg(active: set[str]) -> str:
    X = [32 + i * 172 for i in range(7)]
    nw, nh, ym = 140, 72, 204
    a = 'stroke="#6b7486" stroke-width="1.6" fill="none" stroke-linecap="round" stroke-linejoin="round" marker-end="url(#ah)"'
    p = ['<svg class="vz arch" viewBox="0 30 1280 680" role="img" aria-labelledby="arch-t arch-d">',
         '<title id="arch-t">System architecture</title><desc id="arch-d">Data lake to AsOf view to research agents and '
         'pricing models, to a frozen decision snapshot, governor, replay broker and journal on the decision side. Below an '
         'information boundary, the outcome store feeds only the evaluator, which joins sealed decisions and writes scorecards.'
         '</desc>',
         '<defs><marker id="ah" viewBox="0 0 10 10" refX="8" refY="5" markerWidth="7" markerHeight="7" orient="auto-start-reverse">'
         '<path d="M0 0 L10 5 L0 10 z" fill="#6b7486"/></marker>'
         '<pattern id="hatch" width="8" height="8" patternUnits="userSpaceOnUse" patternTransform="rotate(45)">'
         '<line x1="0" y1="0" x2="0" y2="8" stroke="rgba(143,163,255,.22)" stroke-width="2"/></pattern></defs>',
         # zones
         '<rect x="12" y="40" width="1256" height="340" rx="20" fill="rgba(255,255,255,.015)" stroke="rgba(255,255,255,.09)"/>',
         '<text x="36" y="72" font-size="12.5" font-weight="700" letter-spacing="1.6" fill="#e9edf4">DECISION SIDE</text>',
         '<text x="160" y="72" font-size="12.5" fill="#8f98a8">sees only data with available_at ≤ its cutoff</text>',
         '<rect x="12" y="452" width="1256" height="248" rx="20" fill="rgba(143,163,255,.035)" stroke="rgba(143,163,255,.22)"/>',
         '<text x="36" y="484" font-size="12.5" font-weight="700" letter-spacing="1.6" fill="#e9edf4">EVALUATOR SIDE</text>',
         '<text x="170" y="484" font-size="12.5" fill="#8f98a8">opens only after the run is sealed</text>',
         # boundary band
         '<rect x="12" y="394" width="1256" height="44" fill="url(#hatch)" opacity=".9"/>',
         '<line x1="12" y1="394" x2="1268" y2="394" stroke="rgba(143,163,255,.55)" stroke-width="1.2" stroke-dasharray="6 5"/>',
         '<line x1="12" y1="438" x2="1268" y2="438" stroke="rgba(143,163,255,.55)" stroke-width="1.2" stroke-dasharray="6 5"/>',
         '<rect x="28" y="402" width="500" height="28" rx="14" fill="#0a0d13" stroke="rgba(143,163,255,.6)"/>',
         '<g transform="translate(40 405)"><rect x="3" y="9" width="14" height="10" rx="2.5" fill="none" stroke="#8fa3ff" stroke-width="1.6"/>'
         '<path d="M6.5 9V6.5a3.5 3.5 0 0 1 7 0V9" fill="none" stroke="#8fa3ff" stroke-width="1.6"/></g>',
         '<text x="68" y="421" font-size="12.5" font-weight="700" letter-spacing="1.2" fill="#c9d3ff">INFORMATION BOUNDARY · decisions never see outcomes</text>',
         ]
    # decision nodes
    p.append(node(X[0], ym, nw, nh, "Data lake", "Parquet quotes, docs"))
    p.append(node(X[1], ym, nw, nh, "AsOf view", "cutoff on every query"))
    p.append(node(X[2], 150, nw, nh, "Research agents", "cited claims, forecasts", "llm"))
    p.append(node(X[2], 258, nw, nh, "Pricing models", "baseline + challenger"))
    p.append(node(X[3], ym, nw, nh, "Snapshot", "frozen, hashed at t0"))
    p.append(node(X[4], ym, nw, nh, "Governor", "mandate, caps, sizing"))
    p.append(node(X[5], ym, nw, nh, "Replay broker", "next-frame fills"))
    p.append(node(X[6], ym, nw, nh, "Journal", "append-only, 1 writer"))
    cy = ym + nh / 2
    p.append(f'<path d="M{X[0] + nw} {cy} H{X[1] - 4}" {a}/>')
    p.append(f'<path d="M{X[1] + nw} {cy} H{X[1] + nw + 16} V186 H{X[2] - 4}" {a}/>')
    p.append(f'<path d="M{X[1] + nw} {cy} H{X[1] + nw + 16} V294 H{X[2] - 4}" {a}/>')
    p.append(f'<path d="M{X[2] + nw} 186 H{X[2] + nw + 16} V{cy} H{X[3] - 4}" {a}/>')
    p.append(f'<path d="M{X[2] + nw} 294 H{X[2] + nw + 16} V{cy} H{X[3] - 4}" {a}/>')
    for i in (3, 4, 5):
        p.append(f'<path d="M{X[i] + nw} {cy} H{X[i + 1] - 4}" {a}/>')
    # evaluator side
    ex = X[6]
    p.append(node(ex, 524, nw, 64, "Evaluator", "labels after sealing", "eval"))
    p.append(node(ex, 616, nw, 58, "Scorecards", "forecast + trading", "eval"))
    jx = ex + nw / 2
    p.append(f'<path d="M{jx} {ym + nh} V{520}" stroke="#8fa3ff" stroke-width="2" fill="none" marker-end="url(#ah)"/>')
    p.append(f'<rect x="{jx + 8}" y="404" width="112" height="24" rx="12" fill="#0a0d13" stroke="rgba(143,163,255,.6)"/>'
             f'<text x="{jx + 64}" y="420" text-anchor="middle" font-size="11" font-weight="650" fill="#c9d3ff">sealed run only</text>')
    p.append(f'<path d="M{jx} 588 V{612}" {a}/>')
    # outcome store cylinder
    ox, ow, oy = 560, 170, 522
    p.append(f'<g><path d="M{ox} {oy + 10} v52 a{ow / 2} 10 0 0 0 {ow} 0 v-52" fill="#151b27" stroke="rgba(143,163,255,.6)" stroke-width="1.3"/>'
             f'<ellipse cx="{ox + ow / 2}" cy="{oy + 10}" rx="{ow / 2}" ry="10" fill="#1b2232" stroke="rgba(143,163,255,.6)" stroke-width="1.3"/>'
             f'<text x="{ox + ow / 2}" y="{oy + 42}" text-anchor="middle" class="t-strong" font-size="14">Outcome store</text>'
             f'<text x="{ox + ow / 2}" y="{oy + 59}" text-anchor="middle" class="t-muted" font-size="11">exit quotes, realized moves</text></g>')
    p.append(f'<path d="M{ox + ow} {oy + 36} H{ex - 4}" {a}/>')
    # blocked path upward
    bx = ox + ow / 2
    p.append(f'<path d="M{bx} {oy - 2} V448" stroke="#ec835a" stroke-width="1.6" stroke-dasharray="4 4" fill="none"/>')
    p.append(f'<circle cx="{bx}" cy="416" r="12" fill="#0a0d13" stroke="#ec835a" stroke-width="1.6"/>'
             f'<path d="M{bx - 5} 411 l10 10 M{bx + 5} 411 l-10 10" stroke="#ec835a" stroke-width="2" stroke-linecap="round"/>')
    p.append(f'<rect x="{bx + 18}" y="406" width="118" height="20" rx="10" fill="#0a0d13"/>'
             f'<text x="{bx + 24}" y="420" font-size="11.5" fill="#f5c2b0">no read path back</text>')
    # left of evaluator zone: explanation + legend
    p.append('<text x="36" y="524" font-size="13" fill="#b9c1cf">Only desk.evaluation opens the outcome store;</text>'
             '<text x="36" y="544" font-size="13" fill="#b9c1cf">import-linter enforces the boundary in CI. With Atlas,</text>'
             '<text x="36" y="564" font-size="13" fill="#b9c1cf">separate database users make it a credential boundary.</text>')
    lg = [("rgba(143,163,255,.10)", "rgba(143,163,255,.6)", "LLM agents: evidence and forecasts", "0"),
          ("#151b27", "rgba(255,255,255,.16)", "Deterministic code: the only thing that moves money", "0"),
          ("rgba(240,195,106,.06)", "#f0c36a", "Sponsor integration point (behind a flag)", "4 3")]
    for i, (f, s, t, da) in enumerate(lg):
        y = 600 + i * 26
        p.append(f'<rect x="36" y="{y - 12}" width="22" height="16" rx="5" fill="{f}" stroke="{s}" stroke-dasharray="{da}"/>'
                 f'<text x="68" y="{y + 1}" font-size="12" fill="#b9c1cf">{esc(t)}</text>')
    # sponsor pills
    p.append(pill(X[0], 96, nw, "Archil", "shared lake disk", "archil" in active))
    p.append(f'<path d="M{X[0] + nw / 2} 136 V{ym - 2}" stroke="#f0c36a" stroke-width="1.2" stroke-dasharray="2 3"/>')
    p.append(pill(X[1] - 6, 96, nw + 12, "Atlas Vector Search", "as-of pre-filter", "mongodb" in active))
    p.append(f'<path d="M{X[1] + nw / 2} 136 V{ym - 2}" stroke="#f0c36a" stroke-width="1.2" stroke-dasharray="2 3"/>')
    p.append(pill(X[2], 96, nw, "You.com", "prospective news only", "youcom" in active))
    p.append(f'<path d="M{X[2] + nw / 2} 136 V148" stroke="#f0c36a" stroke-width="1.2" stroke-dasharray="2 3"/>')
    p.append(pill(X[5], 96, nw * 2 + 32, "Coder workspaces", "isolated sandboxes for every coding agent", "coder" in active))
    p.append(pill(820, 610, 190, "Coder", "separate evaluator workspace", "coder" in active))
    p.append(pill(790, 396, 330, "MongoDB Atlas · credential boundary", "desk_decision_rw cannot read desk_outcome",
                  "mongodb" in active))
    p.append("</svg>")
    return "".join(p)


# ----------------------------------------------------------------------------------------------- results


def funnel_html(stages: list[tuple[str, int | None]]) -> str:
    top = max([c for _, c in stages if c] + [1])
    out = []
    for lab, c in stages:
        w = 0 if not c else max(1.5, 100 * c / top)
        out.append(f'<div class="fs"><span class="lab">{esc(lab)}</span><span class="track"><span class="bar" '
                   f'style="display:block;width:{w:.1f}%"></span></span><span class="ct">{esc("–" if c is None else c)}</span></div>')
    return f'<div class="funnel">{"".join(out)}</div>'


STAGE_LABEL = {"expected_releases": "Expected releases", "schedule_recovered": "Schedule recovered",
               "timing_confirmed": "Timing confirmed", "timing_confirmed_or_inferred": "Timing confirmed or inferred",
               "timing_confirmed_or_inferred_primary": "Timing confirmed or inferred",
               "session_supported": "Session supported", "definitions_standard": "Standard contracts",
               "matched_t0_frame": "Matched t0 frame", "spread_ok": "Spread ≤ 8%", "affordable": "Affordable",
               "model_supported": "Model supported"}


def nav_chart(series: list[tuple[str, str, list[tuple[str, int]]]], title: str) -> str:
    """series: (label, color, [(ts, nav_cents)]). Ordinal x for short grids, time-proportional for long ones."""
    series = [s for s in series if s[2]]
    if not series:
        return '<p class="note">No NAV rows in this run.</p>'
    W_, H_, l, r, t, b = 1000, 300, 84, 40, 16, 44
    allx = sorted({p[0] for _, _, pts in series for p in pts}, key=ts)
    ordinal = len(allx) <= 12
    if ordinal:
        xpos = {x: l + (W_ - l - r) * (i / max(1, len(allx) - 1)) for i, x in enumerate(allx)}
    else:
        t0_, t1_ = ts(allx[0]), ts(allx[-1])
        sp = max(1.0, (t1_ - t0_).total_seconds())
        xpos = {x: l + (W_ - l - r) * (ts(x) - t0_).total_seconds() / sp for x in allx}
    vals = [v for _, _, pts in series for _, v in pts]
    lo_, hi_ = min(vals), max(vals)
    pad = max(2000, (hi_ - lo_) * 0.12)
    lo_, hi_ = lo_ - pad, hi_ + pad
    step = 10 ** max(0, int(math.log10(max(1, (hi_ - lo_) / 4))))
    for m_ in (1, 2, 5, 10):
        if (hi_ - lo_) / (step * m_) <= 5:
            step *= m_
            break

    def Y(v: float) -> float:
        return t + (H_ - t - b) * (1 - (v - lo_) / (hi_ - lo_))

    p = [f'<svg class="vz" viewBox="0 0 {W_} {H_}" role="img" aria-label="{esc(title)}">']
    k = math.ceil(lo_ / step) * step
    while k <= hi_:
        y = Y(k)
        p.append(f'<line class="grid" x1="{l}" y1="{y:.1f}" x2="{W_ - r}" y2="{y:.1f}"/>'
                 f'<text x="{l - 10}" y="{y + 4:.1f}" text-anchor="end" class="t-muted t-mono" font-size="11.5">'
                 f'{esc(money(k).split(".")[0])}</text>')
        k += step
    ticks = allx if ordinal else [allx[0], allx[len(allx) // 2], allx[-1]]
    for j, x in enumerate(ticks):
        lab = (hhmm(x) + " ET " + et(x).strftime("%b ") + str(et(x).day)) if ordinal else et(x).strftime("%Y-%m-%d")
        anc = "start" if j == 0 else "end" if j == len(ticks) - 1 else "middle"
        p.append(f'<text x="{xpos[x]:.1f}" y="{H_ - 22}" text-anchor="{anc}" class="t-muted t-mono" font-size="11.5">{esc(lab)}</text>')
    seen: dict[tuple, int] = {}
    for lab, col, pts in series:
        key = tuple(v for _, v in pts)
        dup = seen.get(key, 0)
        seen[key] = dup + 1
        d = " ".join(f"{'M' if i == 0 else 'L'}{xpos[x]:.1f} {Y(v):.1f}" for i, (x, v) in enumerate(pts))
        dash = ' stroke-dasharray="6 5"' if dup else ""
        p.append(f'<path d="{d}" fill="none" stroke="{col}" stroke-width="2" stroke-linejoin="round" stroke-linecap="round"{dash}/>')
        for x, v in pts if ordinal else pts[-1:]:
            tip = f"{lab} · {hhmm(x)} ET {et(x):%Y-%m-%d} · NAV {money(v)}"
            p.append(f'<g data-tip="{esc(tip)}"><circle class="hit" cx="{xpos[x]:.1f}" cy="{Y(v):.1f}" r="11"/>'
                     f'<circle cx="{xpos[x]:.1f}" cy="{Y(v):.1f}" r="{4 if not dup else 3}" fill="{col}" stroke="#121722" stroke-width="2"/></g>')
    p.append(f'<text x="{l}" y="{H_ - 2}" class="t-muted" font-size="11">observed valuation grid: decision and exit frames '
             f'only{"" if ordinal else " (time-proportional)"}</text>')
    p.append("</svg>")
    leg = "".join(f'<span>{sw(c, True)}{esc(lab)}</span>' for lab, c, _ in series)
    return f'<div class="legend">{leg}</div>' + "".join(p)


def accounts_table(rows: list[dict]) -> str:
    body = []
    for r in rows:
        body.append(
            f'<tr><td>{sw(r["color"])}{esc(r["label"])}</td><td class="m">{esc(r["policy"])}</td><td>{esc(r["outcome"])}</td>'
            f'<td class="r m">{esc(r["packages"])}</td><td class="r m">{esc(r["pnl"])}</td><td class="r m">{esc(r["troi"])}</td>'
            f'<td class="r m">{esc(r["eroi"])}</td><td class="r">{esc(r["complete"])}</td></tr>')
    return (f'<div class="tw"><table class="tbl"><thead><tr><th>Account</th><th>Policy</th><th>Outcome</th><th class="r">Packages</th>'
            f'<th class="r">Trading P&amp;L</th><th class="r">Trading ROI</th><th class="r">Economic ROI</th>'
            f'<th class="r">NAV complete</th></tr></thead><tbody>{"".join(body)}</tbody></table></div>')


# Plain-language hypotheses (TDD 1.2). title, question tested, null (no-effect) reading, how it is measured.
HYP_INFO = {
    "H1": ("The machinery is trustworthy",
           "Does the desk run end to end, point-in-time, and reconcile every cent?",
           "At least one balance error, duplicate fill or look-ahead (clock leak).",
           "Golden fixtures to the cent, ledger audit, invariants, independent recompute"),
    "H2": ("Run-up straddles make money",
           "Does buying an at-the-money straddle 3 sessions before earnings and selling just before the release earn "
           "positive ROI after crossing the full spread and paying fees?",
           "Economic ROI is zero or negative (no edge above δ = 0.5 pp).",
           "Always-buy run-up account vs cash"),
    "H3": ("The history-vs-implied signal picks better trades",
           "When a stock's past earnings moves are large relative to what options imply, is a straddle held through "
           "the release worth more at exit, so the challenger beats the price-only model?",
           "No difference: the challenger's incremental ROI over price-only is zero or negative.",
           "Challenger account minus price-only account, through-release"),
    "H4": ("AI agents forecast the stock move better",
           "Do the LLM move-forecast agents predict the size of the post-earnings stock move better than a historical "
           "baseline?",
           "The agent's weighted interval score (WIS) is no better than the baseline's.",
           "Paired WIS, agent minus baseline, on events after the models' knowledge cutoffs"),
    "H5": ("AI forecasts are good enough to trade on",
           "Do the agents' forecasts add information to the pricing model, enough to be promoted from shadow to a "
           "funded trading input?",
           "The agent adds nothing: no lower exit-value error and no better trade selection.",
           "Four promotion criteria (TDD 8.5), including 10+ prospective events"),
    "H6": ("A defined-risk short butterfly makes money (deferred)",
           "Does selling premium through the release with capped risk earn positive ROI?",
           "Economic ROI is zero or negative.",
           "Shadow account; not built for the event (P1)"),
    "Research": ("Research changes decisions for the better",
                 "Do research-driven adjustments and vetoes improve ROI over the challenger, after their cost?",
                 "Research adds nothing (incremental ROI zero or negative).",
                 "Research account minus challenger account"),
}


def _hyp_key(h: str) -> str:
    h = str(h)
    return "Research" if h.lower().startswith("research") else h.split()[0]


def hyp_html(items: list[tuple[str, str, str | None, str]]) -> str:
    out = []
    for h, c, v, d in items:
        info = HYP_INFO.get(_hyp_key(h))
        title = f"{h} · {info[0]}" if info else h
        q = f'<span class="q">{esc(info[1])}</span>' if info else ""
        out.append(f'<div class="hyp"><span class="h">{esc(title)}</span>{verdict_chip(v)}{q}'
                   f'<span class="d">{esc(c)}{" · " if d else ""}{esc(d)}</span></div>')
    return '<div class="hyps">' + "".join(out) + "</div>"


def hypotheses_table(items: list[tuple[str, str, str | None, str]], tiles: list) -> str:
    verdict = {}
    for h, _c, v, _d in items:
        verdict.setdefault(_hyp_key(h), []).append((h, v))
    mech_ok = tiles and all(str(val) == "0" for _k, val in tiles)
    rows = []
    for key in ("H1", "H2", "H3", "H4", "H5", "Research", "H6"):
        title, q, null, how = HYP_INFO[key]
        if key == "H1":
            res = "HOLDS (0 errors on every check)" if mech_ok else "see Mechanics checks"
        elif key == "H6":
            res = "not tested (deferred)"
        else:
            vs = verdict.get(key, [])
            res = "; ".join((f"{h.split('(')[-1].rstrip(')')}: " if len(vs) > 1 else "") + str(v or "n/a")
                            for h, v in vs) or "not in this run"
        rows.append(f'<tr><td><b>{esc(key)}</b><br><span class="m">{esc(title)}</span></td><td>{esc(q)}</td>'
                    f'<td>{esc(null)}</td><td>{esc(how)}</td><td class="m">{esc(res)}</td></tr>')
    return ('<div class="tw"><table class="tbl hyptbl"><thead><tr><th>Hypothesis</th><th>Question tested</th>'
            '<th>Null (no effect)</th><th>How it is measured</th><th>Verdict</th></tr></thead><tbody>'
            + "".join(rows) + "</tbody></table></div>")


def results_fixture(m: WF0) -> dict:
    f = m.exp["funnel_through"]
    order = ["expected_releases", "schedule_recovered", "timing_confirmed_or_inferred", "session_supported",
             "definitions_standard", "matched_t0_frame", "spread_ok", "affordable", "model_supported"]
    stages = [(STAGE_LABEL[k], f.get(k)) for k in order if k in f]
    chx = m.arm("CHALLENGER")
    stages += [("Challenger: buy", int(chx["action"] == "BUY")), ("Challenger: filled", int(chx["fill"] is not None)),
               ("Challenger: closed", int(chx["reason"] == "FILLED_CLOSED"))]
    rows = []
    for a in m.arms:
        rows.append(dict(label=ARM_LABEL[a["arm"]], color=ARM_COLOR[a["arm"]], policy="THROUGH", outcome=a["reason"],
                         packages=a["fill"]["quantity"] if a["fill"] else 0, pnl=money(a["pnl_cents"], True),
                         troi=pct(a["troi"], 4, signed=True), eroi=pct(a["eroi"], 4, signed=True), complete="yes"))
    inc = m.exp["incremental_roi_pp"]
    ch_closed = sum(1 for a in m.arms if a["arm"] == "CHALLENGER" and a["reason"] == "FILLED_CLOSED")
    po_closed = sum(1 for a in m.arms if a["arm"] == "PRICE_ONLY" and a["reason"] == "FILLED_CLOSED")
    rs_closed = sum(1 for a in m.arms if a["arm"] == "RESEARCH" and a["reason"] == "FILLED_CLOSED")
    hyps = [("H3 · Challenger − price-only", f"{pp(inc['CHALLENGER_minus_PRICE_ONLY'])} incremental economic ROI",
             "INCONCLUSIVE", f"rule 2: fewer than 5 closed positions ({ch_closed} vs {po_closed})"),
            ("Research − challenger", f"{pp(inc['RESEARCH_minus_CHALLENGER'])} (the {usd(m.research_cost)} research bill)",
             "INCONCLUSIVE", f"rule 2: fewer than 5 closed positions ({rs_closed} vs {ch_closed})"),
            ("H4 · Agent vs baseline WIS", f"{px(m.exp['wis']['AGENT'], 4)} vs {px(m.exp['wis']['HIST_BASELINE'], 5)} "
             f"(paired {px(m.exp['wis']['paired_diff'], 5)})", "NOT SCORED", "one event: no interval, no verdict claimed"),
            ("H5 · Promote agent forecasts", "promotion criteria 1–3", "NOT PROMOTED", "by construction on Saturday")]
    nav = m.nav_paths()
    series = [(ARM_LABEL[a["arm"]], ARM_COLOR[a["arm"]], nav[a["account_id"]]) for a in m.arms]
    bars = [(ARM_LABEL[a["arm"]], ARM_COLOR[a["arm"]], a["eroi"], "") for a in m.arms]
    recon = all(a["final_cash"] == m.c0 + a["pnl_cents"] for a in m.arms)
    tiles = [("Accounts reconciled to the cent", f'{sum(1 for a in m.arms if a["final_cash"] == m.c0 + a["pnl_cents"])}/{len(m.arms)}'),
             ("Re-derived limits and fills that disagree", str(len(m.warnings))),
             ("Synthetic events", "1"), ("Closed positions (challenger)", str(ch_closed))]
    return dict(kind="fixture", banner=(
        "synthetic", "FIXTURE MECHANICS",
        "These are the hand-computed WF-0 results: one synthetic event with invented quotes. They prove the mechanics "
        "(limits, fills, cash, ROI), not an edge. <b>Fixture mechanics, not a backtest result.</b> The scored historical "
        "run replaces this section when the site is rebuilt with <span class=\"mono\">--run</span>."),
        funnel=[("Through-release · WF-0", stages)], rows=rows, hyps=hyps, navs=[("Through-release · WF-0", series)],
        bars=bars, tiles=tiles, conclusion=None, recon=recon)


def results_from_scorecard(card: dict, run_dir: Path) -> dict:
    mode = str(card.get("mode") or "")
    seal = (card.get("seal") or {}).get("status") or "unknown"
    funnels = []
    for pol in ("THROUGH", "RUNUP"):
        f = (card.get("funnel") or {}).get(pol) or {}
        prim = f.get("primary")
        if not prim:
            continue
        stages = [(STAGE_LABEL.get(s.get("stage"), str(s.get("stage"))), s.get("count")) for s in prim.get("stages", [])]
        accts = prim.get("accounts") or {}
        ch = accts.get(f"{pol}:CHALLENGER") or next(iter(accts.values()), None)
        if ch:
            stages += [("Challenger: buy", ch.get("buy")), ("Challenger: filled", ch.get("filled")),
                       ("Challenger: closed", ch.get("closed"))]
        funnels.append((("Through-release" if pol == "THROUGH" else "Run-up") + " · primary (confirmed or inferred timing)", stages))
    rows, bars = [], []
    accts = card.get("accounts") or {}

    def okey(k: str):
        pol, _, arm = k.partition(":")
        return (0 if pol == "THROUGH" else 1, ARM_ORDER.index(arm) if arm in ARM_ORDER else 99, k)

    for k in sorted(accts, key=okey):
        a = accts[k]
        arm = a.get("arm") or k.partition(":")[2]
        reasons = a.get("reasons") or {}
        outcome = ", ".join(f"{esc_r} {n}" for esc_r, n in reasons.items()) or "–"
        col = arm_color(arm)
        lab = ARM_LABEL.get(arm, arm.replace("_", " ").title())
        rows.append(dict(label=lab, color=col, policy=a.get("policy") or k.partition(":")[0], outcome=outcome,
                         packages=a.get("packages_traded", "–"),
                         pnl=money(a["trading_pnl_cents"], True) if a.get("trading_pnl_cents") is not None else "–",
                         troi=pct(a.get("trading_roi_pct") or a.get("trading_roi_pct_if_incomplete"), 4, signed=True)
                         + ("" if a.get("nav_complete", True) else " (incomplete)"),
                         eroi=pct(a.get("economic_roi_pct"), 4, signed=True),
                         complete="yes" if a.get("nav_complete") else "no"))
        if k.startswith("THROUGH:") or not any(x.startswith("THROUGH:") for x in accts):
            bars.append((f"{lab}", col, dec(a.get("economic_roi_pct")), "" if a.get("nav_complete", True) else "incomplete"))
    hyps = []
    for h in card.get("hypotheses") or []:
        d = h.get("diagnostic") or {}
        parts = []
        if h.get("point") is not None:
            parts.append(f"point {pp(h['point']) if 'WIS' not in str(h.get('comparison')) else px(h['point'], 5)}")
        if d.get("lo") is not None and d.get("hi") is not None:
            parts.append(f"80% diagnostic {px(d['lo'], 4)} to {px(d['hi'], 4)}")
        if h.get("closed"):
            parts.append(f"closed {h['closed']}")
        hyps.append((str(h.get("id")), str(h.get("comparison") or ""), h.get("verdict"),
                     " · ".join(parts + [str(h.get("rule_reason") or h.get("note") or "")]).strip(" ·")))
    rel = card.get("reliability") or {}
    tiles = [("Duplicate fills", rel.get("duplicate_fills")), ("Balance differences (cents)", rel.get("balance_difference_cents")),
             ("Clock leaks", rel.get("clock_leaks")), ("Invariant failures", rel.get("invariant_failures"))]
    tiles = [(k, "–" if v is None else str(v)) for k, v in tiles]
    navs = []
    nav_path = run_dir / "nav.csv"
    if nav_path.exists():
        by: dict[str, list[tuple[str, int]]] = {}
        with open(nav_path, newline="", encoding="utf-8") as fh:
            for r in csv.DictReader(fh):
                try:
                    by.setdefault(r["account_id"], []).append((r["ts"], int(r["nav_cents"])))
                except (KeyError, ValueError):
                    continue
        for pol, name in (("THROUGH", "Through-release"), ("RUNUP", "Run-up")):
            ser = []
            for k in sorted([k for k in by if k.startswith(pol + ":")], key=okey):
                arm = k.partition(":")[2]
                ser.append((ARM_LABEL.get(arm, arm), arm_color(arm), sorted(by[k], key=lambda p: ts(p[0]))))
            if ser:
                navs.append((name, ser))
    hist = mode != "FIXTURE"
    lvl = card.get("evidence_level") or ""
    if hist:
        banner = ("accent", "HISTORICAL SIMULATION",
                  f"{esc(lvl)}. Run <span class=\"mono\">{esc(card.get('run_id'))}</span> · seal: {esc(seal)}. Results "
                  f"apply only to the tested sample; full-spread fills and USD 0.70 per contract per side. Verdicts follow "
                  f"the ordered rubric below; no result here is a claim of profitability.")
    else:
        banner = ("synthetic", "FIXTURE MECHANICS",
                  f"Run <span class=\"mono\">{esc(card.get('run_id'))}</span> is a FIXTURE run ({esc(lvl)}). "
                  f"<b>Fixture mechanics, not a backtest result.</b>")
    return dict(kind="run", banner=banner, funnel=funnels, rows=rows, hyps=hyps, navs=navs, bars=bars, tiles=tiles,
                conclusion=card.get("conclusion"), recon=None)


def results_html(res: dict) -> str:
    kind, label, text = res["banner"]
    badge_cls = "synthetic" if kind == "synthetic" else "accent"
    out = [f'<div class="banner{" hist" if kind != "synthetic" else ""}"><span class="badge {badge_cls}">{esc(label)}</span>'
           f'<p>{text}</p></div><div class="res-grid">']
    for name, stages in res["funnel"]:
        out.append(f'<div class="card" data-reveal><h3>Population funnel</h3><p class="sub">{esc(name)}; every stage keeps its '
                   f'denominator</p>{funnel_html(stages)}</div>')
    if not res["funnel"]:
        out.append('<div class="card"><h3>Population funnel</h3><p class="sub">not available in this run</p></div>')
    out.append(f'<div class="card span2" data-reveal><h3>What we are testing</h3><p class="sub">each hypothesis, the null '
               f'(no-effect) reading it must beat, and the verdict from the ordered rubric</p>'
               f'{hypotheses_table(res["hyps"], res["tiles"])}</div>')
    out.append(f'<div class="card" data-reveal><h3>Verdicts</h3><p class="sub">ordered rubric (18.8); the first rule that '
               f'matches decides</p>{hyp_html(res["hyps"])}</div>')
    out.append(f'<div class="card span2" data-reveal><h3>Accounts</h3><p class="sub">economic ROI on $50,000 starting equity '
               f'per account; accounts are never summed</p>{roi_bars(res["bars"], 900) if res["bars"] else ""}'
               f'<div style="margin-top:14px">{accounts_table(res["rows"])}</div></div>')
    for name, ser in res["navs"]:
        out.append(f'<div class="card span2" data-reveal><h3>NAV paths</h3><p class="sub">{esc(name)}; one line per account, '
                   f'bid-marked inventory</p>{nav_chart(ser, "NAV paths " + name)}</div>')
    tiles = "".join(f'<div class="tile"><div class="v">{esc(v)}</div><div class="l">{esc(k)}</div></div>' for k, v in res["tiles"])
    out.append(f'<div class="card span2" data-reveal><h3>Mechanics checks</h3><p class="sub">level 1 evidence comes before any '
               f'economic claim (19.1)</p><div class="tiles">{tiles}</div>'
               + (f'<p class="concl" style="margin-top:18px">{esc(res["conclusion"])}</p>' if res.get("conclusion") else "")
               + "</div>")
    out.append("</div>")
    return "".join(out)


# ----------------------------------------------------------------------------------------------- page


def load_content() -> dict:
    import yaml  # pyyaml is a project dependency

    c = yaml.safe_load(read_text(SITE / "content.yaml")) or {}
    blob = json.dumps(c, ensure_ascii=False)
    if EMAIL_RE.search(blob):
        raise SystemExit("content.yaml contains something that looks like an email address; remove it")
    return c


def sponsor_cards(content: dict, active: set[str], have_run: bool) -> str:
    out = []
    for s in content.get("sponsors") or []:
        key = s.get("key", "")
        if have_run and key in active:
            st, cls = "active in this run", "on"
        elif str(s.get("status", "")).lower() == "used":
            st, cls = "used in the build", "on"
        elif str(s.get("status", "")).lower() == "qualified":
            st, cls = "built · qualified on live Atlas", "on"
        else:
            st, cls = "integration point · behind a flag", "off"
        out.append(f'<div class="card" data-reveal><div class="sp {cls}"><i></i>{esc(st)}</div><h3>{esc(s.get("name"))}</h3>'
                   f'<p>{esc(s.get("role"))}</p></div>')
    return "".join(out)


def page(content: dict, m: WF0, steps: list[dict], res: dict, shots: list[tuple[str, str]], active: set[str],
         have_run: bool, run_label: str | None, demo_exists: bool, video_exists: bool) -> str:
    css = read_text(SRC / "style.css")
    js = read_text(SRC / "app.js")
    ch = m.arm("CHALLENGER")
    f46, f47 = m.entry[1], m.entry[2]
    pitch = content.get("pitch", "")
    repo = content.get("repo", "")
    team = content.get("team", "")
    project = content.get("project", "Autonomous Earnings-Options Desk")
    title_words = project.split(" ")
    h1 = esc(" ".join(title_words[:1])) + ' <span class="grad">' + esc(" ".join(title_words[1:])) + "</span>"
    ticket = [
        (hhmm(m.t["t_f"]), "Forecast median vs implied", f'{pct(dec(m.fc["AGENT"]["quantiles"]["0.50"]), 1, scale100=True)} vs {pct(m.im_f, 2, scale100=True)}'),
        (hhmm(m.t["t0"]), "Value V → limit L, 4 packages", f'{px(ch["v"])} → {px(ch["limit"])}'),
        (hhmm(f46["frame"]), "Ask above limit: order rests", f'A {px(f46["A"])}'),
        (hhmm(f47["frame"]), "Deadline-inclusive fill", f'{ch["fill"]["quantity"]} @ {px(ch["fill"]["price"])}'),
        (hhmm(m.exits[0]["frame"]), "Exit at the bid (size-limited)", f'{ch["exits"][0]["quantity"]} @ {px(ch["exits"][0]["price"])}'),
        (hhmm(m.exits[1]["frame"]), "Exit the remainder", f'{ch["exits"][1]["quantity"]} @ {px(ch["exits"][1]["price"])}'),
    ]
    trows = "".join(f'<div class="trow"><span class="tm">{esc(t)}</span><span><i class="dot"></i>{esc(a)}</span>'
                    f'<span class="tv">{esc(b)}</span></div>' for t, a, b in ticket)
    nav_links = [("bet", "The bet"), ("decision", "One decision"), ("architecture", "Architecture"),
                 ("honesty", "Honesty"), ("results", "Results"), ("media", "Media"), ("built", "Team")]
    navl = "".join(f'<li><a href="#{k}">{esc(v)}</a></li>' for k, v in nav_links)
    repo_btn = (f'<a class="btn" href="{esc(repo)}" rel="noopener noreferrer">{icon("ledger", 16)}<span><span class="hide-sm">Source on </span>GitHub</span></a>'
                if repo.startswith("https://") else "")

    # timeline
    step_html, pv_html, rail_html = [], [], []
    for s in steps:
        body = "".join(f"<p>{esc(x)}</p>" for x in s["body"])
        step_html.append(
            f'<li class="step" data-i="{s["i"]}" data-clock="{esc(s["clock"])}" data-date="{esc(s["date"])}" '
            f'data-tag="{esc(s["tag"])}" tabindex="0" aria-label="{esc(s["clock"] + " " + s["title"])}">'
            f'<span class="node" aria-hidden="true"></span><div class="when"><span class="clk">{esc(s["clock"])} ET</span>'
            f'<span>{esc(s["date"])}</span></div><h3>{esc(s["title"])}</h3><div class="body">{body}</div>'
            f'<div class="inline-viz">{s["viz"]}</div></li>')
        pv_html.append(f'<div class="pv" data-i="{s["i"]}">{s["viz"]}</div>')
        rail_html.append(f'<button class="rail-node" type="button" aria-label="Go to {esc(s["clock"])} {esc(s["title"])}">'
                         f'{esc(s["rail"])}</button>')
    s0 = steps[0]

    # media
    vids = []
    if video_exists:
        vids.append('<div class="vid"><video controls playsinline preload="metadata" poster="assets/walkthrough-poster.png" '
                    'src="assets/walkthrough.mp4"></video><div class="vid-cap"><span>Auto-generated walkthrough · silent</span>'
                    '<span class="muted">built from this page and the WF-0 fixture</span></div></div>')
    if demo_exists:
        vids.append('<div class="vid"><video controls playsinline preload="metadata" src="assets/demo.mp4"></video>'
                    '<div class="vid-cap"><span>Live demo, recorded by the team</span></div></div>')
    else:
        vids.append('<div class="vid" id="demo-late" hidden><video controls playsinline preload="metadata" '
                    'src="assets/demo.mp4"></video><div class="vid-cap"><span>Live demo, recorded by the team</span></div></div>')
    gallery = "".join(
        f'<a class="shot-card" href="assets/screens/{esc(f)}" data-cap="{esc(c)}"><img loading="lazy" '
        f'src="assets/screens/{esc(f)}" alt="{esc(c)}"><span>{esc(c)}</span></a>' for f, c in shots)

    members = "".join(f'<li><span class="avatar">{esc(initials(n))}</span>{esc(n)}</li>' for n in content.get("members") or [])
    tools = "".join(f'<span class="tool"><b>{esc(t.get("name"))}</b>{" · " + esc(t.get("note")) if t.get("note") else ""}</span>'
                    for t in content.get("tools") or [])
    built_on = datetime.now(timezone.utc).astimezone(ET).strftime("%Y-%m-%d %H:%M ET")
    csp = ("default-src 'none'; img-src 'self' data:; media-src 'self'; style-src 'unsafe-inline'; "
           "script-src 'unsafe-inline'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'")

    return f"""<!doctype html>
<html lang="en" class="no-js">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="{csp}">
<meta name="referrer" content="no-referrer">
<meta name="color-scheme" content="dark">
<meta name="description" content="{esc(pitch)}">
<title>{esc(project)} · {esc(team)}</title>
<style>{css}</style>
</head>
<body>
<a class="skip" href="#main">Skip to content</a>
<header class="nav"><div class="wrap">
<a class="brand" href="#hero">{BRAND}<span>Earnings-Options Desk</span></a>
<ul>{navl}</ul>{repo_btn}
</div></header>
<main id="main">

<section id="hero" class="hero"><div class="wrap">
<div class="hero-grid">
<div data-reveal>
<p class="eyebrow">{esc(team)} · {esc(content.get("event", ""))}</p>
<h1>{h1}</h1>
<p class="pitch">{esc(pitch)}</p>
<div class="meta"><span class="badge accent">Historical replay · simulated fills</span><span class="badge">No real orders in any code path</span></div>
<div class="cta"><a class="btn primary" href="#decision">Follow one decision</a><a class="btn" href="#media">Watch the walkthrough</a></div>
</div>
<div class="card ticket" data-reveal>
<div class="ticket-head"><span class="t">WF-0 · challenger account</span><span class="badge synthetic">Synthetic</span></div>
<div class="ticket-body">{trows}</div>
<div class="ticket-foot"><span>Realized P&amp;L <b class="mono" style="color:var(--text)">{money(ch["pnl_cents"], True)}</b> on one invented event</span><span>reconciled to the cent</span></div>
</div>
</div>
<div class="stats" data-reveal>
<div class="stat"><div class="v">6</div><div class="l">issuers: COST, WMT, TGT, TXN, NXPI, ADI</div></div>
<div class="stat"><div class="v">5 × 2</div><div class="l">accounts per policy × two timing policies, $50,000 each</div></div>
<div class="stat"><div class="v">$0.70</div><div class="l">per contract per side, with the full spread crossed</div></div>
<div class="stat"><div class="v">~11</div><div class="l">sealed test events per policy, so INCONCLUSIVE is the expected verdict</div></div>
</div>
</div></section>

<section id="bet"><div class="wrap">
<div class="sec-head" data-reveal><p class="eyebrow">The problem and the bet</p>
<h2>Straddles usually lose. Two windows might not.</h2>
<p class="lede">An earnings straddle (one call plus one put at the same strike) pays when the stock moves more than options
already price in. On average, that bet loses money. The desk tests two narrow exceptions the literature points to,
pays the full bid-ask spread, and writes its expectations down before it reads any data.</p></div>
<div class="card" data-reveal>{windows_svg()}</div>
<div class="grid g3 lit">
<div class="card" data-reveal><span class="kicker">THE BASELINE</span><h3>Held through earnings, straddles are a coin flip that costs money</h3>
<p>Across 2,690 announcements, the mean straddle return around earnings was 0.48% (not significant) and the median was
−17.69%, before trading costs. Individual-stock straddles generally earn significantly negative returns.</p>
<p class="src"><a href="https://www.mdpi.com/1911-8074/16/5/270" rel="noopener noreferrer">Milian, JRFM 2023</a> ·
<a href="https://www.cambridge.org/core/journals/journal-of-financial-and-quantitative-analysis/article/abs/anticipating-uncertainty-straddles-around-earnings-announcements/7B34877AD5E06304BA3C55FBA3219FDD" rel="noopener noreferrer">Gao, Xing &amp; Zhang, JFQA</a></p>
<p class="so"><b>So:</b> buying every event is the always-buy control, and it is expected to lose.</p></div>
<div class="card" data-reveal><span class="kicker">EXCEPTION 1 · RUN-UP</span><h3>Buy three days before, sell before the release</h3>
<p>From three days before an announcement through the announcement date, ATM straddles averaged about 3.34%, gross of
the spread, and the effect is strongest where trading is costly.</p>
<p class="src"><a href="https://www.cambridge.org/core/journals/journal-of-financial-and-quantitative-analysis/article/abs/anticipating-uncertainty-straddles-around-earnings-announcements/7B34877AD5E06304BA3C55FBA3219FDD" rel="noopener noreferrer">Gao, Xing &amp; Zhang, JFQA</a></p>
<p class="so"><b>So:</b> a run-up policy, S−3 15:45 to S 15:45. On six liquid large caps, after the spread, the result may be small or negative.</p></div>
<div class="card" data-reveal><span class="kicker">EXCEPTION 2 · HISTORY VS IMPLIED</span><h3>Buy only when history says options are cheap</h3>
<p>Sorting announcements on a firm's historical earnings move minus its implied move, long the top quintile and short the
bottom earned 14.20% per quarter, gross. The long-only top quintile earned 8.78% (p = 0.106).</p>
<p class="src"><a href="https://www.mdpi.com/1911-8074/16/5/270" rel="noopener noreferrer">Milian, JRFM 2023</a> ·
<a href="https://econpapers.repec.org/RePEc:eee:jfinec:v:94:y:2009:i:2:p:310-326" rel="noopener noreferrer">Goyal &amp; Saretto, JFE 2009</a></p>
<p class="so"><b>So:</b> a challenger that bins on ρ = historical move ÷ implied move and holds through the release.</p></div>
</div>
<div class="prob" style="margin-top:56px">
<div data-reveal><p class="big-quote">Priors, written down before any data was read, so nobody can reinterpret a result after unblinding.</p>
<p>The mandate: two timing policies, six issuers, $50,000 per account, fills that cross the full spread, $0.70 per
contract per side. Language models research and forecast; only deterministic code sizes, prices and moves simulated
money.</p></div>
<div class="priors" data-reveal>
<div class="prior"><b>Always-buy, through</b><span>Negative economic ROI, about the round-trip spread cost.</span></div>
<div class="prior"><b>Price-only, through</b><span>Mostly passes: historical exit-bid ratios sit below the entry ask.</span></div>
<div class="prior"><b>Run-up</b><span>Small positive or negative after costs. The sign is the open question.</span></div>
<div class="prior"><b>Challenger, through</b><span>The only through-release buyer with a literature-supported case. Trades rarely.</span></div>
</div></div>
</div></section>

<section id="decision"><div class="wrap">
<div class="sec-head" data-reveal><p class="eyebrow">One decision, end to end</p>
<h2>Follow a single earnings event, minute by minute.</h2>
<p class="lede">WF-0 is the shared wire fixture every component is tested against: one invented issuer ({esc(m.issuer)}),
invented quotes and hand-computed results. Every number below is read from <span class="mono">fixtures/wf0/wf0.json</span>
and re-derived at build time. Scroll, click a step, or use the arrow keys.</p>
<div class="meta" style="display:flex;flex-wrap:wrap;gap:10px;margin-top:20px"><span class="badge synthetic">Synthetic fixture · WF-0</span><span class="badge">Mode FIXTURE · mechanics only</span></div></div>
<div class="tl">
<ol class="tl-steps">{"".join(step_html)}</ol>
<div class="tl-panel"><div class="card panel">
<div class="panel-head" aria-live="polite"><div><div class="panel-clock" id="panel-clock">{esc(s0["clock"])}</div>
<div class="panel-date" id="panel-date">{esc(s0["date"])}</div></div>
<div style="display:flex;flex-direction:column;align-items:flex-end;gap:8px"><span class="badge synthetic">Synthetic</span><span class="step-tag tag badge" id="panel-tag">{esc(s0["tag"])}</span></div></div>
<div class="rail">{"".join(rail_html)}</div>
<div class="panel-viz">{"".join(pv_html)}</div>
<div class="panel-foot"><span class="count" id="panel-count">Step 1 of {len(steps)}</span>
<span class="nb"><button class="btn" id="tl-prev" type="button">Previous</button><button class="btn" id="tl-next" type="button">Next</button></span></div>
</div></div>
</div>
</div></section>

<section id="architecture"><div class="wrap">
<div class="sec-head" data-reveal><p class="eyebrow">Architecture</p>
<h2>Decisions never see outcomes. By construction.</h2>
<p class="lede">One Python process per run: a coordinator, an async research pool, deterministic pricing, a governor, a
replay broker and a single-writer journal. The outcome store lives on the other side of a boundary that decision code can
neither configure nor import. Sponsor services plug in at existing ports, each behind a feature flag with the local
fallback one switch away.</p></div>
<div class="card arch-wrap" data-reveal>{arch_svg(active)}</div>
<div class="grid g3 arch-notes">
<div class="card" data-reveal><h3>Point-in-time by default</h3><p>Every source carries the earliest instant it could have been
seen. A runner-owned clock releases observations; nothing a decision worker reads is later than its decision instant.</p></div>
<div class="card" data-reveal><h3>Money moves deterministically</h3><p>Agents produce cited claims and quantile forecasts.
Sizing, limits, fills and the journal are plain code with golden fixtures checked to the cent in CI.</p></div>
<div class="card" data-reveal><h3>One-way door to the evaluator</h3><p>The evaluator reads decisions only after the run is
sealed, joins them to outcomes, and its outputs never flow back into research tools.</p></div>
</div>
</div></section>

<section id="honesty"><div class="wrap">
<div class="sec-head" data-reveal><p class="eyebrow">Honesty by design</p>
<h2>Built to report “no edge” without flinching.</h2>
<p class="lede">A complete run that passes on every event, or loses money, is an acceptable engineering result. A mislabeled
profitable run is not. These rules are frozen before the test block is unsealed.</p></div>
<div class="grid g4 pillars">
<div class="card" data-reveal><span class="ico">{icon("clock")}</span><h3>Point-in-time availability</h3><p>Historical
sources use verifiable publication times; date-only items become available at the next open; retrieval time never counts.
Cache hits keep their original availability.</p></div>
<div class="card" data-reveal><span class="ico">{icon("seal")}</span><h3>Sealed test block</h3><p>Jul–Nov 2026, after the
forecasting model's stated training cutoff. Code, config, prompts, models and data manifests are hashed at sealing; scoring
refuses a mismatch.</p></div>
<div class="card" data-reveal><span class="ico">{icon("spread")}</span><h3>Conservative fills</h3><p>Buy at a later frame's
ask, sell at the bid, $0.70 per contract per side. No midpoint fills, no price improvement, no partial entries. A stress
set delays fills, widens spreads and doubles fees.</p></div>
<div class="card" data-reveal><span class="ico">{icon("ledger")}</span><h3>Every pass has a reason</h3><p>Exactly one
terminal reason per account and event, an append-only journal in signed cents, and six ledger invariants checked after
every run.</p></div>
</div>
<div class="rubric">
<div data-reveal><h3 style="margin-bottom:16px">The ordered verdict rubric (δ = 0.50 percentage points)</h3>
<ol class="rules">
<li class="rule"><span class="n">1</span><span class="c">A required mark is missing in either compared arm</span>{verdict_chip("INCOMPLETE")}</li>
<li class="rule"><span class="n">2</span><span class="c">Fewer than 5 closed positions in either compared arm</span>{verdict_chip("INCONCLUSIVE")}</li>
<li class="rule"><span class="n">3</span><span class="c">Diagnostic upper bound below δ</span>{verdict_chip("NO ECONOMICALLY MEANINGFUL EDGE")}</li>
<li class="rule"><span class="n">4</span><span class="c">Lower bound above δ, arm ROI above zero, sign stable across the stress set</span>{verdict_chip("EFFECT ABOVE δ")}</li>
<li class="rule"><span class="n">5</span><span class="c">Point at or above δ, lower bound above zero, sign stable</span>{verdict_chip("POSITIVE EFFECT (diagnostic)")}</li>
<li class="rule"><span class="n">6</span><span class="c">Anything else</span>{verdict_chip("INCONCLUSIVE")}</li>
</ol>
<p class="note">The first rule that matches decides. Uncertainty is a paired event-level diagnostic: event-cluster bootstrap,
clusters = release dates, 2,000 resamples, 80% interval, seed 20261205.</p></div>
<div data-reveal><div class="expect"><span class="badge" style="border-color:rgba(250,178,25,.45);color:#f7d98f">Expected result</span>
<p class="big">With about 11 test events per policy, INCONCLUSIVE is the expected verdict.</p>
<p>Unless effects are large, a sample this small cannot separate skill from luck, and the desk is built to say exactly that.</p>
<p>No significance language, no annualized Sharpe ratios, no generalization beyond the tested sample.</p></div>
<div class="card lang"><h3>Language rules for this page</h3><ul>
<li>“Profitable” only with an EFFECT ABOVE δ verdict, with sample size, period and fill assumptions.</li>
<li>Historical results are called historical simulation; prospective results are reported separately.</li>
<li>Synthetic fixtures, inferred timing and incomplete marks are labeled where they appear.</li>
<li>A pass-only or losing run is reported as such.</li></ul></div></div>
</div>
</div></section>

<section id="results"><div class="wrap">
<div class="sec-head" data-reveal><p class="eyebrow">Results</p>
<h2>{"Scorecard, straight from the evaluator." if res["kind"] == "run" else "Mechanics first. Economics only after."}</h2>
<p class="lede">{"Rendered from " + esc(run_label) + "/scorecard.json. Funnel, accounts, verdicts and NAV paths are copied from the evaluator, not recomputed." if res["kind"] == "run" else "The sealed historical run has not been scored into this draft yet. Until it is, this section shows the WF-0 fixture, clearly labeled."}</p></div>
{results_html(res)}
</div></section>

<section id="media"><div class="wrap">
<div class="sec-head" data-reveal><p class="eyebrow">Media</p><h2>Watch it, then look closer.</h2>
<p class="lede">A silent walkthrough generated from this page and the WF-0 fixture, plus screenshots{" of the read-only replay inspector and" if any(f.startswith("inspector") for f, _ in shots) else " of"} the page itself.</p></div>
<div class="videos{" two" if demo_exists and video_exists else ""}" id="videos">{"".join(vids)}</div>
<div class="gallery">{gallery}</div>
</div></section>

<section id="built"><div class="wrap">
<div class="team">
<div data-reveal><p class="eyebrow">Team</p><h2>{esc(team)}</h2>
<ul class="members">{members}</ul>
<p class="t2" style="margin-top:22px;font-size:15px">Plus a crew of coding agents working disjoint tickets (contracts, data,
research, models, policies, state, execution, evaluation, CLI, inspector, CI and adversarial QA), with humans spot-checking.</p>
{f'<p style="margin-top:22px"><a class="btn" href="{esc(repo)}" rel="noopener noreferrer">{esc(repo.replace("https://", ""))}</a></p>' if repo.startswith("https://") else ""}
</div>
<div data-reveal><p class="eyebrow">Built with</p><div class="tools">{tools}</div>
<div class="grid g2 sponsors">{sponsor_cards(content, active, have_run)}</div></div>
</div>
</div></section>
</main>
<footer><div class="wrap"><span>Historical simulation only. No real orders exist in any code path. Not investment advice.</span>
<span>Built {esc(built_on)}{" · run " + esc(run_label) if run_label else " · WF-0 fixture"}</span></div></footer>
<div class="tip" id="tip" role="tooltip" hidden></div>
<dialog class="lb" id="lightbox" aria-label="Screenshot"><img alt=""><div class="lb-bar"><span class="lb-cap"></span>
<button class="btn lb-close" type="button">Close</button></div></dialog>
<script>{js}</script>
</body>
</html>
"""


# =============================================================================================== headless Chrome (CDP over pipe)


class Chrome:
    """Minimal DevTools client over --remote-debugging-pipe: no TCP port is ever opened."""

    def __init__(self, binary: str = CHROME):
        self.tmp = tempfile.mkdtemp(prefix="site-chrome-")
        r_cmd, w_cmd = os.pipe()
        r_res, w_res = os.pipe()

        def child_fds():  # runs in the child: Chrome reads commands on fd 3, writes replies on fd 4
            a, b = os.dup(r_cmd), os.dup(w_res)
            os.dup2(a, 3)
            os.dup2(b, 4)
            os.set_inheritable(3, True)
            os.set_inheritable(4, True)

        args = [binary, "--headless=new", "--remote-debugging-pipe", f"--user-data-dir={self.tmp}", "--no-first-run",
                "--no-default-browser-check", "--disable-background-networking", "--disable-component-update",
                "--disable-extensions", "--disable-sync", "--hide-scrollbars", "--mute-audio", "--force-color-profile=srgb",
                "--disable-features=Translate,MediaRouter,OptimizationHints", "--metrics-recording-only", "about:blank"]
        self.proc = subprocess.Popen(args, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                     stderr=subprocess.DEVNULL, preexec_fn=child_fds, close_fds=False)
        os.close(r_cmd)
        os.close(w_res)
        self.w, self.r = w_cmd, r_res
        self.buf = b""
        self.mid = 0
        self.events: list[dict] = []

    def _read(self, timeout: float) -> dict:
        end = time.time() + timeout
        while b"\0" not in self.buf:
            rem = end - time.time()
            if rem <= 0:
                raise TimeoutError("chrome did not answer")
            ready, _, _ = select.select([self.r], [], [], rem)
            if ready:
                chunk = os.read(self.r, 1 << 20)
                if not chunk:
                    raise RuntimeError("chrome closed the pipe")
                self.buf += chunk
        msg, _, self.buf = self.buf.partition(b"\0")
        return json.loads(msg)

    def send(self, method: str, params: dict | None = None, session: str | None = None, timeout: float = 30) -> dict:
        self.mid += 1
        mid = self.mid
        msg = {"id": mid, "method": method, "params": params or {}}
        if session:
            msg["sessionId"] = session
        data = json.dumps(msg).encode() + b"\0"
        while data:
            n = os.write(self.w, data)
            data = data[n:]
        while True:
            m = self._read(timeout)
            if m.get("id") == mid:
                if "error" in m:
                    raise RuntimeError(f"{method}: {m['error']}")
                return m.get("result", {})
            self.events.append(m)

    def wait_event(self, name: str, session: str, timeout: float = 30) -> None:
        end = time.time() + timeout
        while True:
            for i, e in enumerate(self.events):
                if e.get("method") == name and e.get("sessionId") == session:
                    del self.events[i]
                    return
            self.events.append(self._read(max(0.1, end - time.time())))

    def page(self, w: int, h: int, dpr: float = 1, mobile: bool = False) -> tuple[str, str]:
        tid = self.send("Target.createTarget", {"url": "about:blank"})["targetId"]
        sid = self.send("Target.attachToTarget", {"targetId": tid, "flatten": True})["sessionId"]
        self.send("Page.enable", {}, sid)
        self.metrics(sid, w, h, dpr, mobile)
        return tid, sid

    def metrics(self, sid: str, w: int, h: int, dpr: float = 1, mobile: bool = False) -> None:
        self.send("Emulation.setDeviceMetricsOverride", {"width": w, "height": h, "deviceScaleFactor": dpr,
                                                         "mobile": mobile}, sid)

    def goto(self, sid: str, url: str, settle: float = 0.25) -> None:
        self.events = [e for e in self.events if e.get("method") != "Page.loadEventFired"]
        self.send("Page.navigate", {"url": url}, sid)
        self.wait_event("Page.loadEventFired", sid, 30)
        self.eval(sid, "document.fonts ? document.fonts.ready.then(() => true) : true", True)
        time.sleep(settle)

    def eval(self, sid: str, expr: str, await_promise: bool = False):
        r = self.send("Runtime.evaluate", {"expression": expr, "returnByValue": True, "awaitPromise": await_promise}, sid)
        return (r.get("result") or {}).get("value")

    def shot(self, sid: str, path: Path, clip: dict | None = None) -> None:
        params: dict = {"format": "png", "captureBeyondViewport": bool(clip)}
        if clip:
            params["clip"] = {**clip, "scale": 1}
        data = self.send("Page.captureScreenshot", params, sid, timeout=90)["data"]
        path.write_bytes(base64.b64decode(data))

    def close_target(self, tid: str) -> None:
        try:
            self.send("Target.closeTarget", {"targetId": tid}, timeout=10)
        except Exception:  # noqa: BLE001
            pass

    def close(self) -> None:
        try:
            self.send("Browser.close", timeout=5)
        except Exception:  # noqa: BLE001
            pass
        try:
            self.proc.wait(timeout=8)
        except subprocess.TimeoutExpired:
            self.proc.kill()
            self.proc.wait(timeout=5)
        for fd in (self.w, self.r):
            try:
                os.close(fd)
            except OSError:
                pass
        shutil.rmtree(self.tmp, ignore_errors=True)


def uri(p: Path) -> str:
    return p.resolve().as_uri()


def capture_site(chrome: Chrome, index: Path, screens: Path) -> list[tuple[str, str]]:
    shots: list[tuple[str, str]] = []
    tid, sid = chrome.page(1440, 900)
    try:
        chrome.goto(sid, uri(index) + "?shot=1")
        chrome.shot(sid, screens / "hero.png")
        shots.append(("hero.png", "Hero: the pitch, the mandate, and one synthetic decision"))
        chrome.goto(sid, uri(index) + "?shot=1&nav=0")
        for sec, cap in (("bet", "The problem and the bet: two windows the literature points to"),
                         ("architecture", "Architecture and the information boundary"),
                         ("honesty", "Honesty by design: the ordered verdict rubric"),
                         ("results", "Results (WF-0 fixture until the sealed run is scored)")):
            rect = chrome.eval(sid, f"(() => {{ const r = document.getElementById('{sec}').getBoundingClientRect();"
                                    f" return [r.top + window.scrollY, r.height]; }})()")
            if not rect:
                continue
            y, h = rect
            chrome.shot(sid, screens / f"{sec}.png", {"x": 0, "y": y, "width": 1440, "height": min(h, 2600)})
            shots.append((f"{sec}.png", cap))
        for k, cap in ((4, "One decision: V and L per arm at 15:45"), (6, "One decision: the deadline-inclusive fill at 15:47"),
                       (9, "One decision: journal lines and cash after each")):
            chrome.goto(sid, uri(index) + f"?shot=1&step={k}")
            chrome.eval(sid, f"(() => {{ const s = document.querySelectorAll('.step')[{k}];"
                             f" window.scrollTo(0, s.getBoundingClientRect().top + window.scrollY - 160); return 1; }})()")
            time.sleep(0.2)
            name = f"timeline-step{k + 1}.png"
            chrome.shot(sid, screens / name)
            shots.append((name, cap))
        chrome.metrics(sid, 390, 844, 2, True)
        chrome.goto(sid, uri(index) + "?shot=1")
        chrome.shot(sid, screens / "mobile-hero.png")
        shots.append(("mobile-hero.png", "Responsive: the hero at 390 px"))
        chrome.eval(sid, "(() => { const s = document.getElementById('decision'); "
                         "window.scrollTo(0, s.getBoundingClientRect().top + window.scrollY + 300); return 1; })()")
        time.sleep(0.2)
        chrome.shot(sid, screens / "mobile-timeline.png")
        shots.append(("mobile-timeline.png", "Responsive: the timeline on a phone"))
    finally:
        chrome.close_target(tid)
    return shots


def capture_inspector(chrome: Chrome, run_dir: Path, screens: Path, work: Path) -> list[tuple[str, str, Path]]:
    """Screenshot the read-only inspector if ui.inspector.build_inspector exists. Returns (file, caption, tall_png)."""
    if str(ROOT) not in sys.path:
        sys.path.insert(0, str(ROOT))
    try:
        from ui.inspector import build_inspector  # type: ignore
    except Exception as exc:  # noqa: BLE001
        log(f"inspector not available ({type(exc).__name__}); skipping inspector screenshots")
        return []
    out_dir = work / "inspector"
    try:
        index = Path(build_inspector(run_dir, out_dir))
    except Exception as exc:  # noqa: BLE001
        log(f"inspector build failed ({type(exc).__name__}: {exc}); skipping inspector screenshots")
        return []
    pages = [(index, "inspector-index.png", "Inspector: run card, files and opportunities")]
    if (out_dir / "portfolio.html").exists():
        pages.append((out_dir / "portfolio.html", "inspector-portfolio.png", "Inspector: portfolio NAV, ROI and completeness"))
    opps = sorted(out_dir.glob("opp-*.html"))
    if opps:
        pages.append((opps[0], "inspector-opportunity.png", "Inspector: one opportunity, clock to journal"))
    res = []
    tid, sid = chrome.page(1440, 900)
    try:
        for pth, name, cap in pages:
            chrome.metrics(sid, 1440, 900)
            chrome.goto(sid, uri(pth))
            chrome.shot(sid, screens / name)
            tall = work / f"tall-{name}"
            chrome.metrics(sid, 1920, 1400)
            chrome.goto(sid, uri(pth))
            chrome.shot(sid, tall)
            res.append((name, cap, tall))
    finally:
        chrome.close_target(tid)
    return res


# =============================================================================================== video


FIT_JS = ("<script>(function(){var v=document.querySelector('.fr-viz');if(!v)return;v.style.zoom=1;"
          "var h=v.getBoundingClientRect().height;v.style.zoom=Math.min(1.6,660/h,940/600);})();</script>")


def frame_doc(body: str, css: str, w: int = W, h: int = H, extra_cls: str = "") -> str:
    return (f'<!doctype html><html lang="en" class="js shot" style="width:{w}px;height:{h}px"><head><meta charset="utf-8">'
            f"<style>{css}</style></head><body class=\"{extra_cls}\" style=\"width:{w}px;height:{h}px\">{body}{FIT_JS}"
            f"</body></html>")


def rail_html(steps: list[dict], active: int) -> str:
    return '<div class="rail">' + "".join(
        f'<span class="rail-node{" active" if i == active else " done" if i < active else ""}">{esc(s["rail"])}</span>'
        for i, s in enumerate(steps)) + "</div>"


def build_frames(m: WF0, steps: list[dict], content: dict, res: dict, active: set[str], work: Path,
                 inspector: list[tuple[str, str, Path]], chrome: Chrome) -> list[dict]:
    css = read_text(SRC / "style.css") + read_text(SRC / "frame.css")
    clips: list[dict] = []
    top = (f'<div class="fr-top"><span class="crumb">{BRAND}{esc(content.get("project", ""))} · '
           f'{esc(content.get("team", ""))}</span>{{badge}}</div>')
    syn = '<span class="badge synthetic">WF-0 · synthetic fixture</span>'

    def still(name: str, body: str, dur: float) -> None:
        p = work / f"{name}.html"
        p.write_text(frame_doc(f'<div class="fr">{body}</div>', css), encoding="utf-8")
        clips.append({"kind": "still", "html": p, "png": work / f"{name}.png", "dur": dur})

    def pan(name: str, content_html: str | None, img: Path | None, cw: int, chh: int, title: str, cap: str, dur: float,
            badge: str = "") -> None:
        band = work / f"{name}-band.html"
        band.write_text(frame_doc(f'<div class="band"><div><div class="bt">{esc(title)}</div><div class="bc">{esc(cap)}</div></div>'
                                  f'{badge}</div>', css, W, 200), encoding="utf-8")
        item = {"kind": "pan", "band_html": band, "band_png": work / f"{name}-band.png", "dur": dur}
        if content_html is not None:
            ch = work / f"{name}-content.html"
            ch.write_text(frame_doc(f'<div class="panw" style="width:{cw}px;height:{chh}px">{content_html}</div>', css, cw, chh),
                          encoding="utf-8")
            item.update(content_html=ch, content_png=work / f"{name}-content.png", cw=cw, chh=chh)
        else:
            item.update(content_png=img, cw=None, chh=None)
        clips.append(item)

    team = esc(content.get("team", ""))
    still("00-title", f'<div class="fr-grid-bg"></div><div class="fr-center"><p class="eyebrow">{team} · '
          f'{esc(content.get("event", ""))}</p><h1>Autonomous<br><span class="grad">Earnings-Options Desk</span></h1>'
          f'<p class="pitch">{esc(content.get("pitch", ""))}</p><div class="meta"><span class="badge accent">Historical replay · '
          f'simulated fills</span><span class="badge">No real orders in any code path</span></div></div>', 4.2)
    still("01-bet", top.replace("{badge}", '<span class="badge">The problem and the bet</span>') +
          f'<div class="fr-sec"><h2>Straddles usually lose. Two windows might not.</h2><p class="lede">Held through earnings, '
          f'the median straddle return was −17.69% (mean 0.48%, not significant). The literature points to a run-up window '
          f'(about 3.34% average, gross) and to buying only when history says the implied move is cheap (14.20% per quarter '
          f'long–short, gross). The desk tests both, after the full spread.</p><div class="body"><div class="card fr-zoom-s" '
          f'style="width:1380px">{windows_svg()}</div><div class="tiles fr-zoom-s" style="margin-top:30px;width:1380px">'
          f'<div class="tile"><div class="v">−17.69%</div><div class="l">median straddle return held through earnings, gross '
          f'(Milian)</div></div><div class="tile"><div class="v">≈3.34%</div><div class="l">average ATM straddle return from '
          f'three days before through the announcement date, gross (Gao, Xing &amp; Zhang)</div></div><div class="tile">'
          f'<div class="v">14.20%</div><div class="l">per quarter, long–short on historical minus implied move, gross '
          f'(Milian)</div></div><div class="tile"><div class="v">$0.70</div><div class="l">per contract per side, full spread '
          f'crossed: what the desk pays</div></div></div></div></div>', 6.5)
    for s in steps:
        dur = 5.2 if s["i"] == len(steps) - 1 else 4.0
        still(f"1{s['i']:02d}-step", top.replace("{badge}", syn) +
              f'<div class="fr-left"><div class="fr-clock">{esc(s["clock"])}</div><div class="fr-date">{esc(s["date"])} · ET</div>'
              f'<span class="fr-tag">{esc(s["tag"])}</span><div class="fr-title">{esc(s["title"])}</div>'
              f'<div class="fr-cap">{esc(s["caption"])}</div></div>'
              f'<div class="fr-count">Step {s["i"] + 1} of {len(steps)}</div>'
              f'<div class="fr-right"><div class="card"><div class="fr-viz">{s["viz"]}</div></div></div>'
              f'<div class="fr-rail">{rail_html(steps, s["i"])}</div>', dur)
    pan("20-arch", f'<div style="padding:40px 60px 0"><div class="card" style="padding:26px">{arch_svg(active)}</div></div>',
        None, 2112, 1188, "Decisions never see outcomes", "AsOf view in, sealed journal out. Sponsor services plug in at "
        "existing ports, each behind a flag.", 7.0, '<span class="badge">Architecture</span>')
    rules = "".join(f'<li class="rule"><span class="n">{n}</span><span class="c">{esc(c)}</span>{verdict_chip(v)}</li>' for n, c, v in [
        (1, "A required mark is missing in either compared arm", "INCOMPLETE"),
        (2, "Fewer than 5 closed positions in either compared arm", "INCONCLUSIVE"),
        (3, "Diagnostic upper bound below δ", "NO ECONOMICALLY MEANINGFUL EDGE"),
        (4, "Lower bound above δ, arm ROI above zero, sign stable", "EFFECT ABOVE δ"),
        (5, "Point at or above δ, lower bound above zero, sign stable", "POSITIVE EFFECT (diagnostic)"),
        (6, "Anything else", "INCONCLUSIVE")])
    still("30-honesty", top.replace("{badge}", '<span class="badge">Honesty by design</span>') +
          f'<div class="fr-sec"><h2>An ordered rubric, frozen before unsealing.</h2><div class="body" style="display:grid;'
          f'grid-template-columns:1.25fr .75fr;gap:48px;align-items:start"><ol class="rules fr-zoom-s">{rules}</ol>'
          f'<div class="expect fr-zoom-s"><p class="big">With about 11 test events per policy, INCONCLUSIVE is the expected '
          f'verdict.</p><p>Point-in-time sources, a sealed test block, full-spread fills and every pass explained. '
          f'“Profitable” is reserved for EFFECT ABOVE δ.</p></div></div></div>', 6.0)
    fun = res["funnel"][0] if res["funnel"] else ("", [])
    badge = ('<span class="badge synthetic">Fixture mechanics · not a backtest result</span>' if res["banner"][0] == "synthetic"
             else '<span class="badge accent">Historical simulation</span>')
    still("40-results", top.replace("{badge}", badge) +
          f'<div class="fr-sec"><h2>{"Results: the scorecard" if res["kind"] == "run" else "Results: mechanics first"}</h2>'
          f'<div class="body" style="display:grid;grid-template-columns:1fr 1fr;gap:40px"><div class="card fr-zoom-s">'
          f'<h3>Population funnel</h3><p class="note">{esc(fun[0])}</p>{funnel_html(fun[1])}</div><div class="card fr-zoom-s">'
          f'<h3>Economic ROI per account</h3>{roi_bars(res["bars"], 600)}<div style="margin-top:14px">'
          f'{hyp_html(res["hyps"][:2])}</div></div></div><div class="tiles fr-zoom-s" style="margin-top:24px;width:1380px">'
          + "".join(f'<div class="tile"><div class="v">{esc(v)}</div><div class="l">{esc(k)}</div></div>' for k, v in res["tiles"])
          + '</div></div>', 6.5)
    for name, cap, tall in inspector:
        pan(f"50-{name[:-4]}", None, tall, 0, 0, "Read-only replay inspector", cap, 5.0,
            '<span class="badge">Inspector</span>')
    repo = esc(str(content.get("repo", "")).replace("https://", ""))
    still("90-close", f'<div class="fr-grid-bg"></div><div class="fr-center"><p class="eyebrow">{team}</p>'
          f'<h1 style="font-size:92px">An honest <span class="grad">INCONCLUSIVE</span><br>beats a mislabeled profit.</h1>'
          f'<p class="pitch">Point-in-time replay · deterministic money · sealed evaluation · every pass explained.</p>'
          f'<div class="meta"><span class="badge accent">{repo}</span><span class="badge">Historical simulation only</span></div></div>', 4.8)

    # render
    tid, sid = chrome.page(W, H)
    try:
        for c in clips:
            if c["kind"] == "still":
                chrome.metrics(sid, W, H)
                chrome.goto(sid, uri(c["html"]), 0.15)
                chrome.shot(sid, c["png"])
            else:
                chrome.metrics(sid, W, 200)
                chrome.goto(sid, uri(c["band_html"]), 0.1)
                chrome.shot(sid, c["band_png"])
                if c.get("content_html"):
                    chrome.metrics(sid, c["cw"], c["chh"])
                    chrome.goto(sid, uri(c["content_html"]), 0.15)
                    chrome.shot(sid, c["content_png"])
    finally:
        chrome.close_target(tid)
    return clips


def encode_video(clips: list[dict], out: Path, xf: float = 0.6) -> None:
    total = sum(c["dur"] for c in clips) - xf * (len(clips) - 1)
    if total > 75:  # keep it inside the 45-75 s brief by shortening the middle clips
        k = (75 - clips[0]["dur"] - clips[-1]["dur"] + xf * (len(clips) - 1)) / sum(c["dur"] for c in clips[1:-1])
        for c in clips[1:-1]:
            c["dur"] = round(c["dur"] * k, 2)
    args = [FFMPEG, "-y", "-hide_banner", "-loglevel", "error"]
    fg, idx = [], 0
    for n, c in enumerate(clips):
        d = f"{c['dur']:.3f}"
        if c["kind"] == "still":
            args += ["-loop", "1", "-framerate", str(FPS), "-t", d, "-i", str(c["png"])]
            fg.append(f"[{idx}:v]scale={W}:{H}:flags=lanczos,setsar=1,format=yuv420p,fps={FPS},settb=AVTB[v{n}]")
            idx += 1
        else:
            args += ["-loop", "1", "-framerate", str(FPS), "-t", d, "-i", str(c["content_png"]),
                     "-loop", "1", "-framerate", str(FPS), "-t", d, "-i", str(c["band_png"])]
            ease = f"(0.5-0.5*cos(PI*t/{d}))"
            fg.append(f"[{idx}:v]scale=w='max({W},iw)':h=-2:flags=lanczos,crop=w={W}:h=880:"
                      f"x='(iw-{W})*{ease}':y='(ih-880)*{ease}',setsar=1[c{n}];"
                      f"[{idx + 1}:v]scale={W}:200,setsar=1[b{n}];[c{n}][b{n}]vstack=inputs=2,format=yuv420p,fps={FPS},"
                      f"settb=AVTB[v{n}]")
            idx += 2
    prev, offset = "v0", 0.0
    for n in range(1, len(clips)):
        offset += clips[n - 1]["dur"] - xf
        lab = f"x{n}" if n < len(clips) - 1 else "out"
        fg.append(f"[{prev}][v{n}]xfade=transition=fade:duration={xf}:offset={offset:.3f}[{lab}]")
        prev = lab
    args += ["-filter_complex", ";".join(fg), "-map", "[out]", "-c:v", "libx264", "-preset", "medium", "-tune",
             "stillimage", "-crf", "20", "-pix_fmt", "yuv420p", "-r", str(FPS), "-movflags", "+faststart", "-an", str(out)]
    subprocess.run(args, check=True, timeout=300)


def probe(path: Path) -> dict:
    r = subprocess.run([FFPROBE, "-v", "error", "-select_streams", "v:0", "-show_entries",
                        "stream=codec_name,width,height,pix_fmt,r_frame_rate:format=duration", "-of", "json", str(path)],
                       capture_output=True, text=True, timeout=60)
    return json.loads(r.stdout or "{}")


# =============================================================================================== safety checks


def safety_scan(index: Path) -> list[str]:
    text = read_text(index)
    problems = []
    try:
        if str(ROOT) not in sys.path:
            sys.path.insert(0, str(ROOT))
        from desk.contracts.env import SECRET_VARS  # type: ignore
        names = set(SECRET_VARS) | set(SECRET_FALLBACK)
    except Exception:  # noqa: BLE001
        names = set(SECRET_FALLBACK)
    for n in sorted(names):
        v = os.environ.get(n)
        if v and len(v) >= 8 and v in text:
            problems.append(f"secret value of {n} appears in the page")
    if EMAIL_RE.search(re.sub(r"<script>.*?</script>", "", text, flags=re.S)):
        problems.append("something that looks like an email address appears in the page")
    for pat, why in ((r'\bsrc=["\']?(?:https?:)?//', "external src"), (r"url\(\s*['\"]?(?:https?:)?//", "external url()"),
                     (r"@import", "@import"), (r'<link[^>]+rel=["\']?stylesheet', "external stylesheet"),
                     (r'<link[^>]+rel=["\']?(?:preconnect|dns-prefetch|preload|prefetch)', "resource hint"),
                     (r"\bfetch\(|XMLHttpRequest|WebSocket|EventSource|navigator\.sendBeacon", "network API in script")):
        if re.search(pat, text):
            problems.append(f"possible external request: {why}")
    return problems


# =============================================================================================== main


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--run", type=Path, help="run directory with scorecard.json (optional)")
    ap.add_argument("--out", type=Path, default=SITE / "dist")
    ap.add_argument("--no-shots", action="store_true", help="skip screenshots (and the video)")
    ap.add_argument("--no-video", action="store_true", help="skip the walkthrough video")
    ap.add_argument("--keep-frames", action="store_true", help="keep the temporary frame directory for debugging")
    args = ap.parse_args(argv)
    t_start = time.time()
    out: Path = args.out.resolve()
    assets, screens = out / "assets", out / "assets" / "screens"
    screens.mkdir(parents=True, exist_ok=True)
    for old in screens.glob("*.png"):
        old.unlink()

    content = load_content()
    m = WF0(json.loads(read_text(WF0_PATH)))
    for w in m.warnings:
        log(f"WARNING WF-0 re-derivation: {w}")
    steps = build_steps(m)

    run_dir = args.run.resolve() if args.run else None
    if run_dir and not run_dir.is_dir():
        raise SystemExit(f"run directory not found: {run_dir}")
    res, active, run_label = results_fixture(m), set(), None
    if run_dir:
        run_label = run_dir.name
        card_path = run_dir / "scorecard.json"
        if card_path.exists():
            res = results_from_scorecard(json.loads(read_text(card_path)), run_dir)
            log(f"results from {card_path}")
        else:
            log(f"{card_path} not found; rendering WF-0 fixture results")
        rc = run_dir / "run.json"
        if rc.exists():
            try:
                sp = (json.loads(read_text(rc)).get("sponsors") or {})
                active = {k for k, v in sp.items() if isinstance(v, dict) and v.get("active")}
            except (json.JSONDecodeError, AttributeError):
                active = set()

    index = out / "index.html"
    walkthrough = assets / "walkthrough.mp4"
    demo_exists = (assets / "demo.mp4").exists()

    def write_page(shots: list[tuple[str, str]], video: bool) -> None:
        index.write_text(page(content, m, steps, res, shots, active, run_dir is not None, run_label, demo_exists, video),
                         encoding="utf-8")

    write_page([], walkthrough.exists())
    shots: list[tuple[str, str]] = []
    if not args.no_shots:
        work = Path(tempfile.mkdtemp(prefix="site-frames-"))
        chrome = Chrome()
        try:
            shots = capture_site(chrome, index, screens)
            insp = capture_inspector(chrome, run_dir, screens, work) if run_dir else []
            shots += [(f, c) for f, c, _ in insp]
            log(f"{len(shots)} screenshots in {screens}")
            if not args.no_video:
                clips = build_frames(m, steps, content, res, active, work, insp, chrome)
                shutil.copyfile(clips[0]["png"], assets / "walkthrough-poster.png")
                chrome.close()
                tmp_mp4 = work / "walkthrough.mp4"
                encode_video(clips, tmp_mp4)
                shutil.move(str(tmp_mp4), walkthrough)
                info = probe(walkthrough)
                st = (info.get("streams") or [{}])[0]
                log(f"video {walkthrough}: {float(info['format']['duration']):.1f} s, {st.get('width')}x{st.get('height')}, "
                    f"{st.get('codec_name')} {st.get('pix_fmt')} {st.get('r_frame_rate')}")
        finally:
            chrome.close()
            if args.keep_frames:
                log(f"frames kept in {work}")
            else:
                shutil.rmtree(work, ignore_errors=True)
    write_page(shots, walkthrough.exists())
    problems = safety_scan(index)
    for p_ in problems:
        log(f"SAFETY: {p_}")
    log(f"wrote {index} ({index.stat().st_size // 1024} KiB) in {time.time() - t_start:.0f} s")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
