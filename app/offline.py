"""Offline voice notes: recorded on a dead route, queued in IndexedDB, synced when the network returns.

The note is understood by Gemini (audio in, function calls out) and applied through the same tools
and policy as the live agent, using the GPS captured when the note was recorded. Money and policy
actions still become supervisor approvals; everything else is applied with the usual undo window.
"""
from __future__ import annotations

import json
import time
from typing import Any

from . import tools
from .events import BUS
from .store import STORE
from .tools import Ctx, call_tool

OFFLINE_PROMPT = tools.SYSTEM_PROMPT + """
This is an OFFLINE voice note recorded earlier without network. There is no live conversation:
do not ask questions. Call the tools needed to resolve the exception directly (confirmed is not needed),
then reply with one short sentence in the rider's language summarising what was done or what is pending.
If the note is unclear, call no write tool and say what is missing."""

_OFFLINE_TOOLS = {"get_shipment", "check_rider_location", "get_delivery_slots", "contact_customer", "reschedule_delivery",
                  "mark_customer_unavailable", "start_return", "file_damage_claim", "settle_cod"}


def process_note(audio: bytes | None, mime: str, text: str | None, lat: float | None, lng: float | None,
                 recorded_at: float | None, note_id: str) -> dict[str, Any]:
    from .live_agent import gemini_mode, make_client

    ctx = Ctx(session_id=f"offline-{note_id}", channel="offline")
    saved = dict(STORE.rider)
    if lat is not None and lng is not None:
        STORE.set_gps(lat, lng)  # judge the fake-attempt guard by where the rider was when recording
    t0 = time.perf_counter()
    try:
        if gemini_mode() == "sim":
            return _sim(ctx, text or "", note_id, t0)
        from google.genai import types

        client = make_client()
        decls = [types.FunctionDeclaration(**d) for d in tools.DECLARATIONS if d["name"] in _OFFLINE_TOOLS]
        cfg = types.GenerateContentConfig(system_instruction=OFFLINE_PROMPT, tools=[types.Tool(function_declarations=decls)],
                                          automatic_function_calling=types.AutomaticFunctionCallingConfig(disable=True), temperature=0.1)
        parts = [types.Part(text=f"Voice note recorded at {time.strftime('%H:%M', time.localtime(recorded_at or time.time()))}.")]
        if audio:
            parts.append(types.Part.from_bytes(data=audio, mime_type=mime or "audio/webm"))
        if text:
            parts.append(types.Part(text=f"Rider said: {text}"))
        contents = [types.Content(role="user", parts=parts)]
        calls: list[dict[str, Any]] = []
        reply = ""
        for _ in range(6):
            resp = client.models.generate_content(model=__import__("os").getenv("TEXT_MODEL", "gemini-2.5-flash"), contents=contents, config=cfg)
            cand = resp.candidates[0].content
            contents.append(cand)
            fcs = [p.function_call for p in cand.parts or [] if p.function_call]
            if not fcs:
                reply = resp.text or ""
                break
            out_parts = []
            for fc in fcs:
                res = call_tool(ctx, fc.name, dict(fc.args or {}))
                calls.append({"name": fc.name, "args": dict(fc.args or {}), "status": res.get("status")})
                out_parts.append(types.Part.from_function_response(name=fc.name, response={"result": res}))
            contents.append(types.Content(role="user", parts=out_parts))
        result = {"note_id": note_id, "reply": reply, "calls": calls, "ms": round((time.perf_counter() - t0) * 1000), "engine": "gemini"}
        BUS.publish({"type": "offline_synced", **result})
        return result
    finally:
        if lat is not None:
            STORE.rider.update({k: saved[k] for k in ("lat", "lng", "location_mode")})


def _sim(ctx: Ctx, text: str, note_id: str, t0: float) -> dict[str, Any]:
    """Keyword fallback for typed offline notes when Gemini is not configured."""
    import re

    t = text.lower()
    ids = re.findall(r"\b\d{4}\b", t)
    calls = []
    reply = "Note saved, but no order number found."
    if ids:
        oid = ids[-1]
        if re.search(r"(damage|toot|tut|broken)", t):
            r = call_tool(ctx, "file_damage_claim", {"order_id": oid, "description": text})
            calls.append({"name": "file_damage_claim", "status": r["status"]})
        elif re.search(r"(ghar pe nahi|not home|unavailable|nahi utha)", t):
            r = call_tool(ctx, "mark_customer_unavailable", {"order_id": oid})
            calls.append({"name": "mark_customer_unavailable", "status": r["status"]})
        else:
            r = {"status": "noted"}
        reply = {"pending_approval": f"#{oid} sent to the supervisor for approval", "done": f"#{oid} updated",
                 "blocked": f"#{oid} blocked: you were not at the address"}.get(r["status"], f"#{oid}: noted")
    result = {"note_id": note_id, "reply": reply, "calls": calls, "ms": round((time.perf_counter() - t0) * 1000), "engine": "rules"}
    BUS.publish({"type": "offline_synced", **result})
    return result
