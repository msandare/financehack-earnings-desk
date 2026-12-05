"""Optional You.com Search tool (section 22.4), prospective forecasts only. Off unless YDC_API_KEY is set
and the caller enables it (env DESK_YOUCOM=1). Historical use is P1 and is never enabled here.

Admission rule (prospective): results retrieved before issuance are genuinely available, so
available_at = retrieval time; query, response hash and retrieval time are logged. At most 2 calls per
forecast. Failures return SOURCE_UNAVAILABLE (never treated as 'no news').
"""
from __future__ import annotations

import hashlib
import json
import os
import urllib.parse
import urllib.request
from datetime import datetime, timezone

YDC_URL = "https://ydc-index.io/v1/search"
MAX_CALLS = 2

SCHEMA = {"name": "search_web", "strict": True,
          "description": "Live web search (prospective forecasts only; results retrieved now, before issuance).",
          "input_schema": {"type": "object", "properties": {"query": {"type": "string"}},
                           "required": ["query"], "additionalProperties": False}}


def youcom_enabled() -> bool:
    return bool(os.environ.get("YDC_API_KEY")) and os.environ.get("DESK_YOUCOM") == "1"


def make_youcom_tools(mode: str, seen_ids: set, log: list) -> dict:
    if mode != "prospective" or not youcom_enabled():
        return {}
    state = {"calls": 0}

    def search_web(query: str) -> dict:
        if state["calls"] >= MAX_CALLS:
            return {"error": "CALL_LIMIT_REACHED"}
        state["calls"] += 1
        url = YDC_URL + "?" + urllib.parse.urlencode({"query": query, "count": 5})
        req = urllib.request.Request(url, headers={"X-API-Key": os.environ["YDC_API_KEY"]})
        retrieved = datetime.now(timezone.utc).isoformat()
        try:
            with urllib.request.urlopen(req, timeout=20) as r:  # noqa: S310 - fixed https endpoint
                body = r.read()
        except Exception as exc:  # noqa: BLE001
            return {"error": "SOURCE_UNAVAILABLE", "detail": type(exc).__name__}
        h = hashlib.sha256(body).hexdigest()
        log.append({"tool": "search_web", "query": query, "retrieved_at": retrieved, "response_sha256": h})
        try:
            data = json.loads(body)
        except ValueError:
            return {"error": "SOURCE_UNAVAILABLE", "detail": "BAD_JSON"}
        web = (data.get("results") or {}).get("web") or data.get("hits") or []
        out = []
        for i, w in enumerate(web[:5]):
            wid = f"web:{h[:12]}:{i}"
            seen_ids.add(wid)
            out.append({"web_id": wid, "title": w.get("title"), "url": w.get("url"), "page_age": w.get("page_age"),
                        "snippets": (w.get("snippets") or [w.get("description")])[:3], "available_at": retrieved})
        log[-1]["results"] = out          # persisted with the forecast cache so the evidence can be replayed
        return {"retrieved_at": retrieved, "results": out}

    return {"search_web": (SCHEMA, search_web)}
