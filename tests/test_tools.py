import time

import pytest

from app import tools
from app.store import STORE
from app.tools import Ctx, call_tool, decide_approval


@pytest.fixture(autouse=True)
def fresh(monkeypatch):
    STORE.reset()
    tools._pending.clear()
    tools._seen.clear()
    monkeypatch.setattr(tools, "CUSTOMER_REPLY_DELAY_S", 0)
    yield


def ctx():
    return Ctx(session_id="t1", channel="voice")


def test_lookup_and_similar_ids():
    r = call_tool(ctx(), "get_shipment", {"order_id": "4471"})
    assert r["status"] == "ok" and r["shipment"]["customer"] == "Priya Nair"
    r = call_tool(ctx(), "get_shipment", {"order_id": "4714"})
    assert r["status"] == "not_found" and "4471" in r["similar_order_ids"]


def test_write_requires_read_back_then_yes():
    c = ctx()
    r = call_tool(c, "reschedule_delivery", {"order_id": "4471", "slot": "18:00-19:00", "confirmed": True})
    assert r["status"] == "needs_confirmation", "a first call must never execute, even if the model claims confirmed"
    r = call_tool(c, "reschedule_delivery", {"order_id": "4471", "slot": "18:00-19:00", "confirmed": True})
    assert r["status"] == "done"
    assert STORE.find("4471").slot == "18:00-19:00"


def test_confirmation_is_bound_to_the_same_order():
    c = ctx()
    call_tool(c, "reschedule_delivery", {"order_id": "4471", "slot": "18:00-19:00"})
    r = call_tool(c, "reschedule_delivery", {"order_id": "4417", "slot": "18:00-19:00", "confirmed": True})
    assert r["status"] == "needs_confirmation"


def test_fake_attempt_guard_blocks_far_rider():
    STORE.set_location_mode("far")
    r = call_tool(ctx(), "mark_customer_unavailable", {"order_id": "4471"})
    assert r["status"] == "blocked" and r["distance_m"] > tools.GEOFENCE_M
    STORE.set_location_mode("at_stop")
    c = ctx()
    assert call_tool(c, "mark_customer_unavailable", {"order_id": "4471"})["status"] == "needs_confirmation"
    assert call_tool(c, "mark_customer_unavailable", {"order_id": "4471", "confirmed": True})["status"] == "done"


def test_refund_above_limit_goes_to_supervisor_and_executes_on_approval():
    c = ctx()
    call_tool(c, "file_damage_claim", {"order_id": "4477", "description": "box crushed, jar cracked"})
    r = call_tool(c, "file_damage_claim", {"order_id": "4477", "description": "box crushed, jar cracked", "confirmed": True})
    assert r["status"] == "pending_approval"
    assert STORE.find("4477").status == "out_for_delivery"
    out = decide_approval(r["approval_id"], True)
    assert out["status"] == "approved" and out["action"]["status"] == "done"
    assert STORE.find("4477").status == "damaged_claim_filed"


def test_small_refund_auto_approved():
    c = ctx()
    call_tool(c, "file_damage_claim", {"order_id": "4490", "description": "cover torn", "refund_amount": 200})
    r = call_tool(c, "file_damage_claim", {"order_id": "4490", "description": "cover torn", "refund_amount": 200, "confirmed": True})
    assert r["status"] == "done"


def test_cod_shortfall_needs_waiver():
    c = ctx()
    call_tool(c, "settle_cod", {"order_id": "4417", "amount_collected": 800})
    r = call_tool(c, "settle_cod", {"order_id": "4417", "amount_collected": 800, "confirmed": True})
    assert r["status"] == "pending_approval"
    ap = STORE.approvals[r["approval_id"]]
    assert ap.kind == "cod_waiver" and ap.amount == 99
    decide_approval(ap.id, False)
    assert STORE.find("4417").status == "out_for_delivery"


def test_high_value_return_needs_approval():
    c = ctx()
    call_tool(c, "start_return", {"order_id": "4502", "reason": "customer refused"})
    r = call_tool(c, "start_return", {"order_id": "4502", "reason": "customer refused", "confirmed": True})
    assert r["status"] == "pending_approval"


def test_undo_within_window_and_expiry(monkeypatch):
    c = ctx()
    call_tool(c, "reschedule_delivery", {"order_id": "4471", "slot": "18:00-19:00"})
    call_tool(c, "reschedule_delivery", {"order_id": "4471", "slot": "18:00-19:00", "confirmed": True})
    assert call_tool(c, "undo_last_action", {})["status"] == "undone"
    assert STORE.find("4471").status == "out_for_delivery" and STORE.find("4471").slot is None
    call_tool(c, "reschedule_delivery", {"order_id": "4471", "slot": "16:00-17:00"})
    call_tool(c, "reschedule_delivery", {"order_id": "4471", "slot": "16:00-17:00", "confirmed": True})
    STORE.actions[-1]["ts"] -= 31
    assert call_tool(c, "undo_last_action", {})["status"] == "expired"


def test_offline_channel_skips_live_read_back_but_keeps_approvals():
    c = Ctx(session_id="off", channel="offline")
    assert call_tool(c, "reschedule_delivery", {"order_id": "4471", "slot": "18:00-19:00"})["status"] == "done"
    assert call_tool(c, "file_damage_claim", {"order_id": "4477", "description": "crushed"})["status"] == "pending_approval"


def test_bad_tool_and_bad_args_do_not_raise():
    assert call_tool(ctx(), "nope", {})["status"] == "error"
    assert call_tool(ctx(), "get_shipment", {"wrong": 1})["status"] == "error"


def test_declarations_match_registry():
    names = {d["name"] for d in tools.DECLARATIONS}
    assert names == set(tools.REGISTRY)


def test_spoken_yes_verified_from_transcripts():
    from app.tools import heard_yes
    assert heard_yes("Main 4471 ko 6-7 baje reschedule kar doon?", "haan kar do")
    assert heard_yes("Reschedule kar du?", "हाँ कर दो")
    assert not heard_yes("Maine WhatsApp bhej diya.", "haan")  # agent did not ask anything
    assert not heard_yes("Reschedule kar du?", "nahi, abhi mat karo")


def test_model_asked_question_and_rider_said_yes_executes_once():
    said = {"q": "Order 4471 ko 18:00-19:00 pe reschedule kar doon?", "a": "haan kar do"}
    c = Ctx(session_id="ev", channel="voice", evidence=lambda: (said["q"], said["a"]))
    # without having discussed the order in this session, a bare confirmed=true is refused
    assert call_tool(c, "reschedule_delivery", {"order_id": "4471", "slot": "18:00-19:00", "confirmed": True})["status"] == "needs_confirmation"
    tools._pending.clear()
    call_tool(c, "get_shipment", {"order_id": "4471"})
    assert call_tool(c, "reschedule_delivery", {"order_id": "4471", "slot": "18:00-19:00", "confirmed": True})["status"] == "done"
    said["a"] = "nahi"
    call_tool(c, "undo_last_action", {})
    assert call_tool(c, "reschedule_delivery", {"order_id": "4471", "slot": "18:00-19:00", "confirmed": True})["status"] == "needs_confirmation"
