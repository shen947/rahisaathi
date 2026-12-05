"""Rider voice session: browser <-> this server <-> Gemini Live API (native audio).

Browser sends 16 kHz mono PCM16 frames (binary WebSocket messages) and small JSON control messages.
Server sends 24 kHz PCM16 audio (binary) plus JSON events: transcripts, interruptions, tool events.

If Gemini credentials are not configured, a rule-based SimAgent drives the same tools from typed
text so the app (tools, approvals, undo, timeline) still works end to end.
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import time
import uuid
from typing import Any

from fastapi import WebSocket, WebSocketDisconnect

from . import tools
from .events import BUS
from .store import STORE
from .tools import Ctx, call_tool

log = logging.getLogger("rahisaathi.live")

VOICE = os.getenv("VOICE_NAME", "Puck")  # male voice: Hindi first-person verbs are gendered, and the prompt uses male forms
MAX_SESSION_S = int(os.getenv("MAX_SESSION_S", "600"))
MAX_CONCURRENT = int(os.getenv("MAX_CONCURRENT_SESSIONS", "4"))
_active = 0


def gemini_mode() -> str:
    """'vertex' (Gemini Enterprise Agent Platform), 'apikey' (Gemini API), or 'sim'."""
    if os.getenv("FORCE_SIM") == "1":
        return "sim"
    if os.getenv("GOOGLE_GENAI_USE_VERTEXAI", "").lower() in ("1", "true") or os.getenv("GOOGLE_CLOUD_PROJECT"):
        return "vertex"
    if os.getenv("GEMINI_API_KEY") or os.getenv("GOOGLE_API_KEY"):
        return "apikey"
    return "sim"


def make_client(location: str | None = None):
    from . import models
    return models.client(location)


NOTE = "System note, not spoken by the rider (never read this label aloud): "


def update_text(ev: dict[str, Any]) -> str | None:
    """Turn a system event into an [UPDATE] message for the agent, if it concerns the rider."""
    if ev.get("type") == "customer_reply":
        return NOTE + f"the customer of order {ev['order_id']} replied on WhatsApp: \"{ev['text']}\" (slot {ev['slot']}). " \
               f"Call reschedule_delivery for that slot without confirmed, then read the read-back to the rider and ask yes or no."
    if ev.get("type") == "approval_decided":
        ap = ev["approval"]
        if ap["status"] == "cancelled":
            return None
        verdict = "APPROVED" if ap["status"] == "approved" else "REJECTED"
        return NOTE + f"the hub supervisor {verdict} {ap['kind'].replace('_', ' ')} of Rs {ap['amount']} for order {ap['order_id']}" + \
               (f" (note: {ap['note']})" if ap.get("note") else "") + f" after {ap['wait_s']} s. Tell the rider in one short sentence."
    return None


def display_text(ev: dict[str, Any]) -> str:
    """Short line for the rider's chat (the agent gets the longer note)."""
    if ev.get("type") == "customer_reply":
        return f"Customer of #{ev['order_id']} replied: \u201c{ev['text']}\u201d"
    ap = ev["approval"]
    return f"Supervisor {ap['status']} the {ap['kind'].replace('_', ' ')} for #{ap['order_id']}."


