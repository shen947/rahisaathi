"""Hub supervisor agent: answers questions about exceptions, riders and approvals.

With credentials it runs on Gemini (Gemini Enterprise Agent Platform / Vertex AI) with function
calling over the operational data; without credentials it falls back to simple keyword analytics.
"""
from __future__ import annotations

import collections
import os
import time
from typing import Any

from .store import STORE

TEXT_MODEL = os.getenv("TEXT_MODEL", "gemini-2.5-flash")


def exceptions_summary(group_by: str = "reason", days: int = 1, reason: str = "") -> dict[str, Any]:
    """Count delivery exceptions in the last N days grouped by 'reason', 'area', 'rider' or 'channel'.
    Optionally filter to one reason (customer_unavailable, wrong_address, damaged_parcel, cod_dispute, customer_refused, rescheduled).
    Also returns average resolution seconds per group."""
    since = time.time() - max(1, int(days)) * 86400
    rows = [h for h in STORE.history if h["ts"] >= since and (not reason or h["reason"] == reason)]
    key = {"reason": "reason", "area": "area", "rider": "rider", "channel": "channel"}.get(group_by, "reason")
    groups: dict[str, list[dict[str, Any]]] = collections.defaultdict(list)
    for r in rows:
        groups[r[key]].append(r)
    out = sorted(({"group": k, "count": len(v), "avg_resolution_s": round(sum(x["resolution_s"] for x in v) / len(v)),
                   "converted_same_day": sum(1 for x in v if x["converted_same_day"])} for k, v in groups.items()),
                 key=lambda d: -d["count"])
    return {"days": days, "total": len(rows), "groups": out}


def approvals_overview() -> dict[str, Any]:
    """Pending and recent supervisor approvals (refunds, COD waivers, high-value returns) with wait times."""
    return {"approvals": [a.public() for a in sorted(STORE.approvals.values(), key=lambda a: -a.created)][:20]}


def live_route_status() -> dict[str, Any]:
    """Status of every order on rider R-07's route today, plus actions taken by the voice agent."""
    return {"rider": STORE.rider, "orders": [s.public() for s in STORE.shipments.values()],
            "actions": [{k: a[k] for k in ("summary", "channel", "undone")} for a in STORE.actions[-20:]]}


HUB_TOOLS = [exceptions_summary, approvals_overview, live_route_status]

HUB_PROMPT = ("You are the RahiSaathi hub assistant for a last-mile delivery hub supervisor in Mumbai. "
              "Answer with numbers from the tools only, in 2-4 short sentences, in the language of the question "
              "(Hinglish is fine). End with one concrete suggestion when useful.")


def answer(question: str) -> dict[str, Any]:
    from .live_agent import gemini_mode, make_client

    t0 = time.perf_counter()
    if gemini_mode() != "sim":
        try:
            from google.genai import types

            resp = make_client().models.generate_content(
                model=TEXT_MODEL, contents=question,
                config=types.GenerateContentConfig(system_instruction=HUB_PROMPT, tools=HUB_TOOLS, temperature=0.2))
            calls = []
            for h in (resp.automatic_function_calling_history or []):
                for p in h.parts or []:
                    if p.function_call:
                        calls.append(p.function_call.name)
            return {"answer": resp.text, "engine": TEXT_MODEL, "tools": calls, "ms": round((time.perf_counter() - t0) * 1000)}
        except Exception as e:  # fall through to the offline analytics
            fallback_note = f" (Gemini unavailable: {e})"
    else:
        fallback_note = ""
    return {**_rules(question), "engine": "rules" + fallback_note, "ms": round((time.perf_counter() - t0) * 1000)}


def _rules(q: str) -> dict[str, Any]:
    ql = q.lower()
    days = 7 if any(w in ql for w in ("week", "hafte", "7")) else 1
    if any(w in ql for w in ("approval", "pending", "refund", "waiver")):
        ap = approvals_overview()["approvals"]
        pend = [a for a in ap if a["status"] == "pending"]
        return {"answer": f"{len(pend)} approvals pending; {len(ap) - len(pend)} decided recently.", "tools": ["approvals_overview"]}
    group = "area" if any(w in ql for w in ("area", "kahan", "where", "jagah")) else "rider" if "rider" in ql else "reason"
    reason = "wrong_address" if "address" in ql else "customer_unavailable" if "unavailable" in ql or "ghar" in ql else ""
    s = exceptions_summary(group, days, reason)
    top = s["groups"][:3]
    parts = ", ".join(f"{g['group']} {g['count']}" for g in top)
    return {"answer": f"Last {days} day(s): {s['total']} exceptions. Top by {group}: {parts}.", "tools": ["exceptions_summary"]}
