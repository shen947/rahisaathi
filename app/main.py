"""RahiSaathi: FastAPI app serving the rider PWA, the hub console, REST APIs and WebSockets."""
from __future__ import annotations

import asyncio
import json
import logging
import os
import time
import uuid
from pathlib import Path

from fastapi import FastAPI, File, Form, HTTPException, Request, UploadFile, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from . import hub_agent, models, offline, tools
from .events import BUS
from .live_agent import RiderSession, gemini_mode
from .store import STORE

logging.basicConfig(level=os.getenv("LOG_LEVEL", "INFO"))
STATIC = Path(__file__).resolve().parent.parent / "static"
ACCESS_CODE = os.getenv("ACCESS_CODE", "")  # optional: protects credits on a public demo link
MAX_UPLOAD = 2_000_000

app = FastAPI(title="RahiSaathi", version="1.0.0")
app.mount("/static", StaticFiles(directory=STATIC), name="static")


@app.on_event("startup")
async def _startup() -> None:
    BUS.bind(asyncio.get_running_loop())


@app.middleware("http")
async def security_headers(request: Request, call_next):
    resp = await call_next(request)
    resp.headers["X-Content-Type-Options"] = "nosniff"
    resp.headers["Referrer-Policy"] = "strict-origin-when-cross-origin"  # map tiles need the origin as Referer
    resp.headers["Permissions-Policy"] = "microphone=(self), camera=(self), geolocation=(self)"
    return resp


def _check_code(code: str | None) -> None:
    if ACCESS_CODE and code != ACCESS_CODE:
        raise HTTPException(401, "access code required")


# ------------------------------------------------------------------ pages
@app.get("/")
async def demo_page():
    return FileResponse(STATIC / "demo.html")


@app.get("/rider")
async def rider_page():
    return FileResponse(STATIC / "index.html")


@app.get("/hub")
async def hub_page():
    return FileResponse(STATIC / "hub.html")


@app.get("/sw.js")
async def sw():
    return FileResponse(STATIC / "sw.js", media_type="application/javascript")


@app.get("/manifest.webmanifest")
async def manifest():
    return FileResponse(STATIC / "manifest.webmanifest", media_type="application/manifest+json")


# ------------------------------------------------------------------ REST
@app.get("/api/health")
async def health():
    mode = gemini_mode()
    live, text = models.chosen("live"), models.chosen("text")
    return {"ok": True, "mode": mode, "access_code": bool(ACCESS_CODE),
            "live_model": live[0] if live else (models.live_candidates()[0][0] if mode != "sim" else None),
            "text_model": text[0] if text else (models.text_candidates()[0][0] if mode != "sim" else None),
            "live_candidates": [m for m, _ in models.live_candidates()] if mode != "sim" else []}


@app.get("/api/state")
async def state():
    with STORE.lock:
        return {
            "rider": STORE.rider,
            "current_stop": STORE.current_stop().order_id,
            "shipments": [{**s.public(), "distance_from_rider_m": int(STORE.rider_distance_m(s))}
                          for s in sorted(STORE.shipments.values(), key=lambda s: s.stop_no)],
            "approvals": [a.public() for a in sorted(STORE.approvals.values(), key=lambda a: -a.created)],
            "actions": [{k: v for k, v in a.items() if k != "before"} for a in STORE.actions[-30:]][::-1],
            "messages": STORE.messages[-20:][::-1],
            "kpis": STORE.kpis(),
            "policy": {"geofence_m": tools.GEOFENCE_M, "auto_refund_limit": tools.AUTO_REFUND_LIMIT,
                       "high_value_return": tools.HIGH_VALUE_RETURN, "undo_window_s": tools.UNDO_WINDOW_S},
        }


class LocationIn(BaseModel):
    mode: str | None = None
    lat: float | None = None
    lng: float | None = None


@app.post("/api/location")
async def set_location(body: LocationIn):
    if body.lat is not None and body.lng is not None:
        STORE.set_gps(body.lat, body.lng)
    else:
        STORE.set_location_mode(body.mode or "at_stop")
    BUS.publish({"type": "location", "rider": STORE.rider})
    return STORE.rider


class PhotoIn(BaseModel):
    order_id: str
    data_url: str


@app.post("/api/photo")
async def photo(body: PhotoIn):
    s = STORE.find(body.order_id)
    if not s:
        raise HTTPException(404, "order not found")
    if not body.data_url.startswith("data:image/") or len(body.data_url) > MAX_UPLOAD:
        raise HTTPException(400, "image too large or invalid")
    s.photo = body.data_url
    BUS.publish({"type": "photo", "order_id": s.order_id})
    return {"ok": True}


@app.get("/api/photo/{order_id}")
async def get_photo(order_id: str):
    s = STORE.find(order_id)
    return {"data_url": s.photo if s else None}


class DecisionIn(BaseModel):
    approve: bool
    note: str = ""


@app.post("/api/approvals/{approval_id}")
async def decide(approval_id: str, body: DecisionIn):
    res = tools.decide_approval(approval_id, body.approve, note=body.note[:200])
    if res.get("status") == "error":
        raise HTTPException(409, res["say"])
    return res


@app.post("/api/undo")
async def undo():
    return tools.call_tool(tools.Ctx(session_id="button", channel="voice"), "undo_last_action", {})


@app.get("/api/hub/stats")
async def hub_stats(days: int = 7):
    by_area = hub_agent.exceptions_summary("area", days)
    by_reason = hub_agent.exceptions_summary("reason", days)
    by_channel = hub_agent.exceptions_summary("channel", days)
    return {"days": days, "by_area": by_area["groups"], "by_reason": by_reason["groups"], "by_channel": by_channel["groups"],
            "total": by_area["total"]}


class AskIn(BaseModel):
    q: str


@app.post("/api/hub/ask")
async def hub_ask(body: AskIn):
    q = body.q.strip()[:500]
    if not q:
        raise HTTPException(400, "empty question")
    return await asyncio.to_thread(hub_agent.answer, q)


@app.post("/api/offline")
async def offline_note(audio: UploadFile | None = File(None), meta: str = Form("{}")):
    m = json.loads(meta or "{}")
    data = await audio.read() if audio else None
    if data and len(data) > 5_000_000:
        raise HTTPException(413, "note too large")
    return await asyncio.to_thread(offline.process_note, data, (audio.content_type if audio else "") or "audio/webm",
                                   m.get("text"), m.get("lat"), m.get("lng"), m.get("recorded_at"), m.get("id") or uuid.uuid4().hex[:6])


@app.post("/api/reset")
async def reset():
    STORE.reset()
    tools._pending.clear()
    BUS.publish({"type": "reset"})
    return {"ok": True}


# ------------------------------------------------------------------ WebSockets
@app.websocket("/ws/rider")
async def ws_rider(ws: WebSocket):
    await ws.accept()
    if ACCESS_CODE and ws.query_params.get("code") != ACCESS_CODE:
        await ws.send_text(json.dumps({"type": "error", "text": "Access code required"}))
        await ws.close()
        return
    await RiderSession(ws).run()


@app.websocket("/ws/events")
async def ws_events(ws: WebSocket):
    await ws.accept()
    q = BUS.subscribe()
    try:
        await ws.send_text(json.dumps({"type": "hello", "recent": BUS.log[-40:]}, default=str))
        while True:
            ev = await q.get()
            await ws.send_text(json.dumps(ev, default=str))
    except (WebSocketDisconnect, RuntimeError):
        pass
    finally:
        BUS.unsubscribe(q)
