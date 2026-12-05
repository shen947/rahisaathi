"""Agent tools + policy engine.

The model never writes to a system directly. Every change goes through these functions, which
enforce, in code (not only in the prompt):

* read-back: write tools first return `needs_confirmation`; they only execute when called again
  with confirmed=true for the same order after the rider agreed;
* human-in-the-loop: refunds above a limit, COD shortfalls and high-value returns become approval
  requests for the hub supervisor instead of executing;
* fake-attempt guard: "customer unavailable" is blocked if the rider's GPS is far from the address;
* 30-second undo for anything executed;
* an audit/event for every call, with latency.
"""
from __future__ import annotations

import asyncio
import copy
import os
import time
from dataclasses import dataclass
import re
from typing import Any, Callable

from .events import BUS
from .store import STORE, SLOTS, Approval, Shipment

GEOFENCE_M = int(os.getenv("GEOFENCE_M", "250"))
AUTO_REFUND_LIMIT = int(os.getenv("AUTO_REFUND_LIMIT", "500"))
HIGH_VALUE_RETURN = int(os.getenv("HIGH_VALUE_RETURN", "5000"))
UNDO_WINDOW_S = int(os.getenv("UNDO_WINDOW_S", "30"))
CUSTOMER_REPLY_DELAY_S = float(os.getenv("CUSTOMER_REPLY_DELAY_S", "5"))

WRITE_TOOLS = {"reschedule_delivery", "mark_customer_unavailable", "start_return", "file_damage_claim", "settle_cod"}


@dataclass
class Ctx:
    session_id: str
    channel: str = "voice"  # voice | offline | sim | text
    rider_id: str = "R-07"
    evidence: Callable[[], tuple[str, str]] | None = None  # (agent's last question, rider's answer) from live transcripts


_pending: dict[str, dict[str, Any]] = {}  # session_id -> pending write awaiting the rider's "yes"
_seen: dict[str, set[str]] = {}  # session_id -> orders already discussed (looked up / acted on) in this session

YES_RE = re.compile(r"(\b(haan|haa|han|ha|ho|hoy|yes|yeah|yep|ok|okay|kar do|kardo|kar dijiye|theek|thik|confirm|chalega|bilkul|ji)\b|हाँ|हां|हा\b|हो\b|कर दो|कर दीजिए|ठीक|जी|बिल्कुल|ओके)", re.I)
NO_START_RE = re.compile(r"^\W*(nahi|nahin|no|mat|ruko|cancel|नहीं|नही|मत|रुको)", re.I)


def heard_yes(agent_q: str, rider_a: str) -> bool:
    """True when the agent's last turn was a question and the rider answered yes (Latin or Devanagari)."""
    a = (rider_a or "").strip()
    return "?" in (agent_q or "") and bool(YES_RE.search(a)) and not NO_START_RE.match(a)


# --------------------------------------------------------------------------- helpers
def _not_found(order_id: str) -> dict[str, Any]:
    sim = STORE.similar_ids(order_id)
    return {"status": "not_found", "order_id": order_id, "similar_order_ids": sim,
            "say": f"Order {order_id} is not on today's route." + (f" Did you mean {' or '.join(sim)}? Ask the rider which one." if sim else " Ask the rider to repeat the order number.")}


def _snapshot(s: Shipment) -> dict[str, Any]:
    return {k: copy.deepcopy(getattr(s, k)) for k in ("status", "slot", "attempts", "notes")}


def _record(ctx: Ctx, kind: str, s: Shipment, before: dict[str, Any], summary: str, extra: dict[str, Any] | None = None) -> dict[str, Any]:
    act = {"id": f"ACT-{len(STORE.actions) + 1}", "kind": kind, "order_id": s.order_id, "before": before,
           "ts": time.time(), "summary": summary, "channel": ctx.channel, "rider_id": ctx.rider_id, "undone": False}
    if extra:
        act.update(extra)
    STORE.actions.append(act)
    return act


def _needs_confirmation(ctx: Ctx, name: str, order_id: str, read_back: str, args: dict[str, Any]) -> dict[str, Any]:
    _pending[ctx.session_id] = {"tool": name, "order_id": order_id, "args": args, "ts": time.time()}
    return {"status": "needs_confirmation", "read_back": read_back,
            "say": "Read this back to the rider in their language in one short sentence and ask for a yes/no. "
                   "Only after a clear yes, call the same tool again with confirmed=true."}


