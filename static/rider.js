// RahiSaathi rider app: streams mic audio to the server (which bridges to Gemini Live), plays the
// agent's voice, shows transcripts + the agent's action timeline, and queues voice notes offline.
import { queueNote, listNotes, deleteNote } from '/static/offline-queue.js';
import { describeEvent, logLine, esc } from '/static/describe.js';
import { makeMap } from '/static/map.js';

const $ = (id) => document.getElementById(id);
const state = { ws: null, ctx: null, worklet: null, micStream: null, live: false, mode: 'sim', turns: 0,
  lastSpeech: 0, awaitingReply: false, playHead: 0, sources: [], noiseGain: null, analyser: null,
  deadZone: false, recorder: null, focusOrder: null, undoUntil: 0, agentBubble: null, userBubble: null, shipments: [] };
const params = new URLSearchParams(location.search);
const code = params.get('code') || '';
if (params.get('embed') === '1') document.body.classList.add('embed');
let updateMap = () => {};

// ------------------------------------------------------------------ agent state (what the agent is doing right now)
const TOOL_LABEL = {
  get_shipment: 'Looking up the order', check_rider_location: 'Checking your GPS', contact_customer: 'Contacting the customer',
  get_delivery_slots: 'Finding open slots', next_stop: 'Planning the next stop', reschedule_delivery: 'Rescheduling',
  mark_customer_unavailable: 'Logging the attempt', start_return: 'Starting the return', file_damage_claim: 'Filing the claim',
  settle_cod: 'Recording the payment', undo_last_action: 'Undoing',
};
let waitingApproval = false, speakTimer = null;
function setAgentState(kind, text) {
  if (waitingApproval && (kind === 'listening' || kind === 'idle')) { kind = 'waiting'; text = 'Waiting for the supervisor. You can keep riding'; }
  $('agentState').className = `agent-state ${kind}`;
  $('agentStateText').textContent = text;
}
function settle() {
  const msgs = $('chat').querySelectorAll('.msg');
  const last = msgs[msgs.length - 1];
  const asked = last && last.classList.contains('agent') && /\?[^?.!]{0,40}$/.test(last.textContent.trim());
  if (asked) {
    const yn = /haan|nahi|yes|no\b/i.test(last.textContent);
    return setAgentState('asking', yn ? 'Your turn: “haan” or “nahi”?' : 'Your turn: answer the question');
  }
  setAgentState(state.live ? 'listening' : 'idle', state.live ? 'Listening' : 'Ready when you are');
}

// ------------------------------------------------------------------ UI helpers
function bubble(kind, text) {
  const empty = $('chatEmpty'); if (empty) empty.remove();
  const d = document.createElement('div');
  d.className = `msg ${kind}`;
  d.textContent = text;
  $('chat').appendChild(d);
  $('chat').scrollTop = $('chat').scrollHeight;
  return d;
}
function appendTo(kind, text) {
  const empty = $('chatEmpty'); if (empty) empty.remove();
  const key = kind === 'agent' ? 'agentBubble' : 'userBubble';
  if (!state[key]) state[key] = bubble(kind, '');
  const prev = state[key].textContent;
  state[key].textContent += (/[.?!।]$/.test(prev) && /^\S/.test(text) ? ' ' : '') + text;
  $('chat').scrollTop = $('chat').scrollHeight;
}
function endTurn() { state.agentBubble = null; state.userBubble = null; }

// ------------------------------------------------------------------ state + route
async function refresh() {
  try {
    const s = await (await fetch('/api/state')).json();
    state.shipments = s.shipments;
    const cur = s.shipments.find((x) => x.order_id === s.current_stop);
    if (cur) {
      $('stopId').textContent = `#${cur.order_id}`;
      $('stopCust').textContent = cur.customer;
      $('stopAddr').textContent = cur.address;
      $('stopPay').textContent = cur.payment === 'cod' ? `cash ₹${cur.cod_amount}` : 'prepaid';
      const far = s.rider.location_mode === 'far';
      $('stopDist').textContent = far ? 'about 1.5 km away' : 'at the address';
      $('stopDist').className = far ? 'gps-bad' : 'gps-ok';
      $('routeProg').textContent = `Stop ${cur.stop_no} of ${s.shipments.length}`;
      if (!state.focusOrder) state.focusOrder = cur.order_id;
    }
    $('locSel').value = s.rider.location_mode === 'far' ? 'far' : 'at_stop';
    $('routeBody').innerHTML = s.shipments.map((x) => `<tr class="${x.order_id === s.current_stop ? 'cur' : ''}"><td class="n">${x.stop_no}</td><td>#${x.order_id}</td><td>${esc(x.customer)}</td><td>${x.payment === 'cod' ? 'cash ₹' + x.cod_amount : 'prepaid'}</td><td class="st-${x.status}">${x.status.replace(/_/g, ' ')}${x.slot ? ', ' + x.slot : ''}</td></tr>`).join('');
    updateMap(s);
    const p = s.policy;
    $('policyLine').textContent = `Supervisor approval needed for refunds over ₹${p.auto_refund_limit}, any cash shortfall and returns over ₹${p.high_value_return.toLocaleString('en-IN')}. Failed attempts need GPS within ${p.geofence_m} m. Undo works for ${p.undo_window_s} s.`;
  } catch (e) { /* offline */ }
}


