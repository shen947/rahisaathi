"""In-memory operational store seeded with synthetic data.

Everything here is fictional: riders, customers, phone numbers and addresses are generated.
The store stands in for a real delivery platform (TMS / rider app backend). In production the
same interface would be backed by the company's APIs; see tools.py for the boundary.
"""
from __future__ import annotations

import math
import random
import threading
import time
from dataclasses import dataclass, field, asdict
from typing import Any

HUB = {"id": "HUB-AW", "name": "Andheri West Hub", "lat": 19.1364, "lng": 72.8296}

# Fictional stops around Andheri / Versova / Lokhandwala (coordinates are approximate area points).
_STOPS = [
    ("4471", "Priya Nair", "Flat 302, Sea Breeze CHS, Yari Road, Versova", 19.1351, 72.8146, "prepaid", 0, 1499, "Bluetooth speaker"),
    ("4417", "Arjun Mehta", "B-14, Silver Oak, Lokhandwala Back Road", 19.1428, 72.8233, "cod", 899, 899, "Running shoes"),
    ("4477", "Fatima Shaikh", "Room 9, Gulmohar Chawl, Jogeshwari West", 19.1372, 72.8421, "prepaid", 0, 3200, "Mixer grinder"),
    ("4482", "Rohan Kulkarni", "1102, Lotus Tower, Four Bungalows", 19.1290, 72.8270, "cod", 2349, 2349, "Smartwatch"),
    ("4490", "Sneha Iyer", "A-6, Green Acres, Lokhandwala Complex", 19.1445, 72.8260, "prepaid", 0, 649, "Books (3)"),
    ("4495", "Imran Qureshi", "Shop 3, Link Plaza, New Link Road", 19.1397, 72.8345, "cod", 450, 450, "Phone cover"),
    ("4502", "Kavya Reddy", "704, Harmony Heights, Seven Bungalows", 19.1312, 72.8195, "prepaid", 0, 8999, "Tablet"),
    ("4508", "Deepak Yadav", "Plot 21, Behind Shiv Mandir, Versova Village", 19.1336, 72.8131, "cod", 1200, 1200, "Pressure cooker"),
]

REASONS = ["customer_unavailable", "wrong_address", "damaged_parcel", "cod_dispute", "customer_refused", "rescheduled"]
AREAS = ["Versova", "Lokhandwala", "Jogeshwari West", "Four Bungalows", "Seven Bungalows", "Oshiwara"]
RIDERS = [("R-07", "Rahul"), ("R-11", "Imtiyaz"), ("R-14", "Suresh"), ("R-19", "Anita"), ("R-23", "Vikram"), ("R-31", "Joseph")]

SLOTS = ["14:00-15:00", "16:00-17:00", "18:00-19:00", "19:00-20:00", "tomorrow 10:00-12:00", "tomorrow 17:00-19:00"]