def _confirmed(ctx: Ctx, name: str, order_id: str, confirmed: Any) -> bool:
    if ctx.channel == "offline":
        return True  # offline voice notes are applied with undo + supervisor visibility (no live read-back possible)
    p = _pending.get(ctx.session_id)
    ok = bool(confirmed) and p is not None and p["tool"] == name and p["order_id"] == order_id and time.time() - p["ts"] < 180
    if not ok and confirmed and ctx.evidence and order_id in _seen.get(ctx.session_id, set()):
        # The model asked its own yes/no question instead of using the read-back step: accept it only if the
        # live transcripts show the agent asked a question and the rider answered yes.
        ok = heard_yes(*ctx.evidence())
    if ok:
        _pending.pop(ctx.session_id, None)
    return ok


def _approval(ctx: Ctx, s: Shipment, kind: str, amount: int, reason: str, action: dict[str, Any]) -> dict[str, Any]:
    ap = Approval(id=STORE.next_approval_id(), order_id=s.order_id, kind=kind, amount=amount, reason=reason,
                  rider_id=ctx.rider_id, created=time.time(), action=action)
    STORE.approvals[ap.id] = ap
    BUS.publish({"type": "approval_created", "approval": ap.public(), "session": ctx.session_id,
                 "context": {"customer": s.customer, "items": s.items, "value": s.value, "payment": s.payment,
                             "rider_claims_month": 0, "has_photo": bool(s.photo)}})
    return {"status": "pending_approval", "approval_id": ap.id,
            "say": f"This needs the hub supervisor's approval ({kind.replace('_', ' ')}, Rs {amount}). Tell the rider it has been sent "
                   "and they can move to the next stop; you will update them when the supervisor decides."}


# --------------------------------------------------------------------------- read tools
def get_shipment(ctx: Ctx, order_id: str) -> dict[str, Any]:
    s = STORE.find(order_id)
    if not s:
        return _not_found(order_id)
    d = s.public()
    d["distance_from_rider_m"] = int(STORE.rider_distance_m(s))
    return {"status": "ok", "shipment": d}


def check_rider_location(ctx: Ctx, order_id: str) -> dict[str, Any]:
    s = STORE.find(order_id)
    if not s:
        return _not_found(order_id)
    dist = int(STORE.rider_distance_m(s))
    return {"status": "ok", "distance_m": dist, "within_geofence": dist <= GEOFENCE_M, "geofence_m": GEOFENCE_M}


def get_delivery_slots(ctx: Ctx, order_id: str) -> dict[str, Any]:
    s = STORE.find(order_id)
    if not s:
        return _not_found(order_id)
    return {"status": "ok", "slots": SLOTS}


def contact_customer(ctx: Ctx, order_id: str, channel: str = "whatsapp", purpose: str = "reschedule") -> dict[str, Any]:
    s = STORE.find(order_id)
    if not s:
        return _not_found(order_id)
    channel = (channel or "whatsapp").lower()
    if channel == "call":
        s.attempts += 1
        STORE.messages.append({"order_id": s.order_id, "channel": "call", "ts": time.time(), "text": "Masked call placed", "result": "no_answer"})
        return {"status": "ok", "result": "no_answer", "say": "The customer did not pick up. Offer to send a WhatsApp with slot options."}
    text = (f"Hi {s.customer.split()[0]}, your delivery #{s.order_id} could not be completed. "
            f"Reply with a time that suits you: {', '.join(SLOTS[:4])}.")
    STORE.messages.append({"order_id": s.order_id, "channel": "whatsapp", "ts": time.time(), "text": text, "result": "sent"})
    BUS.publish({"type": "customer_msg", "order_id": s.order_id, "text": text, "direction": "out"})
    _schedule_customer_reply(ctx, s)
    return {"status": "ok", "result": "sent", "message": text,
            "say": "WhatsApp sent with slot options. Tell the rider; the customer's reply will arrive as an update."}


def _schedule_customer_reply(ctx: Ctx, s: Shipment) -> None:
    """Sandbox stand-in for the customer's WhatsApp reply (in production: a webhook)."""
    if CUSTOMER_REPLY_DELAY_S <= 0:
        return
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return
    reply = {"4471": "6-7 baje theek hai, guard ko de dena", "4417": "Kal subah 10-12 ok"}.get(s.order_id, "Shaam 6-7 baje aa jao please")
    slot = {"4417": "tomorrow 10:00-12:00"}.get(s.order_id, "18:00-19:00")

    def fire() -> None:
        BUS.publish({"type": "customer_reply", "order_id": s.order_id, "text": reply, "slot": slot, "session": ctx.session_id})

    loop.call_later(CUSTOMER_REPLY_DELAY_S, fire)