async function health() {
  try {
    const h = await (await fetch('/api/health')).json();
    state.mode = h.mode;
    $('modeText').textContent = h.mode === 'sim' ? 'Simulation mode (no Gemini)' : 'Gemini Live';
    $('modeDot').className = `dot ${h.mode === 'sim' ? 'warn' : 'ok'}`;
  } catch { $('modeText').textContent = 'Server unreachable'; $('modeDot').className = 'dot bad'; }
}

// ------------------------------------------------------------------ events stream (timeline)
function connectEvents() {
  const ws = new WebSocket(`${location.protocol === 'https:' ? 'wss' : 'ws'}://${location.host}/ws/events`);
  ws.onmessage = (m) => {
    const ev = JSON.parse(m.data);
    if (ev.type === 'hello') { (ev.recent || []).forEach((r) => { const d = describeEvent(r); if (d) logLine($('timeline'), r, d); }); return; }
    if (ev.type === 'location') return refresh();
    if (ev.type === 'reset') { $('timeline').innerHTML = ''; waitingApproval = false; settle(); return refresh(); }
    if (ev.type === 'approval_created') { waitingApproval = true; setAgentState('waiting', 'Waiting for the supervisor. You can keep riding'); }
    if (ev.type === 'approval_decided') { waitingApproval = false; settle(); }
    if (ev.type === 'tool') {
      if (ev.args && ev.args.order_id) state.focusOrder = String(ev.args.order_id).replace(/\D/g, '') || state.focusOrder;
      if (ev.status === 'done') startUndoWindow((ev.result && ev.result.undo_window_s) || 30);
      if (ev.status === 'undone') stopUndoWindow();
    }
    const d = describeEvent(ev);
    if (d) logLine($('timeline'), ev, d);
    if (['tool', 'approval_decided', 'offline_synced'].includes(ev.type)) refresh();
  };
  ws.onclose = () => setTimeout(connectEvents, 2000);
}

// ------------------------------------------------------------------ audio out (24 kHz PCM16)
function playPcm(buf) {
  const ctx = state.ctx;
  const i16 = new Int16Array(buf);
  const f32 = new Float32Array(i16.length);
  for (let i = 0; i < i16.length; i++) f32[i] = i16[i] / 32768;
  const ab = ctx.createBuffer(1, f32.length, 24000);
  ab.copyToChannel(f32, 0);
  const src = ctx.createBufferSource();
  src.buffer = ab;
  src.connect(ctx.destination);
  const t = Math.max(ctx.currentTime + 0.02, state.playHead);
  src.start(t);
  state.playHead = t + ab.duration;
  state.sources.push(src);
  src.onended = () => { state.sources = state.sources.filter((s) => s !== src); };
}
function stopPlayback() {
  state.sources.forEach((s) => { try { s.stop(); } catch {} });
  state.sources = [];
  state.playHead = 0;
}

// ------------------------------------------------------------------ synthetic traffic noise
function makeTrafficNoise(ctx) {
  const secs = 6, sr = ctx.sampleRate, buf = ctx.createBuffer(1, secs * sr, sr), d = buf.getChannelData(0);
  let last = 0;
  for (let i = 0; i < d.length; i++) {           // brown noise = engine rumble
    const w = Math.random() * 2 - 1;
    last = (last + 0.02 * w) / 1.02;
    d[i] = last * 3.2;
  }
  for (let k = 0; k < 3; k++) {                   // a few horn honks
    const start = Math.floor((0.8 + k * 1.9 + Math.random() * 0.5) * sr), len = Math.floor(0.35 * sr), f = 380 + Math.random() * 120;
    for (let i = 0; i < len && start + i < d.length; i++) {
      const env = Math.min(1, i / 800) * Math.min(1, (len - i) / 800);
      d[start + i] += 0.35 * env * (Math.sin(2 * Math.PI * f * i / sr) + 0.5 * Math.sin(2 * Math.PI * 1.26 * f * i / sr));
    }
  }
  const src = ctx.createBufferSource();
  src.buffer = buf; src.loop = true;
  return src;
}

