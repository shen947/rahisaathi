# RahiSaathi: a hands-free voice co-pilot that keeps delivery riders' hands off the phone

An open-source voice agent for two-wheeler delivery riders. **Road-safety focus: protecting two-wheeler riders and pedestrians**
by keeping the rider's eyes on the road and hands on the handlebar. Works without any cloud keys for local testing.

| | |
|---|---|
| Demo video (under 2 min), slides and write-up | [Google Drive folder](https://drive.google.com/drive/folders/1qBJdC6T3DNEQQiWs8yOO_ABfl_wDyxYv) |
| Code | this repository (`git clone https://github.com/shen947/rahisaathi`) |

---

## 1. The problem

**Road-safety focus:** protecting two-wheeler riders and pedestrians.

**Problem.** India's delivery riders spend the whole shift on a two-wheeler, and every failed delivery (customer not home, wrong
address, damaged parcel, short cash) is sorted out *on the phone*: open the app, call the customer, type a reason, take a photo,
call the hub. Riders do this at signals, while rolling and in traffic, under time pressure. Phone use while riding is a known
crash risk, and two-wheeler riders are already the largest group of road deaths in India (46.2% in 2024, MoRTH; pedestrians a
further 20.6%).

**Who and where.** Two-wheeler delivery riders (mostly men aged 18–45) in Indian cities, during delivery shifts; and the
pedestrians and other riders around them, who are hurt when a distracted rider crashes.

## 2. Solution overview

RahiSaathi lets the rider handle a failed delivery **by voice only**, with the phone in the pocket or on the mount, helmet on.
The rider just says what went wrong, in Hinglish, Hindi, Marathi or English:

> "4417 ka customer ghar pe nahi… nahi wait, **4471**. Phone bhi nahi utha raha."

The agent handles the correction, checks the order and the rider's GPS, calls and then WhatsApps the customer, waits for the
reply, **reads the action back**, and acts only on a spoken "haan". Money decisions go to a hub supervisor, and the decision is
spoken back to the rider. The rider never has to look at or type on the screen.

**Users:** the rider (voice app on the phone) and the hub supervisor (web console). **Deployer:** a delivery platform or
logistics company, as a voice layer on top of its existing rider app.

| Screen | What it is |
|---|---|
| `/` | Demo view: the rider's phone, the supervisor's decisions, the route map and the trip log on one screen, with one-click scenarios |
| `/rider` | Rider app: big mic button, spoken status, live transcript, trip log, undo, damage photo, traffic-noise injection, no-network mode |
| `/hub` | Hub console: approval tickets, route map with geofence, failure reasons by area, KPIs, "Ask about your hub" agent |

### Why this is a road-safety tool, not a convenience feature

* **Eyes on the road, hands on the handlebar.** Every workflow that used to need taps, typing and calls is a single spoken
  sentence plus a spoken "haan".
* **Built for the noise and the helmet.** Echo cancellation, noise suppression, slow-to-start voice detection on noise, and
  barge-in (the rider can interrupt the agent at any time). A built-in traffic-noise injector tests this reproducibly.
* **No pressure to fake attempts or rush.** A GPS guard blocks "customer unavailable" when the rider is more than 250 m from the
  address, so the system does not reward marking deliveries failed from the road.
* **Dead zones don't force the rider back to the screen.** Without network, the rider records a voice note; it syncs and is
  applied later.

## 3. How it works

```
Rider PWA (mic → AudioWorklet 16 kHz PCM, noise injector, IndexedDB offline queue)
   │  WebSocket /ws/rider (audio + control)            WebSocket /ws/events (timeline)
   ▼
FastAPI server ── real-time speech model (Google Gemini Live API, native audio)
   │   tool calls ▼                                    ▲ [UPDATE] customer replies, supervisor decisions
   │   Policy engine (app/tools.py): read-back · approvals · GPS guard · undo · audit
   │   Mock delivery platform (shipments, slots, WhatsApp sandbox, claims, COD), synthetic data
   ├── Hub console /hub ── approvals, KPIs, "Ask about your hub" (text model with function calling)
   └── /api/offline ── voice notes recorded in dead zones, applied through the same policy
```

* **Real-time voice.** The browser streams 16 kHz PCM over a WebSocket; the server bridges it to a real-time speech model and
  streams 24 kHz audio back. Barge-in stops playback instantly.
* **11 tools over business systems** (`get_shipment`, `check_rider_location`, `contact_customer`, `reschedule_delivery`,
  `file_damage_claim`, `settle_cod`, `start_return`, `undo_last_action`, …) on a mock delivery platform.
* **Safety enforced in code, not only in the prompt:**
  * **Read-back:** every write tool first returns `needs_confirmation`, and executes only when called again for the *same order*
    after the rider says yes. A model that skips the read-back still cannot write.
  * **Human in the loop:** refunds over ₹500, any COD shortfall and returns of ₹5,000 or more go to a supervisor.
  * **Fake-attempt guard:** "customer unavailable" is blocked beyond 250 m from the address.
  * **30-second undo** by voice ("undo karo") or button; an audit event for every call.
* **Without any cloud credentials** the app runs a rule-based agent (same tools, same policy, typed input), so anyone can try
  every workflow locally; live voice needs a Gemini API key or a Google Cloud project.

## 4. Setup and run

**Locally, no keys needed** (rule-based agent, same tools and policy; typed input). The second, no-keys demo video uses this mode.