class RiderSession:
    def __init__(self, ws: WebSocket) -> None:
        self.ws = ws
        self.sid = uuid.uuid4().hex[:8]
        self.ctx = Ctx(session_id=self.sid, channel="voice", evidence=self.evidence)
        self.agent_buf = ""
        self.last_agent_turn = ""
        self.user_buf = ""
        self.closed = False
        self.started = time.time()

    def evidence(self) -> tuple[str, str]:
        """What the agent last asked and what the rider said since: used to verify a spoken read-back."""
        return self.last_agent_turn, self.user_buf

    async def send_json(self, obj: dict[str, Any]) -> None:
        if not self.closed:
            try:
                await self.ws.send_text(json.dumps(obj, default=str))
            except Exception:
                self.closed = True

    async def send_audio(self, data: bytes) -> None:
        if not self.closed:
            try:
                await self.ws.send_bytes(data)
            except Exception:
                self.closed = True

    async def run(self) -> None:
        global _active
        if _active >= MAX_CONCURRENT:
            await self.send_json({"type": "error", "text": "Too many live sessions right now, try again in a minute."})
            await self.ws.close()
            return
        _active += 1
        try:
            mode = gemini_mode()
            await self.send_json({"type": "ready", "session": self.sid, "mode": mode})
            if mode == "sim":
                await SimAgent(self).run()
            else:
                await self.run_live()
        except WebSocketDisconnect:
            pass
        except Exception as e:  # surface errors to the UI instead of a silent drop
            log.exception("session failed")
            await self.send_json({"type": "error", "text": f"Live session error: {e}"})
        finally:
            _active -= 1
            self.closed = True

    # ------------------------------------------------------------------ Gemini Live
    def _config(self, model: str):
        from google.genai import types

        decls = []
        for d in tools.DECLARATIONS:
            fd = types.FunctionDeclaration(**d)
            if model.startswith("gemini-3"):
                fd.behavior = types.Behavior.BLOCKING  # newer Live models default to async tools; we need results before speaking
            decls.append(fd)
        return types.LiveConnectConfig(
            response_modalities=[types.Modality.AUDIO],
            system_instruction=tools.SYSTEM_PROMPT + _route_brief(),
            tools=[types.Tool(function_declarations=decls)],
            input_audio_transcription=types.AudioTranscriptionConfig(),
            output_audio_transcription=types.AudioTranscriptionConfig(),
            speech_config=types.SpeechConfig(voice_config=types.VoiceConfig(
                prebuilt_voice_config=types.PrebuiltVoiceConfig(voice_name=VOICE))),
            # Street noise: be slow to treat noise as speech start, quick to end the turn after the rider stops.
            realtime_input_config=types.RealtimeInputConfig(automatic_activity_detection=types.AutomaticActivityDetection(
                start_of_speech_sensitivity=types.StartSensitivity.START_SENSITIVITY_LOW,
                end_of_speech_sensitivity=types.EndSensitivity.END_SENSITIVITY_HIGH,
                prefix_padding_ms=200, silence_duration_ms=int(os.getenv("SILENCE_MS", "700")))),
            context_window_compression=types.ContextWindowCompressionConfig(sliding_window=types.SlidingWindow()),
        )

    async def run_live(self) -> None:
        from . import models

        last: Exception | None = None
        for model, loc in models.ordered("live"):
            cm = make_client(loc).aio.live.connect(model=model, config=self._config(model))
            try:
                session = await cm.__aenter__()
            except Exception as e:  # model not enabled in this project/region: try the next one
                log.warning("live connect failed for %s@%s: %s", model, loc, e)
                last = e
                continue
            models.remember("live", model, loc)
            try:
                await self._serve(session, model)
            finally:
                await cm.__aexit__(None, None, None)
            return
        raise last or RuntimeError("no Live model available")

    async def _serve(self, session, model: str) -> None:
        await self.send_json({"type": "live_connected", "model": model})
        q = BUS.subscribe()
        tasks = [asyncio.create_task(self._from_client(session)), asyncio.create_task(self._from_gemini(session)),
                 asyncio.create_task(self._updates(session, q)), asyncio.create_task(self._timer())]
        try:
            done, pending = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
            for t in done:
                if t.exception() and not isinstance(t.exception(), WebSocketDisconnect):
                    raise t.exception()
        finally:
            BUS.unsubscribe(q)
            for t in tasks:
                t.cancel()

    async def _timer(self) -> None:
        await asyncio.sleep(MAX_SESSION_S)
        await self.send_json({"type": "error", "text": f"Session limit of {MAX_SESSION_S // 60} min reached; tap the mic to start again."})

    async def _from_client(self, session) -> None:
        from google.genai import types

        while True:
            msg = await self.ws.receive()
            if msg.get("type") == "websocket.disconnect":
                raise WebSocketDisconnect()
            if msg.get("bytes"):
                await session.send_realtime_input(audio=types.Blob(data=msg["bytes"], mime_type="audio/pcm;rate=16000"))
                continue
            data = json.loads(msg.get("text") or "{}")
            kind = data.get("type")
            if kind == "text" and data.get("text"):
                self.user_buf += " " + data["text"]
                await self.send_json({"type": "user_text", "text": data["text"], "final": True})
                await session.send_client_content(turns=types.Content(role="user", parts=[types.Part(text=data["text"])]), turn_complete=True)
            elif kind == "audio_end":
                await session.send_realtime_input(audio_stream_end=True)
            elif kind == "undo":
                res = call_tool(self.ctx, "undo_last_action", {})
                await session.send_client_content(turns=types.Content(role="user", parts=[types.Part(
                    text=NOTE + f"the rider pressed the Undo button. Result: {json.dumps(res)}. Confirm in one short sentence.")]), turn_complete=True)
            elif kind == "photo":
                await session.send_client_content(turns=types.Content(role="user", parts=[types.Part(
                    text=NOTE + f"the rider attached a damage photo for order {data.get('order_id')}.")]), turn_complete=False)

    async def _from_gemini(self, session) -> None:
        from google.genai import types

        while True:
            got = 0
            async for msg in session.receive():
                got += 1
                sc = msg.server_content
                if sc:
                    if sc.interrupted:
                        await self.send_json({"type": "interrupted"})
                    if sc.input_transcription and sc.input_transcription.text:
                        self.user_buf += sc.input_transcription.text
                        await self.send_json({"type": "user_text", "text": sc.input_transcription.text})
                    if sc.output_transcription and sc.output_transcription.text:
                        self.agent_buf += sc.output_transcription.text
                        await self.send_json({"type": "agent_text", "text": sc.output_transcription.text})
                    if sc.model_turn:
                        for part in sc.model_turn.parts or []:
                            if part.inline_data and part.inline_data.data:
                                await self.send_audio(part.inline_data.data)
                            elif part.text and not part.thought:
                                await self.send_json({"type": "agent_text", "text": part.text})
                    if sc.turn_complete:
                        if self.agent_buf.strip():
                            self.last_agent_turn, self.agent_buf, self.user_buf = self.agent_buf, "", ""
                        await self.send_json({"type": "turn_complete"})
                if msg.tool_call:
                    responses = []
                    for fc in msg.tool_call.function_calls or []:
                        await self.send_json({"type": "tool_start", "name": fc.name, "args": fc.args or {}})
                        result = call_tool(self.ctx, fc.name, dict(fc.args or {}))
                        responses.append(types.FunctionResponse(id=fc.id, name=fc.name, response={"result": result}))
                    if responses:
                        await session.send_tool_response(function_responses=responses)
                if msg.go_away:
                    await self.send_json({"type": "error", "text": "Live session is ending soon (server limit); tap the mic to reconnect."})
            if got == 0:  # the stream closed on Gemini's side
                await self.send_json({"type": "error", "text": "Live session closed; tap the mic to reconnect."})
                return

    async def _updates(self, session, q: asyncio.Queue) -> None:
        from google.genai import types

        while True:
            ev = await q.get()
            if ev.get("type") == "customer_reply" and ev.get("session") not in (None, self.sid):
                continue
            text = update_text(ev)
            if text:
                await self.send_json({"type": "system_update", "text": display_text(ev)})
                await session.send_client_content(turns=types.Content(role="user", parts=[types.Part(text=text)]), turn_complete=True)