def next_stop(ctx: Ctx) -> dict[str, Any]:
    s = STORE.current_stop()
    return {"status": "ok", "next_stop": {"order_id": s.order_id, "customer": s.customer, "address": s.address,
                                          "payment": s.payment, "cod_amount": s.cod_amount, "stop_no": s.stop_no,
                                          "distance_m": int(STORE.rider_distance_m(s))}}


# --------------------------------------------------------------------------- write tools
def reschedule_delivery(ctx: Ctx, order_id: str, slot: str, reason: str = "customer_unavailable", confirmed: bool = False) -> dict[str, Any]:
    s = STORE.find(order_id)
    if not s:
        return _not_found(order_id)
    if not _confirmed(ctx, "reschedule_delivery", s.order_id, confirmed):
        return _needs_confirmation(ctx, "reschedule_delivery", s.order_id, f"Reschedule order {s.order_id} ({s.customer}) to {slot}?", {"slot": slot})
    before = _snapshot(s)
    s.status, s.slot = "rescheduled", slot
    s.notes.append(f"Rescheduled to {slot} ({reason})")
    act = _record(ctx, "reschedule", s, before, f"#{s.order_id} rescheduled to {slot}")
    nxt = next_stop(ctx)["next_stop"]
    return {"status": "done", "action_id": act["id"], "order_id": s.order_id, "slot": slot, "undo_window_s": UNDO_WINDOW_S,
            "next_stop": nxt, "say": "Confirm briefly, mention the undo option, and give the next stop."}


def mark_customer_unavailable(ctx: Ctx, order_id: str, confirmed: bool = False) -> dict[str, Any]:
    s = STORE.find(order_id)
    if not s:
        return _not_found(order_id)
    dist = int(STORE.rider_distance_m(s))
    if dist > GEOFENCE_M:
        STORE.actions.append({"id": f"ACT-{len(STORE.actions) + 1}", "kind": "blocked_gps", "order_id": s.order_id, "ts": time.time(),
                              "summary": f"Blocked 'customer unavailable' for #{s.order_id}: rider {dist} m away", "channel": ctx.channel,
                              "rider_id": ctx.rider_id, "undone": True, "before": {}})
        BUS.publish({"type": "guard", "order_id": s.order_id, "distance_m": dist, "text": f"Fake-attempt guard: rider is {dist} m from the address"})
        return {"status": "blocked", "reason": "rider_not_at_address", "distance_m": dist, "geofence_m": GEOFENCE_M,
                "say": f"Politely tell the rider they are about {dist} metres from the address, so it cannot be marked unavailable yet. "
                       "Ask them to reach the address first."}
    if not _confirmed(ctx, "mark_customer_unavailable", s.order_id, confirmed):
        return _needs_confirmation(ctx, "mark_customer_unavailable", s.order_id, f"Mark order {s.order_id} as customer unavailable (attempt {s.attempts + 1})?", {})
    before = _snapshot(s)
    s.attempts += 1
    s.status = "attempted"
    s.notes.append(f"Customer unavailable, rider {dist} m from address")
    act = _record(ctx, "unavailable", s, before, f"#{s.order_id} attempt logged: customer unavailable ({dist} m)")
    return {"status": "done", "action_id": act["id"], "undo_window_s": UNDO_WINDOW_S}


def start_return(ctx: Ctx, order_id: str, reason: str, confirmed: bool = False) -> dict[str, Any]:
    s = STORE.find(order_id)
    if not s:
        return _not_found(order_id)
    if not _confirmed(ctx, "start_return", s.order_id, confirmed):
        return _needs_confirmation(ctx, "start_return", s.order_id, f"Start a return to hub for order {s.order_id} ({s.items}, Rs {s.value}) because: {reason}?", {"reason": reason})
    if s.value >= HIGH_VALUE_RETURN:
        return _approval(ctx, s, "high_value_return", s.value, reason, {"tool": "start_return", "order_id": s.order_id, "reason": reason})
    return _do_return(ctx, s, reason)


def _do_return(ctx: Ctx, s: Shipment, reason: str) -> dict[str, Any]:
    before = _snapshot(s)
    s.status = "return_to_hub"
    s.notes.append(f"Return started: {reason}")
    act = _record(ctx, "return", s, before, f"#{s.order_id} return to hub started")
    return {"status": "done", "action_id": act["id"], "undo_window_s": UNDO_WINDOW_S}