```bash
git clone https://github.com/shen947/rahisaathi && cd rahisaathi
pip install -r requirements-dev.txt
FORCE_SIM=1 uvicorn app.main:app --port 8080
# open http://localhost:8080 and press "Send" on any scenario
pytest -q        # 20 tests
```

**Locally with live voice:** set `GEMINI_API_KEY=…` (Google AI Studio), or run `gcloud auth application-default login` and set
`GOOGLE_CLOUD_PROJECT=…`, then run the same `uvicorn` command without `FORCE_SIM`. Open http://localhost:8080 in Chrome, allow
the microphone, and use earbuds so the agent doesn't hear itself.

**Cloud Run** (Cloud Shell, inside this repo): `./deploy.sh <PROJECT_ID>` enables the APIs, creates a least-privilege service
account and deploys. No API keys are used in production. Optional: `ACCESS_CODE` protects a public demo link; sessions are
capped by `MAX_CONCURRENT_SESSIONS` and `MAX_SESSION_S`. All policy limits are environment variables (see `.env.example`).

**Things to try** (all in the demo view at `/`):

1. "4417 ka customer ghar pe nahi… nahi wait, 4471. Phone bhi nahi utha raha." → call, then WhatsApp, then the customer's reply → "Haan, kar do."
2. "Undo karo."
3. "4477 ka parcel damaged hai, box pura crushed." → photo → "haan" → approve on the hub → the rider hears the decision.
4. Set rider GPS to "1.5 km away": "4490 customer unavailable mark kar do" → blocked by the guard.
5. Turn on heavy traffic noise and interrupt the agent mid-sentence (barge-in; live voice mode).
6. Simulate a dead zone, record a note, go back online → it syncs and applies.

## 5. Data and components

* **Data:** all riders, customers, phone numbers, addresses and orders are **synthetic** (`app/store.py`). Phone numbers are
  masked. Audio is streamed, not stored. Photos stay in memory for the demo only. No real rider data was used.
* **Software components (credited):** FastAPI, Uvicorn, Pydantic, `google-genai` SDK; Google Gemini Live API (real-time speech,
  native audio) and a Gemini text model for the hub agent and offline notes; Leaflet with OpenStreetMap tiles for the map;
  browser Web Audio (AudioWorklet), IndexedDB and a service worker. Road-safety statistics: MoRTH *Road Accidents in India 2024*.
* **Cost to run:** one small container (Cloud Run scales to zero) plus per-minute speech-model charges for live sessions;
  the rider needs only a phone and a ₹300–500 wired or Bluetooth earpiece that fits under the helmet.

## 6. Results (tests, conditions, numbers, where it fails)

What is tested:

* **20 automated tests** (`pytest -q`, run in CI on every push): read-back is required and bound to the same order; supervisor
  approvals for refunds, COD shortfalls and high-value returns; GPS guard; undo inside and after the 30 s window; offline notes go
  through the same policy; bad tool calls never crash the session; spoken "yes" verified from transcripts.
* **Scenario runs** of the four demo scenarios in live-voice mode on the deployed app (the main demo video, with heavy traffic
  noise mixed into the mic and mid-sentence interruptions) and in rule-based mode (the second, no-keys video).

Honest limits:

* **No field trial yet.** We have not measured crashes, near-misses or phone-touch rates on real riders. The road-safety impact
  below is a target with a measurement plan, not a result.
* **Speech accuracy was not benchmarked** on a labelled set of real roadside audio. Heavy rain on a helmet, wind at highway
  speed and very loud horns are expected to cause misheard order numbers; the read-back step catches these, but costs time.
* **Night and rural roads:** the voice flow does not depend on light, but weak or no network on rural roads drops live voice; the
  app falls back to recorded voice notes, which are applied later, not instantly.
* **Mock integrations:** shipments, calls, WhatsApp and payments are simulated. A real pilot needs the platform's APIs.
* **The rider still has to ride safely.** RahiSaathi removes the need to touch the phone; it cannot stop a rider who chooses to.

**Target impact and how to measure it (pilot plan):** with one hub of 50–100 riders for 4 weeks, compare against the same hub's
previous 4 weeks: (1) phone touches per failed delivery while the vehicle is moving (app telemetry; target ≥ 80% fewer),
(2) time to resolve a failed delivery, (3) self-reported and hub-recorded near-misses and crashes, (4) fake "customer
unavailable" marks blocked by the geofence.

## 7. Demo video and slides

* Demo video, slides and write-up: [Google Drive folder](https://drive.google.com/drive/folders/1qBJdC6T3DNEQQiWs8yOO_ABfl_wDyxYv)

## 8. Author and contributing

Created and maintained by **Shubham Singh** (data engineer, Mumbai), who designed and built the voice bridge, the tool and
policy engine, the rider PWA, the hub console, the tests and the deployment.

Contributions are welcome: issues and pull requests for new languages, real delivery-platform integrations, roadside audio
benchmarks and accessibility. Please run `pytest -q` before opening a pull request, and keep all sample data synthetic.

## Repo map

`app/tools.py` tools + safety policy · `app/live_agent.py` real-time voice bridge + rule-based agent · `app/hub_agent.py` hub
agent · `app/offline.py` offline voice notes · `app/store.py` synthetic data · `static/` rider PWA, hub console and demo view ·
`tests/` pytest (20 tests)

## License and credits

Released under the [MIT License](LICENSE). Third-party libraries and services are credited in section 5 and keep their own
licenses.