def _route_brief() -> str:
    s = STORE.current_stop()
    lines = [f"\nToday: rider {STORE.rider['name']} ({STORE.rider['id']}), {STORE.rider['hub']}. Current stop #{s.stop_no}: order {s.order_id}, {s.customer}."]
    lines.append("Orders on route: " + ", ".join(f"{x.order_id} ({x.customer.split()[0]}, {x.payment})" for x in sorted(STORE.shipments.values(), key=lambda x: x.stop_no)) + ".")
    return "\n".join(lines)


# ====================================================================== rule-based fallback
YES = re.compile(r"\b(haan|haa|ha|han|ho|yes|yeah|ok|okay|kar do|kardo|theek|thik|confirm|chalega)\b", re.I)
NO = re.compile(r"\b(nahi|nahin|no|mat|ruk|cancel)\b", re.I)


class SimAgent:
    """Deterministic agent for demos without Gemini credentials. Same tools, same policy, typed input only."""

    def __init__(self, sess: RiderSession) -> None:
        self.s = sess
        self.last_order: str | None = None
        self.pending: tuple[str, dict[str, Any]] | None = None

    async def say(self, text: str) -> None:
        await self.s.send_json({"type": "agent_text", "text": text, "final": True})
        await self.s.send_json({"type": "turn_complete"})

    async def run(self) -> None:
        q = BUS.subscribe()
        await self.say("Simulation mode (no Gemini credentials): type what the rider would say. Same tools and policy as the live agent.")
        listener = asyncio.create_task(self._updates(q))
        try:
            while True:
                msg = await self.s.ws.receive()
                if msg.get("type") == "websocket.disconnect":
                    break
                if msg.get("bytes"):
                    continue
                data = json.loads(msg.get("text") or "{}")
                if data.get("type") == "text":
                    await self.handle(data.get("text", ""))
                elif data.get("type") == "undo":
                    await self.handle("undo")
        finally:
            listener.cancel()
            BUS.unsubscribe(q)

    async def _updates(self, q: asyncio.Queue) -> None:
        while True:
            ev = await q.get()
            if ev.get("type") == "customer_reply" and ev.get("session") == self.s.sid:
                self.last_order = ev["order_id"]
                await self.s.send_json({"type": "system_update", "text": display_text(ev)})
                await self.propose("reschedule_delivery", {"order_id": ev["order_id"], "slot": ev["slot"], "reason": "customer_unavailable"},
                                   prefix=f"Customer ne {ev['slot']} bola. ")
            elif ev.get("type") == "approval_decided" and ev["approval"]["status"] in ("approved", "rejected"):
                ap = ev["approval"]
                await self.s.send_json({"type": "system_update", "text": display_text(ev)})
                await self.say(f"Supervisor ne #{ap['order_id']} ka {ap['kind'].replace('_', ' ')} {'approve' if ap['status'] == 'approved' else 'reject'} kar diya.")

    def tool(self, name: str, args: dict[str, Any]) -> dict[str, Any]:
        return call_tool(Ctx(session_id=self.s.sid, channel="sim"), name, args)

    async def propose(self, name: str, args: dict[str, Any], prefix: str = "") -> None:
        r = self.tool(name, args)
        if r["status"] == "needs_confirmation":
            self.pending = (name, args)
            await self.say(prefix + r["read_back"] + " (haan / nahi)")
        else:
            await self.report(r)

    async def report(self, r: dict[str, Any]) -> None:
        st = r.get("status")
        if st == "done":
            nxt = r.get("next_stop")
            await self.say("Ho gaya. 30 second tak undo bol sakte ho." + (f" Next stop: #{nxt['order_id']}, {nxt['address']}." if nxt else ""))
        elif st == "pending_approval":
            await self.say(f"Supervisor ko approval ke liye bhej diya ({r['approval_id']}). Aap next stop pe chalo, update dunga.")
        elif st == "blocked":
            await self.say(f"Aap address se {r['distance_m']} metre door ho. Pehle address pe pahuncho, phir mark karenge.")
        elif st == "undone":
            await self.say(f"Undo ho gaya: {r['undone']}.")
        else:
            await self.say(r.get("say") or json.dumps(r))

    async def handle(self, text: str) -> None:
        t = text.lower()
        ids = re.findall(r"\b\d{4}\b", t)
        if ids:
            self.last_order = ids[-1]  # last number wins: handles "4417... nahi, 4471"
        if re.search(r"\b(undo|galti|wapas lo)\b", t):
            return await self.report(self.tool("undo_last_action", {}))
        if self.pending and YES.search(t) and not ids:
            name, args = self.pending
            self.pending = None
            return await self.report(self.tool(name, {**args, "confirmed": True}))
        if self.pending and NO.search(t) and not ids:
            self.pending = None
            return await self.say("Theek hai, cancel. Kya badalna hai?")
        oid = self.last_order
        if re.search(r"\b(next|agla|agle)\b", t):
            n = self.tool("next_stop", {})["next_stop"]
            return await self.say(f"Next stop #{n['order_id']}: {n['customer']}, {n['address']}.")
        if not oid:
            return await self.say("Order number bolo?")
        info = self.tool("get_shipment", {"order_id": oid})
        if info["status"] == "not_found":
            sim = info["similar_order_ids"]
            return await self.say(f"{oid} route pe nahi hai." + (f" {' ya '.join(sim)}?" if sim else " Number repeat karo?"))
        sh = info["shipment"]
        m = re.search(r"(\d{1,2})\s*(?:-|se|to)?\s*(\d{1,2})?\s*(?:baje|pm|bje)", t)
        if m and not re.search(r"(damage|toot|tut|broken)", t):
            hour = int(m.group(1)) % 12 + 12 if int(m.group(1)) < 12 else int(m.group(1))
            slot = next((x for x in tools.SLOTS if x.startswith(f"{hour}:")), "18:00-19:00")
            return await self.propose("reschedule_delivery", {"order_id": oid, "slot": slot, "reason": "customer_request"})
        if re.search(r"(damage|toot|tut|broken|phata|crack)", t):
            amt = re.search(r"(?:rs|₹|rupe\w*)\s*(\d+)|(\d+)\s*(?:rs|rupe\w*)", t)
            args = {"order_id": oid, "description": text}
            if amt:
                args["refund_amount"] = int(amt.group(1) or amt.group(2))
            return await self.propose("file_damage_claim", args)
        if re.search(r"(cod|cash|upi|paise|collect)", t):
            amt = re.findall(r"\b(\d{2,5})\b", t.replace(oid, ""))
            if not amt:
                return await self.say(f"Kitne collect kiye? Due Rs {sh['cod_amount']}.")
            return await self.propose("settle_cod", {"order_id": oid, "amount_collected": int(amt[-1]), "mode": "upi" if "upi" in t else "cash"})
        if re.search(r"(return|refuse|mana|wapas)", t):
            return await self.propose("start_return", {"order_id": oid, "reason": "customer refused"})
        if re.search(r"(ghar pe nahi|not home|unavailable|nahi utha|phone nahi|koi nahi|band hai|nobody)", t):
            loc = self.tool("check_rider_location", {"order_id": oid})
            if not loc["within_geofence"]:
                return await self.report(self.tool("mark_customer_unavailable", {"order_id": oid}))
            self.tool("contact_customer", {"order_id": oid, "channel": "call"})
            self.tool("contact_customer", {"order_id": oid, "channel": "whatsapp", "purpose": "reschedule"})
            return await self.say(f"#{oid} {sh['customer']}: call nahi utha, maine WhatsApp pe slots bhej diye. Reply aate hi bataunga.")
        return await self.say(f"#{oid} {sh['customer']}, {sh['address']}. Kya hua: ghar pe nahi, damage, COD, ya return?")