def file_damage_claim(ctx: Ctx, order_id: str, description: str, refund_amount: int | None = None, confirmed: bool = False) -> dict[str, Any]:
    s = STORE.find(order_id)
    if not s:
        return _not_found(order_id)
    amount = int(refund_amount if refund_amount not in (None, "") else s.value)
    amount = max(0, min(amount, s.value))
    if not _confirmed(ctx, "file_damage_claim", s.order_id, confirmed):
        return _needs_confirmation(ctx, "file_damage_claim", s.order_id, f"File a damage claim for order {s.order_id} ({s.items}) with a refund of Rs {amount}?", {"amount": amount})
    photo_note = "photo attached" if s.photo else "no photo yet; ask the rider to tap the camera button"
    if amount > AUTO_REFUND_LIMIT:
        res = _approval(ctx, s, "refund", amount, description, {"tool": "file_damage_claim", "order_id": s.order_id, "description": description, "amount": amount})
        res["photo"] = photo_note
        return res
    return _do_claim(ctx, s, description, amount) | {"photo": photo_note}


def _do_claim(ctx: Ctx, s: Shipment, description: str, amount: int) -> dict[str, Any]:
    before = _snapshot(s)
    s.status = "damaged_claim_filed"
    s.notes.append(f"Damage claim: {description} (refund Rs {amount})")
    claim = {"id": f"CL-{len(STORE.claims) + 1}", "order_id": s.order_id, "amount": amount, "description": description, "ts": time.time()}
    STORE.claims.append(claim)
    act = _record(ctx, "claim", s, before, f"#{s.order_id} damage claim {claim['id']} (refund Rs {amount})", {"claim_id": claim["id"]})
    return {"status": "done", "action_id": act["id"], "claim_id": claim["id"], "undo_window_s": UNDO_WINDOW_S}


def settle_cod(ctx: Ctx, order_id: str, amount_collected: int, mode: str = "cash", confirmed: bool = False) -> dict[str, Any]:
    s = STORE.find(order_id)
    if not s:
        return _not_found(order_id)
    if s.payment != "cod":
        return {"status": "error", "say": f"Order {s.order_id} is prepaid; nothing to collect."}
    amount_collected = int(amount_collected)
    if not _confirmed(ctx, "settle_cod", s.order_id, confirmed):
        return _needs_confirmation(ctx, "settle_cod", s.order_id, f"Record Rs {amount_collected} collected by {mode} for order {s.order_id} (due Rs {s.cod_amount})?", {"amount": amount_collected})
    short = s.cod_amount - amount_collected
    if short > 0:
        return _approval(ctx, s, "cod_waiver", short, f"Customer paid Rs {amount_collected} of Rs {s.cod_amount} by {mode}",
                         {"tool": "settle_cod", "order_id": s.order_id, "amount_collected": amount_collected, "mode": mode})
    return _do_cod(ctx, s, amount_collected, mode)


def _do_cod(ctx: Ctx, s: Shipment, amount: int, mode: str) -> dict[str, Any]:
    before = _snapshot(s)
    s.status = "delivered"
    s.notes.append(f"COD Rs {amount} collected by {mode}")
    act = _record(ctx, "cod", s, before, f"#{s.order_id} delivered, COD Rs {amount} ({mode})")
    return {"status": "done", "action_id": act["id"], "undo_window_s": UNDO_WINDOW_S}


def undo_last_action(ctx: Ctx) -> dict[str, Any]:
    now = time.time()
    for act in reversed(STORE.actions):
        if act.get("undone") or act.get("rider_id") != ctx.rider_id:
            continue
        if now - act["ts"] > UNDO_WINDOW_S:
            return {"status": "expired", "say": f"The undo window of {UNDO_WINDOW_S} seconds has passed for: {act['summary']}. The hub can still correct it."}
        s = STORE.find(act["order_id"])
        if s:
            for k, v in act["before"].items():
                setattr(s, k, v)
        if act.get("claim_id"):
            STORE.claims = [c for c in STORE.claims if c["id"] != act["claim_id"]]
        act["undone"] = True
        return {"status": "undone", "undone": act["summary"]}
    pend = [a for a in STORE.approvals.values() if a.status == "pending" and a.rider_id == ctx.rider_id and now - a.created <= UNDO_WINDOW_S * 4]
    if pend:
        ap = pend[-1]
        ap.status, ap.decided, ap.decided_by = "cancelled", now, "rider"
        BUS.publish({"type": "approval_decided", "approval": ap.public()})
        return {"status": "undone", "undone": f"Approval request {ap.id} cancelled"}
    return {"status": "nothing_to_undo"}