def haversine_m(lat1: float, lng1: float, lat2: float, lng2: float) -> float:
    r = 6371000.0
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp, dl = p2 - p1, math.radians(lng2 - lng1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * r * math.asin(math.sqrt(a))


@dataclass
class Shipment:
    order_id: str
    customer: str
    address: str
    lat: float
    lng: float
    payment: str  # prepaid | cod
    cod_amount: int
    value: int
    items: str
    stop_no: int
    status: str = "out_for_delivery"
    slot: str | None = None
    attempts: int = 0
    notes: list[str] = field(default_factory=list)
    photo: str | None = None  # data URL of the latest damage photo (demo only)

    def public(self) -> dict[str, Any]:
        d = asdict(self)
        d.pop("photo", None)
        d["has_photo"] = bool(self.photo)
        d["customer_phone"] = "+91 98XXX X" + self.order_id[-4:]  # masked, fictional
        return d


@dataclass
class Approval:
    id: str
    order_id: str
    kind: str  # refund | cod_waiver | high_value_return | gps_override
    amount: int
    reason: str
    rider_id: str
    created: float
    action: dict[str, Any]
    status: str = "pending"  # pending | approved | rejected
    decided: float | None = None
    decided_by: str | None = None
    note: str | None = None

    def public(self) -> dict[str, Any]:
        d = asdict(self)
        d["wait_s"] = round((self.decided or time.time()) - self.created, 1)
        return d


class Store:
    """Thread-safe store. One instance per process (Cloud Run runs a single instance for the demo)."""

    def __init__(self, seed: int = 7) -> None:
        self.lock = threading.RLock()
        self.seed = seed
        self.reset()

    # ------------------------------------------------------------------ setup
    def reset(self) -> None:
        with self.lock:
            self.rider = {"id": "R-07", "name": "Rahul", "hub": HUB["id"], "lat": _STOPS[0][3] + 0.0001, "lng": _STOPS[0][4] + 0.0001,
                          "location_mode": "at_stop", "current_stop": 1}
            self.shipments: dict[str, Shipment] = {}
            for i, (oid, cust, addr, lat, lng, pay, cod, val, items) in enumerate(_STOPS, start=1):
                self.shipments[oid] = Shipment(oid, cust, addr, lat, lng, pay, cod, val, items, stop_no=i)
            self.approvals: dict[str, Approval] = {}
            self.actions: list[dict[str, Any]] = []  # executed actions (for undo + audit)
            self.messages: list[dict[str, Any]] = []  # customer messages sent (WhatsApp/SMS sandbox)
            self.claims: list[dict[str, Any]] = []
            self.history = self._seed_history()
            self._approval_seq = 100

    def _seed_history(self) -> list[dict[str, Any]]:
        rnd = random.Random(self.seed)
        now = time.time()
        rows = []
        weights = [0.34, 0.14, 0.12, 0.12, 0.08, 0.20]
        for i in range(420):
            reason = rnd.choices(REASONS, weights)[0]
            area = rnd.choice(AREAS)
            if reason == "wrong_address" and rnd.random() < 0.5:
                area = "Jogeshwari West"  # a visible pattern for the hub agent to find
            rid, rname = rnd.choice(RIDERS)
            resolved_voice = rnd.random() < 0.6
            rows.append({
                "id": f"EX-{1000 + i}", "ts": now - rnd.uniform(0, 14 * 86400), "reason": reason, "area": area,
                "rider_id": rid, "rider": rname,
                "resolution_s": int(rnd.uniform(18, 60) if resolved_voice else rnd.uniform(150, 600)),
                "channel": "voice" if resolved_voice else "app+call",
                "converted_same_day": reason in ("customer_unavailable", "rescheduled") and rnd.random() < 0.45,
            })
        return rows

    # ----------------------------------------------------------------- helpers
    def next_approval_id(self) -> str:
        with self.lock:
            self._approval_seq += 1
            return f"AP-{self._approval_seq}"

    def find(self, order_id: str) -> Shipment | None:
        oid = "".join(ch for ch in str(order_id) if ch.isdigit())
        return self.shipments.get(oid)

    def similar_ids(self, order_id: str) -> list[str]:
        oid = "".join(ch for ch in str(order_id) if ch.isdigit())
        out = []
        for k in self.shipments:
            same_digits = sorted(k) == sorted(oid)
            diff = sum(1 for a, b in zip(k, oid) if a != b) + abs(len(k) - len(oid))
            if k != oid and (same_digits or diff <= 1):
                out.append(k)
        return out

    def rider_distance_m(self, s: Shipment) -> float:
        return haversine_m(self.rider["lat"], self.rider["lng"], s.lat, s.lng)

    def set_location_mode(self, mode: str) -> dict[str, Any]:
        """Demo control: put the rider at the current stop or ~1.5 km away (to show the fake-attempt guard)."""
        with self.lock:
            stop = self.current_stop()
            if mode == "far":
                self.rider.update(lat=HUB["lat"] + 0.004, lng=HUB["lng"] + 0.006, location_mode="far")
            else:
                self.rider.update(lat=stop.lat + 0.0001, lng=stop.lng + 0.0001, location_mode="at_stop")
            return dict(self.rider)

    def set_gps(self, lat: float, lng: float) -> None:
        with self.lock:
            self.rider.update(lat=lat, lng=lng, location_mode="device")

    def current_stop(self) -> Shipment:
        open_ = sorted((s for s in self.shipments.values() if s.status == "out_for_delivery"), key=lambda s: s.stop_no)
        return open_[0] if open_ else sorted(self.shipments.values(), key=lambda s: s.stop_no)[-1]

    def kpis(self) -> dict[str, Any]:
        with self.lock:
            today = time.time() - 86400
            recent = [h for h in self.history if h["ts"] >= today]
            live = [a for a in self.actions if not a.get("undone")]
            decided = [a for a in self.approvals.values() if a.decided]
            return {
                "exceptions_today": len(recent) + len(live),
                "resolved_by_voice": len([a for a in live if a.get("channel") in ("voice", "sim", "offline")]),
                "pending_approvals": len([a for a in self.approvals.values() if a.status == "pending"]),
                "avg_approval_wait_s": round(sum(a.decided - a.created for a in decided) / len(decided), 1) if decided else None,
                "blocked_fake_attempts": len([a for a in self.actions if a.get("kind") == "blocked_gps"]),
            }


STORE = Store()
