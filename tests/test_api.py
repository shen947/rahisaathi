import json
import os

os.environ["FORCE_SIM"] = "1"
os.environ["CUSTOMER_REPLY_DELAY_S"] = "0"

from fastapi.testclient import TestClient  # noqa: E402

from app import tools  # noqa: E402
from app.main import app  # noqa: E402
from app.store import STORE  # noqa: E402

client = TestClient(app)


def setup_function():
    STORE.reset()
    tools._pending.clear()


def test_pages_and_health():
    assert client.get("/").status_code == 200
    assert client.get("/rider").status_code == 200
    assert client.get("/api/hub/stats").json()["total"] > 0
    assert client.get("/hub").status_code == 200
    h = client.get("/api/health").json()
    assert h["ok"] and h["mode"] == "sim"


def _agent_lines(ws, n_turns=1):
    out = []
    while n_turns:
        ev = json.loads(ws.receive_text())
        if ev["type"] == "agent_text":
            out.append(ev["text"])
        if ev["type"] == "turn_complete":
            n_turns -= 1
    return out


def test_sim_session_read_back_then_execute_and_undo():
    with client.websocket_connect("/ws/rider") as ws:
        assert json.loads(ws.receive_text())["type"] == "ready"
        _agent_lines(ws)  # greeting
        ws.send_text(json.dumps({"type": "text", "text": "4471 ko 6 baje reschedule kar do"}))
        assert "18:00-19:00" in _agent_lines(ws)[0]
        assert STORE.find("4471").slot is None, "nothing executes before the rider says yes"
        ws.send_text(json.dumps({"type": "text", "text": "haan"}))
        assert "Ho gaya" in _agent_lines(ws)[0]
        assert STORE.find("4471").slot == "18:00-19:00"
        ws.send_text(json.dumps({"type": "undo"}))
        assert "Undo" in _agent_lines(ws)[0]
        assert STORE.find("4471").slot is None


def test_approval_endpoint_and_double_decision():
    c = tools.Ctx(session_id="api")
    tools.call_tool(c, "file_damage_claim", {"order_id": "4477", "description": "crushed"})
    r = tools.call_tool(c, "file_damage_claim", {"order_id": "4477", "description": "crushed", "confirmed": True})
    url = f"/api/approvals/{r['approval_id']}"
    assert client.post(url, json={"approve": True}).json()["status"] == "approved"
    assert client.post(url, json={"approve": True}).status_code == 409


def test_photo_validation_and_location_toggle():
    assert client.post("/api/photo", json={"order_id": "4477", "data_url": "javascript:alert(1)"}).status_code == 400
    assert client.post("/api/photo", json={"order_id": "4477", "data_url": "data:image/jpeg;base64,AAAA"}).status_code == 200
    assert client.post("/api/location", json={"mode": "far"}).json()["location_mode"] == "far"


def test_offline_typed_note_applies_through_policy():
    r = client.post("/api/offline", data={"meta": json.dumps({"id": "n1", "text": "4477 ka box tuta hua hai damage"})}).json()
    assert r["calls"][0]["status"] == "pending_approval"


def test_hub_ask_rules():
    r = client.post("/api/hub/ask", json={"q": "wrong address kahan sabse zyada, this week?"}).json()
    assert "exceptions" in r["answer"] and r["engine"].startswith("rules")
