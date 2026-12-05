"""Prospective sealed forecasts (section 8.6): AVGO-2026Q4 (2026-12-09 AMC) and COST-2027Q1 (2026-12-10 AMC).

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
from dataclasses import replace
from datetime import datetime, timezone

import pandas as pd

from . import agent as agent_mod
from . import claude as claude_mod
from . import gemini as gemini_mod
from .baseline import HistBaseline
from .config import PROSPECTIVE_EVENTS, ForecastConfig
from .data import MoveStore, load_events, session_s_n, t_f_for
from .record import IssuedForecast, canonical_json, from_canonical, sha256_hex, with_id
from .runner import baseline_payload
from .tools import Toolbox
from .youcom import make_youcom_tools


def _prospective_rows(cfg: ForecastConfig, event_ids: list[str] | None) -> list[dict]:
    ev = load_events(cfg)
    rows = []
    for eid, tk, rel, cls, legacy in PROSPECTIVE_EVENTS:
        if event_ids and eid not in event_ids and legacy not in event_ids:
            continue
        hit = ev[ev["event_id"] == eid]
        if not len(hit) and "legacy_event_id" in ev.columns:
            hit = ev[ev["legacy_event_id"] == eid]
        if len(hit):
            r = hit.iloc[0]
            s, n, cls = pd.Timestamp(r["S"]).date(), pd.Timestamp(r["N"]).date(), r["planned_class"]
        else:
            s, n = session_s_n(rel, cls)
        rows.append({"event_id": eid, "legacy_event_id": legacy, "ticker": tk, "release_date": rel.isoformat(), "planned_class": cls,
                     "S": s.isoformat(), "N": n.isoformat(), "t_f": t_f_for(s)})
    return rows


def seal_name(event_id: str, source: str, model_id: str | None = None) -> str:
    """HIST_BASELINE -> <event>__HIST_BASELINE.json; AGENT -> <event>__AGENT_<model_id>.json (one file per model)."""
    return f"{event_id}__{source}.json" if str(source) != "AGENT" else f"{event_id}__AGENT_{model_id}.json"


def seal(cfg: ForecastConfig, f: IssuedForecast, force: bool = False) -> dict:
    d = cfg.out_dir / "prospective"
    d.mkdir(parents=True, exist_ok=True)
    path = d / seal_name(f.event_id, str(f.source), f.model_id)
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


def relabel_sealed(cfg: ForecastConfig, legacy_event_id: str, event_id: str, source: str,
                   now: datetime | None = None) -> dict | None:
    """Re-seal an already-sealed prospective record under a new (opaque) event id as a NEW file.

    The old sealed file is left untouched. The forecast content and ``issued_at`` are the original ones (that is
    when the forecast was issued, with cutoff = issued_at); the relabel is recorded in flags
    (LEGACY_EVENT_ID, RELABEL_OF_SHA256, RESEALED_AT) and in HASHES.txt next to the old hash."""
    d = cfg.out_dir / "prospective"
    old = d / f"{legacy_event_id}__{source}.json"
    new = d / f"{event_id}__{source}.json"
    if new.exists():
        body = new.read_text()
        return {"path": str(new), "sha256": sha256_hex(body), "status": "ALREADY_SEALED"}
    if not old.exists():
        return None
    old_body = old.read_text()
    old_sha = sha256_hex(old_body)
    prev = from_canonical(old_body)
    sealed_at = (now or datetime.now(timezone.utc)).replace(microsecond=0)
    flags = prev.flags + (f"LEGACY_EVENT_ID={legacy_event_id}", f"RELABEL_OF_SHA256={old_sha}",
                          f"RESEALED_AT={sealed_at.isoformat()}")

    f = with_id(IssuedForecast(replace(prev.record, event_id=event_id), flags))
    body = canonical_json(f)
    new.write_text(body)
    h = sha256_hex(body)
    with open(d / "HASHES.txt", "a") as fh:
        fh.write(f"{h}  {new.name}  issued_at={f.issued_at.astimezone(timezone.utc).isoformat()}  "
                 f"sealed_at={sealed_at.isoformat()}  relabel_of={old_sha}  legacy={old.name}\n")
    return {"path": str(new), "sha256": h, "status": "RELABELED", "relabel_of": old_sha}


def prior_youcom_retrievals(cfg: ForecastConfig, event_id: str) -> list[tuple[str, str]]:
    """(response_sha256, retrieved_at) of You.com calls made for earlier AGENT seals of this event (other models)."""
    out = []
    for p in sorted(cfg.cache_dir.glob(f"{event_id}__*.json")):
        try:
            d = json.loads(p.read_text())
        except ValueError:
            continue
        for x in d.get("tool_log") or []:
            if x.get("tool") == "search_web" and x.get("response_sha256"):
                out.append((x["response_sha256"], x["retrieved_at"]))
    return sorted(set(out), key=lambda t: t[1])


def _sealed(cfg: ForecastConfig, event_id: str, source: str, model_id: str | None = None) -> dict | None:
    path = cfg.out_dir / "prospective" / seal_name(event_id, source, model_id)
    if not path.exists():
        return None
    return {"path": str(path), "sha256": sha256_hex(path.read_text()), "status": "ALREADY_SEALED"}


def seal_prospective(cfg: ForecastConfig, event_ids: list[str] | None = None, agent: str = "auto",
                     dry_run: bool = False, force: bool = False, now: datetime | None = None, log=print,
                     provider: str = "auto") -> list[dict]:
    """Per (event, source): already sealed under the current id -> keep; sealed under the legacy id -> relabel
    (new file, original issued_at); otherwise issue now (issued_at = cutoff = now) and seal."""
    issued_at = (now or datetime.now(timezone.utc)).replace(microsecond=0)
    store = MoveStore.load(cfg)
    hb = HistBaseline(store)
    out = []
    prov = agent_mod.choose_provider(provider) if agent != "off" else None
    from .runner import provider_cap
    cap = provider_cap(cfg, prov)
    agent_model = {"gemini": gemini_mod.GEMINI_MODEL_ID, "claude": claude_mod.CLAUDE_MODEL_ID}.get(prov, cfg.model_id)
    spend = agent_mod.SpendTracker(cap)
    sources = ("HIST_BASELINE",) + (("AGENT",) if agent != "off" else ())
    for r in _prospective_rows(cfg, event_ids):
        todo = []
        for src in sources:
            done = None
            if not dry_run and not force:
                done = _sealed(cfg, r["event_id"], src, agent_model if src == "AGENT" else None)
                if done is None and src == "HIST_BASELINE":
                    done = relabel_sealed(cfg, r["legacy_event_id"], r["event_id"], src, now=now)
            if done is not None:
                log(f"[prospective] {r['event_id']} {src} sha256={done['sha256'][:16]} {done['status']}")
                out.append({"event_id": r["event_id"], "source": src, **done})
            else:
                todo.append(src)
        if not todo:
            continue
        horizon_h = (r["t_f"] - issued_at).total_seconds() / 3600
        flags = ("IM_F_MISSING:PROSPECTIVE_NO_QUOTES", f"HORIZON_HOURS_TO_T_F={horizon_h:.1f}", "PROSPECTIVE")
        f, inp = hb.forecast(r["event_id"], r["ticker"], issued_at, issued_at=issued_at, im_f=None, extra_flags=flags)
        recs = [f] if "HIST_BASELINE" in todo else []
        if "AGENT" in todo and not dry_run and prov is not None:
            bp = baseline_payload(f, inp)
            ip = {"evidence_id": f"im_f:{r['event_id']}", "im_f": None, "status": "IM_F_MISSING:PROSPECTIVE_NO_QUOTES"}
            tb = Toolbox(cfg, r["ticker"], r["event_id"], issued_at, store, bp, ip)
            tb.extra_tools = make_youcom_tools("prospective", tb.seen_ids, tb.log)
            ev = {**r, "cutoff": issued_at.isoformat(), "issued_at": issued_at,
                  "horizon_note": (f"PROSPECTIVE: issued {horizon_h:.0f} hours before the normal t_f (15:30 ET on S={r['S']}); "
                                   "the stock's moves between now and close(S) are not yet known and are not part of m.")}
            queries = (f"{r['ticker']} earnings preview {r['release_date']}",
                       f"{r['ticker']} quarterly results expectations guidance analysts")
            if prov == "claude":
                res = claude_mod.run_claude_agent(cfg, ev, tb, None, spend, prospective_queries=queries,
                                                  extra_input_hash=store.content_hash()[:16])
            elif prov == "gemini":
                prior = prior_youcom_retrievals(cfg, r["event_id"])
                xf = (("YOUCOM_REQUERIED",) + tuple(f"YOUCOM_PRIOR_RESPONSE_SHA256={h}@{t}" for h, t in prior)
                      if prior else ())
                res = gemini_mod.run_gemini_agent(cfg, ev, tb, None, spend, prospective_queries=queries,
                                                  extra_input_hash=store.content_hash()[:16], extra_flags=xf)
            else:
                res = agent_mod.run_agent(cfg, ev, tb, bp, ip, None, spend, extra_input_hash=store.content_hash()[:16])
            if res.forecast is not None:
                recs.append(res.forecast)
            log(f"[agent:{prov}] {r['event_id']}: {res.forecast.status if res.forecast else res.error} "
                f"cost=${res.cost_usd:.4f} spent=${spend.spent_usd:.4f}")
        for rec in recs:
            info = {"event_id": rec.event_id, "source": str(rec.source), "status": str(rec.status),
                    "issued_at": issued_at.isoformat(),
                    "quantiles": {k: str(v) for k, v in sorted(rec.quantiles.items())}, "flags": list(rec.flags)}
            if dry_run:
                info.update({"sha256": sha256_hex(canonical_json(rec)), "seal": "DRY_RUN"})
            else:
                s_ = seal(cfg, rec, force=force)
                info.update({"sha256": s_["sha256"], "seal": s_["status"], "path": s_["path"]})
            log(f"[prospective] {info['event_id']} {info['source']} {info['status']} sha256={info['sha256'][:16]} {info['seal']}")
            out.append(info)
    if prov is None and agent != "off":
        log("[agent] NOT_RUN_NO_API_KEY: baseline-only prospective forecasts")
    return out