# --------------------------------------------------------------------------- approvals (called by the hub)
def decide_approval(approval_id: str, approve: bool, by: str = "Hub supervisor", note: str = "") -> dict[str, Any]:
    ap = STORE.approvals.get(approval_id)
    if not ap or ap.status != "pending":
        return {"status": "error", "say": "Approval not found or already decided"}
    ap.status = "approved" if approve else "rejected"
    ap.decided, ap.decided_by, ap.note = time.time(), by, note
    result: dict[str, Any] = {"status": ap.status}
    s = STORE.find(ap.order_id)
    if approve and s:
        ctx = Ctx(session_id="hub", channel="voice", rider_id=ap.rider_id)
        a = ap.action
        if a["tool"] == "start_return":
            result["action"] = _do_return(ctx, s, a["reason"])
        elif a["tool"] == "file_damage_claim":
            result["action"] = _do_claim(ctx, s, a["description"], a["amount"])
        elif a["tool"] == "settle_cod":
            result["action"] = _do_cod(ctx, s, a["amount_collected"], a["mode"])
    BUS.publish({"type": "approval_decided", "approval": ap.public(), "result": result})
    return result


# --------------------------------------------------------------------------- registry
REGISTRY: dict[str, Callable[..., dict[str, Any]]] = {
    f.__name__: f for f in (get_shipment, check_rider_location, get_delivery_slots, contact_customer, next_stop,
                            reschedule_delivery, mark_customer_unavailable, start_return, file_damage_claim, settle_cod,
                            undo_last_action)
}


def call_tool(ctx: Ctx, name: str, args: dict[str, Any] | None) -> dict[str, Any]:
    """Run a tool, time it, and publish an event for the action timeline."""
    args = dict(args or {})
    t0 = time.perf_counter()
    fn = REGISTRY.get(name)
    if fn is None:
        result = {"status": "error", "say": f"Unknown tool {name}"}
    else:
        try:
            result = fn(ctx, **args)
        except TypeError as e:
            result = {"status": "error", "say": f"Bad arguments for {name}: {e}"}
        except Exception as e:  # never crash the voice session
            result = {"status": "error", "say": f"{name} failed: {e}"}
    ms = round((time.perf_counter() - t0) * 1000, 1)
    if args.get("order_id"):
        _seen.setdefault(ctx.session_id, set()).add("".join(ch for ch in str(args["order_id"]) if ch.isdigit()))
    BUS.publish({"type": "tool", "session": ctx.session_id, "channel": ctx.channel, "name": name, "args": args,
                 "status": result.get("status"), "ms": ms, "result": _brief(result)})
    return result


def _brief(r: dict[str, Any]) -> dict[str, Any]:
    out = {k: v for k, v in r.items() if k not in ("say",)}
    return out


# --------------------------------------------------------------------------- Gemini declarations
def _p(type_: str, desc: str, **kw: Any) -> dict[str, Any]:
    d = {"type": type_, "description": desc}
    d.update(kw)
    return d


ORDER = _p("STRING", "Order number as spoken by the rider, digits only, e.g. 4471")
CONFIRMED = _p("BOOLEAN", "Set true ONLY after you read the action back and the rider clearly said yes")

