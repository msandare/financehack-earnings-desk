"""Prospective sealed forecasts (section 8.6): AVGO 2026-12-09 AMC and COST 2026-12-10 AMC.

Issued with inputs available at issuance (cutoff = issued_at, days before t_f; the horizon is recorded and
these forecasts are never pooled with cohort scores). Each record is serialized canonically to
``$LAKE_ROOT/forecast/prospective/<event>__<source>.json`` and its sha256 appended to ``HASHES.txt``.
Sealing is write-once: re-running returns the existing hash and preserves issued_at (Q26); ``force``
issues a new record that is logged as a re-issue, never silently replacing the first.
IM_f: no OPRA quotes for December exist in the lake (AVGO is not in the Databento lake at all), so IM_f is
recorded as missing (IM_F_MISSING:PROSPECTIVE_NO_QUOTES); nothing is fabricated.
"""
from __future__ import annotations

import json
from datetime import datetime, timezone

import pandas as pd

from . import agent as agent_mod
from .baseline import HistBaseline
from .config import PROSPECTIVE_EVENTS, ForecastConfig
from .data import MoveStore, load_events, session_s_n, t_f_for
from .record import MoveForecast, canonical_json, sha256_hex
from .runner import baseline_payload
from .tools import Toolbox
from .youcom import make_youcom_tools


def _prospective_rows(cfg: ForecastConfig, event_ids: list[str] | None) -> list[dict]:
    ev = load_events(cfg)
    rows = []
    for eid, tk, rel, cls in PROSPECTIVE_EVENTS:
        if event_ids and eid not in event_ids:
            continue
        hit = ev[ev["event_id"] == eid]
        if len(hit):
            r = hit.iloc[0]
            s, n, cls = pd.Timestamp(r["S"]).date(), pd.Timestamp(r["N"]).date(), r["planned_class"]
        else:
            s, n = session_s_n(rel, cls)
        rows.append({"event_id": eid, "ticker": tk, "release_date": rel.isoformat(), "planned_class": cls,
                     "S": s.isoformat(), "N": n.isoformat(), "t_f": t_f_for(s)})
    return rows


def seal(cfg: ForecastConfig, f: MoveForecast, force: bool = False) -> dict:
    d = cfg.out_dir / "prospective"
    d.mkdir(parents=True, exist_ok=True)
    path = d / f"{f.event_id}__{f.source}.json"
    if path.exists() and not force:
        body = path.read_text()
        return {"path": str(path), "sha256": sha256_hex(body), "status": "ALREADY_SEALED"}
    if path.exists():
        path.rename(path.with_suffix(f".superseded.{datetime.now(timezone.utc):%Y%m%dT%H%M%S}.json"))
    body = canonical_json(f)
    path.write_text(body)
    h = sha256_hex(body)
    with open(d / "HASHES.txt", "a") as fh:
        fh.write(f"{h}  {path.name}  issued_at={f.issued_at.astimezone(timezone.utc).isoformat()}\n")
    return {"path": str(path), "sha256": h, "status": "SEALED"}


def seal_prospective(cfg: ForecastConfig, event_ids: list[str] | None = None, agent: str = "auto",
                     dry_run: bool = False, force: bool = False, now: datetime | None = None, log=print) -> list[dict]:
    issued_at = (now or datetime.now(timezone.utc)).replace(microsecond=0)
    store = MoveStore.load(cfg)
    hb = HistBaseline(store)
    out = []
    spend = agent_mod.SpendTracker(cfg.max_spend_usd)
    for r in _prospective_rows(cfg, event_ids):
        horizon_h = (r["t_f"] - issued_at).total_seconds() / 3600
        flags = ("IM_F_MISSING:PROSPECTIVE_NO_QUOTES", f"HORIZON_HOURS_TO_T_F={horizon_h:.1f}", "PROSPECTIVE")
        f, inp = hb.forecast(r["event_id"], r["ticker"], issued_at, issued_at=issued_at, im_f=None, extra_flags=flags)
        recs = [f]
        if agent != "off" and not dry_run and agent_mod.agent_available():
            bp = baseline_payload(f, inp)
            ip = {"evidence_id": f"im_f:{r['event_id']}", "im_f": None, "status": "IM_F_MISSING:PROSPECTIVE_NO_QUOTES"}
            tb = Toolbox(cfg, r["ticker"], r["event_id"], issued_at, store, bp, ip)
            tb.extra_tools = make_youcom_tools("prospective", tb.seen_ids, tb.log)
            ev = {**r, "cutoff": issued_at.isoformat(), "issued_at": issued_at,
                  "horizon_note": (f"PROSPECTIVE: issued {horizon_h:.0f} hours before the normal t_f (15:30 ET on S={r['S']}); "
                                   "the stock's moves between now and close(S) are not yet known and are not part of m.")}
            res = agent_mod.run_agent(cfg, ev, tb, bp, ip, None, spend, extra_input_hash=store.content_hash()[:16])
            if res.forecast is not None:
                recs.append(res.forecast)
            log(f"[agent] {r['event_id']}: {res.forecast.status if res.forecast else res.error} cost=${res.cost_usd:.3f}")
        for rec in recs:
            info = {"event_id": rec.event_id, "source": rec.source, "status": rec.status, "issued_at": issued_at.isoformat(),
                    "quantiles": {f"{k:.2f}": str(v) for k, v in rec.quantiles.items()}, "flags": list(rec.flags)}
            if dry_run:
                info.update({"sha256": sha256_hex(canonical_json(rec)), "seal": "DRY_RUN"})
            else:
                s = seal(cfg, rec, force=force)
                info.update({"sha256": s["sha256"], "seal": s["status"], "path": s["path"]})
            log(f"[prospective] {info['event_id']} {info['source']} {info['status']} sha256={info['sha256'][:16]} {info['seal']}")
            out.append(info)
    if not agent_mod.agent_available() and agent != "off":
        log("[agent] NOT_RUN_NO_API_KEY: baseline-only prospective forecasts")
    return out