// ------------------------------------------------------------------ live session
async function ensureAudio() {
  if (state.ctx) return;
  state.ctx = new AudioContext();
  await state.ctx.audioWorklet.addModule('/static/capture-worklet.js');
}

async function openSession() {
  if (state.ws && state.ws.readyState <= 1) return;
  await ensureAudio();
  await state.ctx.resume();
  const ws = new WebSocket(`${location.protocol === 'https:' ? 'wss' : 'ws'}://${location.host}/ws/rider${code ? '?code=' + encodeURIComponent(code) : ''}`);
  ws.binaryType = 'arraybuffer';
  state.ws = ws;
  ws.onmessage = (m) => {
    if (m.data instanceof ArrayBuffer) {
      if (state.awaitingReply && state.lastSpeech) {
        const ms = performance.now() - state.lastSpeech;
        if (ms < 8000) $('latency').textContent = `${(ms / 1000).toFixed(2)} s`;
        state.awaitingReply = false;
      }
      playPcm(m.data);
      setAgentState('speaking', 'Speaking');
      clearTimeout(speakTimer);
      speakTimer = setTimeout(settle, Math.max(300, (state.playHead - state.ctx.currentTime) * 1000 + 250));
      return;
    }
    const ev = JSON.parse(m.data);
    if (ev.type === 'ready') { state.mode = ev.mode; bubble('sys', ev.mode === 'sim' ? 'Connected in simulation mode. Type what the rider says.' : 'Connected to Gemini Live. Speak naturally; you can interrupt.'); }
    else if (ev.type === 'user_text') { if (ev.final) { endTurn(); bubble('user', ev.text); } else { appendTo('user', ev.text); setAgentState('thinking', 'Got it, thinking'); } }
    else if (ev.type === 'agent_text') { const t = ev.text.replace(/\[UPDATE\]\s*|System note[^:]*:\s*/gi, ''); if (ev.final) bubble('agent', t); else appendTo('agent', t); }
    else if (ev.type === 'live_connected') { $('modeText').textContent = `Gemini Live (${ev.model})`; }
    else if (ev.type === 'interrupted') { stopPlayback(); settle(); bubble('sys', 'Agent stopped mid-sentence to listen.'); endTurn(); }
    else if (ev.type === 'turn_complete') { state.turns += 1; endTurn(); if (!state.sources.length && !waitingApproval) settle(); }
    else if (ev.type === 'system_update') { bubble('sys', ev.text); }
    else if (ev.type === 'tool_start') { setAgentState('working', `${TOOL_LABEL[ev.name] || 'Working'}…`); }
    else if (ev.type === 'error') { bubble('err', ev.text); }
  };
  ws.onclose = () => { state.ws = null; if (state.live) stopLive(); };
  await new Promise((res, rej) => { ws.onopen = res; ws.onerror = rej; });
}

async function startLive() {
  await ensureAudio();
  await state.ctx.resume();
  state.micStream = await navigator.mediaDevices.getUserMedia({ audio: { echoCancellation: true, noiseSuppression: true, autoGainControl: true, channelCount: 1 } });
  const mic = state.ctx.createMediaStreamSource(state.micStream);
  state.analyser = state.ctx.createAnalyser();
  state.analyser.fftSize = 1024;
  mic.connect(state.analyser);
  state.worklet = new AudioWorkletNode(state.ctx, 'capture-processor');
  mic.connect(state.worklet);
  const sink = state.ctx.createGain(); sink.gain.value = 0;  // keep the worklet in the rendering graph
  state.worklet.connect(sink).connect(state.ctx.destination);
  const noise = makeTrafficNoise(state.ctx);
  state.noiseGain = state.ctx.createGain();
  state.noiseGain.gain.value = Number($('noiseSel').value);
  noise.connect(state.noiseGain).connect(state.worklet);
  noise.start();
  state.noiseSrc = noise;

  await openSession();
  state.worklet.port.onmessage = (e) => { const ws = state.ws; if (ws && ws.readyState === 1 && state.mode !== 'sim') ws.send(e.data); };
  state.live = true;
  $('micBtn').classList.add('on');
  $('micLabel').textContent = 'Listening. Tap to stop';
  settle();
  drawMeter();
}