DECLARATIONS: list[dict[str, Any]] = [
    {"name": "get_shipment", "description": "Look up an order on the rider's route: customer, address, payment, value, status.",
     "parameters": {"type": "OBJECT", "properties": {"order_id": ORDER}, "required": ["order_id"]}},
    {"name": "check_rider_location", "description": "Distance between the rider's GPS and the order address.",
     "parameters": {"type": "OBJECT", "properties": {"order_id": ORDER}, "required": ["order_id"]}},
    {"name": "get_delivery_slots", "description": "Available delivery slots for rescheduling.",
     "parameters": {"type": "OBJECT", "properties": {"order_id": ORDER}, "required": ["order_id"]}},
    {"name": "contact_customer", "description": "Call the customer (masked) or send a WhatsApp with slot options.",
     "parameters": {"type": "OBJECT", "properties": {"order_id": ORDER, "channel": _p("STRING", "call or whatsapp", enum=["call", "whatsapp"]),
                                                     "purpose": _p("STRING", "why we are contacting, e.g. reschedule")}, "required": ["order_id", "channel"]}},
    {"name": "next_stop", "description": "The rider's next open stop on the route.", "parameters": {"type": "OBJECT", "properties": {}}},
    {"name": "reschedule_delivery", "description": "Move a delivery to a new slot. Two-step: first call without confirmed to get a read-back.",
     "parameters": {"type": "OBJECT", "properties": {"order_id": ORDER, "slot": _p("STRING", "One of the available slots, e.g. 18:00-19:00"),
                                                     "reason": _p("STRING", "customer_unavailable, customer_request, wrong_address"), "confirmed": CONFIRMED},
                    "required": ["order_id", "slot"]}},
    {"name": "mark_customer_unavailable", "description": "Log a failed attempt because the customer is not available. Blocked if the rider is not at the address.",
     "parameters": {"type": "OBJECT", "properties": {"order_id": ORDER, "confirmed": CONFIRMED}, "required": ["order_id"]}},
    {"name": "start_return", "description": "Send the parcel back to the hub (refused, wrong item, unreachable). High-value returns need supervisor approval.",
     "parameters": {"type": "OBJECT", "properties": {"order_id": ORDER, "reason": _p("STRING", "short reason"), "confirmed": CONFIRMED},
                    "required": ["order_id", "reason"]}},
    {"name": "file_damage_claim", "description": "File a damaged-parcel claim and refund. Refunds above the auto limit go to the supervisor.",
     "parameters": {"type": "OBJECT", "properties": {"order_id": ORDER, "description": _p("STRING", "what is damaged"),
                                                     "refund_amount": _p("INTEGER", "refund in rupees; omit for full value"), "confirmed": CONFIRMED},
                    "required": ["order_id", "description"]}},
    {"name": "settle_cod", "description": "Record cash/UPI collected for a cash-on-delivery order. Short payments need a supervisor waiver.",
     "parameters": {"type": "OBJECT", "properties": {"order_id": ORDER, "amount_collected": _p("INTEGER", "rupees collected"),
                                                     "mode": _p("STRING", "cash or upi", enum=["cash", "upi"]), "confirmed": CONFIRMED},
                    "required": ["order_id", "amount_collected"]}},
    {"name": "undo_last_action", "description": "Undo the rider's most recent action (within 30 seconds) when they say undo / galti ho gayi / cancel that.",
     "parameters": {"type": "OBJECT", "properties": {}}},
]

SYSTEM_PROMPT = """You are RahiSaathi, a hands-free voice co-pilot for a last-mile delivery rider in Mumbai. The rider is on a two-wheeler,
wearing a helmet, in traffic. They speak Hinglish, Hindi, Marathi or English and switch mid-sentence.

How to talk:
- Reply in the rider's language mix. Keep every reply under 2 short sentences. No lists, no markdown.
- If they correct themselves ("4417... nahi, 4471"), use the correction silently.
- If audio is unclear, ask only for the missing piece ("Order number ek baar repeat karo?").

How to act (you are an agent, not a chatbot):
- Before a multi-step lookup, first say a 2-3 word acknowledgement ("Haan, dekhta hoon.") so the rider is not left in silence.
- You speak with a male voice. In Hindi/Hinglish always use male first-person forms ("karta hoon", "bhejta hoon", "bataunga", "kar dunga"), never female forms ("karti hoon", "bataungi").
- Use tools for every fact; never invent order details, slots or results.
- For an exception, investigate first, then propose ONE action.
- Customer not available: check_rider_location first (if far, say so and stop). Then call the customer; if no answer, send the
  WhatsApp slot options without waiting to be asked, and reschedule to the slot they reply with. Only log a failed attempt
  (mark_customer_unavailable) if the rider asks for it or the customer does not reply.
- Write tools are two-step: call once without confirmed, read the returned read_back to the rider, and only after a clear yes
  ("haan", "ho", "yes", "kar do") call again with confirmed=true. If they say no, ask what to change.
- If a tool returns pending_approval, tell the rider the supervisor has been asked and they can move on.
- If a tool returns blocked, explain briefly and do not try to work around it.
- Messages starting with "System note" come from the system (customer replies, supervisor decisions), not the rider. Never say
  "system note" or "update" aloud: just relay the news in one sentence and continue the workflow.
- After finishing an exception, mention the undo option once and give the next stop.
"""
