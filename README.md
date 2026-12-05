# RahiSaathi: hands-free voice agent for delivery riders

**Built with Gemini · Hack2skill "Build with Google Gemini" · PS 02: Voice-Driven Agentic Workflow Automation**

A delivery rider on a scooter, in traffic, with a helmet on, just *says* what went wrong, in Hinglish, Hindi, Marathi or English:

> "4417 ka customer ghar pe nahi… nahi wait, **4471**. Phone bhi nahi utha raha."

RahiSaathi (Gemini Live, native audio) handles the correction, checks the order and the rider's GPS, calls and then WhatsApps the
customer, waits for the reply, **reads the action back**, reschedules on a clear "haan", re-plans the next stop and confirms by voice.
Refunds, COD shortfalls and high-value returns go to a **hub supervisor** for approval instead of executing. Everything is visible in a live
**action timeline** with per-step latency, and anything can be undone for 30 seconds.

| | |
|---|---|
| Live demo | `/`: the rider's phone, the supervisor's decisions, the route map and the trip log on one screen, with one-click scenarios |
| Rider app | `/rider`: mic, what-the-agent-is-doing status, live transcript, quick replies, trip log, map, undo, damage photo, traffic-noise injection, no-network mode |
| Hub console | `/hub`: decision tickets with photo and rider wait time, route map with geofence, failure reasons by area, KPIs, "Ask about your hub" agent |

## What makes it an agent, not a chatbot

* **Native audio, real time**: browser streams 16 kHz PCM over a WebSocket to the server, which bridges to the **Gemini Live API on Gemini Enterprise Agent Platform** (`gemini-3.8-live`, falling back to `gemini-live-2.5-flash-native-audio` if a project lacks it). 24 kHz audio streams back. Barge-in stops playback instantly.
* **Tool calling over business systems**: 11 tools (`get_shipment`, `check_rider_location`, `contact_customer`, `reschedule_delivery`, `file_damage_claim`, `settle_cod`, `start_return`, `undo_last_action`, …) over a mock delivery platform with synthetic data.
* **Safety enforced in code, not just in the prompt** (`app/tools.py`):
  * **Read-back**: every write tool first returns `needs_confirmation`. It only executes when called again for the *same order* after the rider says yes. A model that skips the read-back still cannot write.
  * **Human-in-the-loop**: refund > ₹500, any COD shortfall and returns ≥ ₹5,000 become supervisor approvals. The decision is pushed back into the live voice session as an `[UPDATE]` and spoken to the rider.
  * **Fake-attempt guard**: "customer unavailable" is blocked when the rider's GPS is more than 250 m from the address.
  * **30 s undo** by voice ("undo karo") or button; an audit event for every call.
* **Asynchronous multi-step flows**: the customer's WhatsApp reply (sandbox) arrives seconds later and the agent resumes the workflow on its own.
* **Noise**: the client adds echo cancellation and noise suppression; Gemini VAD is tuned to be slow to start on noise and quick to end on silence. A built-in **traffic-noise injector** (engine rumble + horns) mixes noise into the mic stream at two levels, so barge-in and Hinglish can be tested reproducibly.
* **Dead zones**: in offline mode the mic records voice notes into **IndexedDB** (a service worker keeps the app shell available). On reconnect they sync to `/api/offline`, where Gemini (audio in, function calls out) applies them through the same policy, judged against the **GPS captured when the note was recorded**.
* **Hub agent**: Gemini with function calling over hub data (exceptions by area / reason / rider, approvals, live route).

## Architecture

```
Rider PWA (mic → AudioWorklet 16 kHz PCM, noise injector, IndexedDB queue)
   │  WebSocket /ws/rider (audio + control)            WebSocket /ws/events (timeline)
   ▼
FastAPI on Cloud Run ── Gemini Live API (gemini-3.8-live, Agent Platform)
   │   tool calls ▼                                    ▲ [UPDATE] customer replies, supervisor decisions
   │   Policy engine: read-back · approvals · GPS guard · undo · audit
   │   Mock delivery platform (shipments, slots, WhatsApp sandbox, claims, COD)
   ├── Hub console /hub ── approvals, KPIs, "Ask about your hub" (Gemini 3.8 Flash + function calling)
   └── /api/offline ── Gemini 3.8 Flash (audio + function calling) for synced voice notes
```

## Run it

**Locally without any keys** (rule-based agent, same tools and policy; typed input):

```bash
pip install -r requirements-dev.txt
FORCE_SIM=1 uvicorn app.main:app --reload --port 8080
pytest -q
```

**Locally with Gemini**: `export GEMINI_API_KEY=…` (AI Studio), or `gcloud auth application-default login` + `GOOGLE_CLOUD_PROJECT=…`, then the same `uvicorn` command. Open http://localhost:8080 in Chrome and allow the microphone. Use earbuds so the agent doesn't hear itself.

**Cloud Run** (Cloud Shell, inside this repo):

```bash
./deploy.sh <PROJECT_ID>          # enables APIs, creates a least-privilege service account, deploys
```

No API keys are used in production: Cloud Run's service account (`roles/aiplatform.user`) authenticates to Gemini.
Optional: set `ACCESS_CODE` to protect a public demo link (`/?code=…`). Sessions are capped (`MAX_CONCURRENT_SESSIONS`, `MAX_SESSION_S`).

## Demo script (what to try)

1. "4417 ka customer ghar pe nahi… nahi wait, 4471. Phone bhi nahi utha raha." → call, then WhatsApp, then the customer's reply arrives → "Haan, kar do."
2. "Undo karo."
3. "4477 ka parcel damaged hai, box pura crushed." → 📷 photo → "haan" → approve on `/hub` → the rider hears the decision.
4. Switch GPS to "1.5 km away": "4471 customer unavailable mark kar do" → blocked by the guard.
5. Turn on 🚚 heavy traffic and interrupt the agent mid-sentence (barge-in).
6. 📶 Simulate a dead zone, record a note, go back online → it syncs and applies.

## Data & privacy

All riders, customers, phone numbers, addresses and orders are **synthetic**. Phone numbers are masked. Audio is streamed, not stored.
Photos stay in memory for the demo only.

## Repo map

`app/tools.py` tools + policy · `app/live_agent.py` Gemini Live bridge + simulation agent · `app/hub_agent.py` hub agent ·
`app/offline.py` offline note processing · `app/store.py` synthetic data · `static/` rider PWA and hub console · `tests/` pytest (20 tests) · `static/demo.*` demo view · `static/map.js` route map