function stopLive() {
  state.live = false;
  try { state.ws && state.ws.close(); } catch {}
  state.ws = null;
  try { state.worklet && state.worklet.disconnect(); } catch {}
  try { state.noiseSrc && state.noiseSrc.stop(); } catch {}
  if (state.micStream) state.micStream.getTracks().forEach((t) => t.stop());
  state.micStream = null;
  stopPlayback();
  $('micBtn').classList.remove('on');
  $('micLabel').textContent = 'Start talking';
  settle();
}

function drawMeter() {
  const c = $('meter'), g = c.getContext('2d'), data = new Float32Array(1024);
  let floor = 0.01;
  const loop = () => {
    if (!state.live || !state.analyser) { g.clearRect(0, 0, c.width, c.height); return; }
    state.analyser.getFloatTimeDomainData(data);
    let sum = 0;
    for (const v of data) sum += v * v;
    const rms = Math.sqrt(sum / data.length);
    floor = Math.min(floor * 1.002 + 0.00002, rms < floor ? rms : floor * 1.002);
    if (rms > Math.max(0.02, floor * 3)) {
      state.lastSpeech = performance.now(); state.awaitingReply = true;
      if (!state.sources.length && !$('agentState').classList.contains('working')) setAgentState('hearing', 'Hearing you');
    }
    g.clearRect(0, 0, c.width, c.height);
    const w = Math.min(c.width, rms * c.width * 6);
    g.fillStyle = rms > Math.max(0.02, floor * 3) ? '#0b7a3e' : '#7d848b';
    g.fillRect(0, 0, w, c.height);
    requestAnimationFrame(loop);
  };
  loop();
}

// ------------------------------------------------------------------ undo window
let undoTimer = null;
function startUndoWindow(secs) {
  state.undoUntil = Date.now() + secs * 1000;
  $('undoBtn').disabled = false;
  clearInterval(undoTimer);
  undoTimer = setInterval(() => {
    const left = Math.ceil((state.undoUntil - Date.now()) / 1000);
    if (left <= 0) return stopUndoWindow();
    $('undoTimer').textContent = `(${left}s)`;
  }, 250);
}
function stopUndoWindow() { clearInterval(undoTimer); $('undoBtn').disabled = true; $('undoTimer').textContent = ''; }

// ------------------------------------------------------------------ offline voice notes
async function updateQueued() { $('queued').textContent = (await listNotes()).length; }
async function recordNote() {
  if (state.recorder) { state.recorder.stop(); return; }
  const stream = await navigator.mediaDevices.getUserMedia({ audio: { echoCancellation: true, noiseSuppression: true } });
  const rec = new MediaRecorder(stream);
  const chunks = [];
  const st = await (await fetch('/api/state').catch(() => null))?.json?.().catch(() => null);
  const gps = st ? { lat: st.rider.lat, lng: st.rider.lng } : {};
  rec.ondataavailable = (e) => chunks.push(e.data);
  rec.onstop = async () => {
    stream.getTracks().forEach((t) => t.stop());
    state.recorder = null;
    $('micBtn').classList.remove('rec');
    $('micLabel').textContent = 'Record a voice note';
    const blob = new Blob(chunks, { type: rec.mimeType || 'audio/webm' });
    await queueNote({ id: Math.random().toString(36).slice(2, 8), blob, mime: blob.type, recorded_at: Date.now() / 1000, ...gps });
    bubble('sys', 'Voice note saved on the phone. It syncs when the network is back.');
    updateQueued();
  };
  rec.start();
  state.recorder = rec;
  $('micBtn').classList.add('rec');
  $('micLabel').textContent = 'Recording. Tap to save';
}
async function syncNotes() {
  if (state.deadZone || !navigator.onLine) return;
  for (const n of await listNotes()) {
    const fd = new FormData();
    if (n.blob) fd.append('audio', n.blob, 'note.webm');
    fd.append('meta', JSON.stringify({ id: n.id, lat: n.lat, lng: n.lng, recorded_at: n.recorded_at, text: n.text || null }));
    try {
      const r = await fetch('/api/offline', { method: 'POST', body: fd });
      if (!r.ok) throw new Error(r.status);
      const out = await r.json();
      bubble('agent', `Synced voice note: ${out.reply || 'done'}`);
      await deleteNote(n.id);
    } catch (e) { bubble('err', `Sync failed, will retry: ${e}`); break; }
  }
  updateQueued();
}
function setDeadZone(on) {
  state.deadZone = on;
  $('offlineBar').classList.toggle('hidden', !on);
  $('deadBtn').textContent = on ? 'Back online' : 'Simulate no network';
  $('netText').textContent = on ? 'No network' : 'Online';
  $('netDot').className = `dot ${on ? 'bad' : 'ok'}`;
  $('micLabel').textContent = on ? 'Record a voice note' : 'Start talking';
  if (on && state.live) stopLive();
  if (!on) syncNotes();
}

