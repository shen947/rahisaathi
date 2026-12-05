// Hub supervisor console: decisions with context, map, live activity, today's numbers, the hub agent.
import { describeEvent, logLine, esc } from '/static/describe.js';
import { renderTickets, bindTickets } from '/static/tickets.js';
import { makeMap } from '/static/map.js';

const $ = (id) => document.getElementById(id);
let updateMap = () => {};

async function refresh() {
  const s = await (await fetch('/api/state')).json();
  const byId = Object.fromEntries(s.shipments.map((x) => [x.order_id, x]));
  const k = s.kpis;
  $('kpis').innerHTML = [
    [k.exceptions_today, 'delivery exceptions today'],
    [k.resolved_by_voice, 'resolved by voice, live'],
    [k.pending_approvals, 'waiting for you'],
    [k.avg_approval_wait_s == null ? '–' : `${k.avg_approval_wait_s} s`, 'average rider wait for a decision'],
    [k.blocked_fake_attempts, 'fake attempts blocked by GPS'],
  ].map(([v, l]) => `<div><b>${esc(v)}</b><span>${esc(l)}</span></div>`).join('');
  renderTickets($('approvals'), s.approvals, byId, { emptyText: 'Nothing waiting. Requests appear here the moment a rider needs approval.' });
  updateMap(s);
}

async function stats() {
  const s = await (await fetch('/api/hub/stats?days=7')).json();
  const bars = (rows, label) => {
    const max = Math.max(...rows.map((r) => r.count), 1);
    return rows.slice(0, 6).map((r) => `<div class="bar"><span class="bar-l">${esc(label(r.group))}</span><span class="bar-t"><i style="width:${(r.count / max) * 100}%"></i></span><b>${r.count}</b></div>`).join('');
  };
  const voice = s.by_channel.find((c) => c.group === 'voice'), app = s.by_channel.find((c) => c.group !== 'voice');
  $('stats').innerHTML = `
    <div><h3>By area</h3>${bars(s.by_area, (g) => g)}</div>
    <div><h3>By reason</h3>${bars(s.by_reason, (g) => g.replace(/_/g, ' '))}</div>
    ${voice && app ? `<p class="lede wide">Resolved by voice in <b>${voice.avg_resolution_s} s</b> on average, against <b>${app.avg_resolution_s} s</b> with app taps and calls (synthetic 7-day history, ${s.total} exceptions).</p>` : ''}`;
}

bindTickets($('approvals'), refresh);

function handle(ev) {
  if (ev.type === 'hello') { (ev.recent || []).forEach(handle); return; }
  if (ev.type === 'reset') { $('feed').innerHTML = ''; return refresh(); }
  const d = describeEvent(ev);
  if (d) logLine($('feed'), ev, d);
  if (['tool', 'approval_created', 'approval_decided', 'photo', 'offline_synced', 'location'].includes(ev.type)) refresh();
}
function connect() {
  const ws = new WebSocket(`${location.protocol === 'https:' ? 'wss' : 'ws'}://${location.host}/ws/events`);
  ws.onmessage = (m) => handle(JSON.parse(m.data));
  ws.onclose = () => setTimeout(connect, 2000);
}

async function ask(q) {
  const log = $('askLog');
  log.insertAdjacentHTML('beforeend', `<div class="msg user">${esc(q)}</div>`);
  const out = document.createElement('div');
  out.className = 'msg agent';
  out.innerHTML = '<span class="typing"><i></i><i></i><i></i></span> Checking the hub data';
  log.appendChild(out);
  log.scrollTop = log.scrollHeight;
  try {
    const r = await (await fetch('/api/hub/ask', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ q }) })).json();
    const used = (r.tools || []).length ? `Looked at ${[...new Set(r.tools)].map((t) => t.replace(/_/g, ' ')).join(', ')}` : 'Answered without a lookup';
    out.innerHTML = `${esc((r.answer || '').replace(/\*\*/g, '').replace(/^\s*[-*]\s+/gm, '• '))}<div class="how">${esc(used)}. ${esc(r.engine)}, ${(r.ms / 1000).toFixed(1)} s.</div>`;
  } catch (e) { out.className = 'msg err'; out.textContent = `Couldn't reach the server: ${e}`; }
  log.scrollTop = log.scrollHeight;
}
$('askForm').onsubmit = (e) => { e.preventDefault(); const q = $('askInput').value.trim(); if (q) { $('askInput').value = ''; ask(q); } };
document.querySelectorAll('[data-q]').forEach((b) => (b.onclick = () => ask(b.dataset.q)));

(async () => {
  const h = await (await fetch('/api/health')).json();
  $('modeText').textContent = h.mode === 'sim' ? 'Simulation mode (no Gemini)' : `Gemini connected (${h.text_model})`;
  $('modeDot').className = `dot ${h.mode === 'sim' ? 'warn' : 'ok'}`;
})();
makeMap($('map')).then((u) => { updateMap = u; refresh(); });
refresh(); stats(); connect();