// ------------------------------------------------------------------ wiring
$('micBtn').onclick = async () => {
  try {
    if (state.deadZone || !navigator.onLine) return recordNote();
    if (state.live) stopLive(); else await startLive();
  } catch (e) { bubble('err', `Microphone/connection error: ${e.message || e}`); stopLive(); }
};
async function sendText(text) {
  if (state.deadZone) {
    await queueNote({ id: Math.random().toString(36).slice(2, 8), text, recorded_at: Date.now() / 1000 });
    bubble('sys', 'Note saved on the phone. It syncs when the network is back.');
    return updateQueued();
  }
  if (!state.ws) { await openSession().catch((err) => bubble('err', String(err))); await new Promise((r) => setTimeout(r, 400)); }
  if (state.mode === 'sim') bubble('user', text);
  state.lastSpeech = performance.now(); state.awaitingReply = true;
  setAgentState('thinking', 'Got it, thinking');
  state.ws && state.ws.readyState === 1 && state.ws.send(JSON.stringify({ type: 'text', text }));
}
$('typeForm').onsubmit = (e) => {
  e.preventDefault();
  const text = $('typeInput').value.trim();
  if (!text) return;
  $('typeInput').value = '';
  sendText(text);
};
document.querySelectorAll('[data-say]').forEach((b) => (b.onclick = () => sendText(b.dataset.say)));
window.addEventListener('message', (e) => {
  if (e.origin !== location.origin || !e.data) return;
  if (e.data.type === 'say' && e.data.text) sendText(String(e.data.text).slice(0, 300));
  if (e.data.type === 'location') { $('locSel').value = e.data.mode; $('locSel').onchange(); }
  if (e.data.type === 'noise') { $('noiseSel').value = e.data.level; $('noiseSel').onchange(); }
});
$('undoBtn').onclick = async () => {
  if (state.ws && state.ws.readyState === 1) state.ws.send(JSON.stringify({ type: 'undo' }));
  else { const r = await (await fetch('/api/undo', { method: 'POST' })).json(); bubble('sys', `Undo: ${r.status}`); }
};
$('noiseSel').onchange = () => { if (state.noiseGain) state.noiseGain.gain.value = Number($('noiseSel').value); };
$('locSel').onchange = async () => {
  await fetch('/api/location', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ mode: $('locSel').value }) });
  refresh();
};
$('deadBtn').onclick = () => setDeadZone(!state.deadZone);
$('resetBtn').onclick = async () => { await fetch('/api/reset', { method: 'POST' }); refresh(); };
$('photoInput').onchange = async () => {
  const f = $('photoInput').files[0];
  if (!f) return;
  const img = await createImageBitmap(f);
  const scale = Math.min(1, 800 / Math.max(img.width, img.height));
  const c = document.createElement('canvas');
  c.width = img.width * scale; c.height = img.height * scale;
  c.getContext('2d').drawImage(img, 0, 0, c.width, c.height);
  const dataUrl = c.toDataURL('image/jpeg', 0.75);
  const oid = state.focusOrder;
  const r = await fetch('/api/photo', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ order_id: oid, data_url: dataUrl }) });
  bubble(r.ok ? 'sys' : 'err', r.ok ? `Photo added to #${oid}.` : 'Photo upload failed. Try a smaller image.');
  if (r.ok && state.ws && state.ws.readyState === 1) state.ws.send(JSON.stringify({ type: 'photo', order_id: oid }));
  $('photoInput').value = '';
};
window.addEventListener('online', () => { $('netText').textContent = 'Online'; $('netDot').className = 'dot ok'; syncNotes(); });
window.addEventListener('offline', () => { $('netText').textContent = 'No network'; $('netDot').className = 'dot bad'; });
if ('serviceWorker' in navigator) navigator.serviceWorker.register('/sw.js').catch(() => {});

if ($('map').offsetParent) makeMap($('map')).then((u) => { updateMap = u; refresh(); });
health(); refresh(); connectEvents(); updateQueued();
setInterval(refresh, 10000);
