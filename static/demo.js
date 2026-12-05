// Demo page: rider phone (iframe) + supervisor tickets + map + trip log, all live from the same backend.
import { describeEvent, logLine } from '/static/describe.js';
import { renderTickets, bindTickets } from '/static/tickets.js';
import { makeMap } from '/static/map.js';

const $ = (id) => document.getElementById(id);
let updateMap = () => {};
const phone = () => $('phone').contentWindow;

async function refresh() {
  const s = await (await fetch('/api/state')).json();
  const byId = Object.fromEntries(s.shipments.map((x) => [x.order_id, x]));
  renderTickets($('approvals'), s.approvals, byId, { emptyText: 'Nothing waiting. A refund or cash shortfall from the rider appears here.', limit: 3 });
  updateMap(s);
  $('gpsSel').value = s.rider.location_mode === 'far' ? 'far' : 'at_stop';
}
bindTickets($('approvals'), refresh);

async function setGps(mode) {
  await fetch('/api/location', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ mode }) });
  refresh();
}

$('scenarios').addEventListener('click', async (e) => {
  const b = e.target.closest('button[data-say]');
  if (!b) return;
  if (b.dataset.far) await setGps('far');
  phone().postMessage({ type: 'say', text: b.dataset.say }, location.origin);
  b.closest('li').classList.add('done');
  b.textContent = 'Sent ✓';
});
$('gpsSel').onchange = () => setGps($('gpsSel').value);
$('noiseSel').onchange = () => phone().postMessage({ type: 'noise', level: $('noiseSel').value }, location.origin);
$('resetBtn').onclick = async () => {
  await fetch('/api/reset', { method: 'POST' });
  document.querySelectorAll('#scenarios li').forEach((li) => { li.classList.remove('done'); li.querySelector('.send').textContent = 'Send'; });
  $('phone').src = '/rider?embed=1';
  refresh();
};

function connect() {
  const ws = new WebSocket(`${location.protocol === 'https:' ? 'wss' : 'ws'}://${location.host}/ws/events`);
  ws.onmessage = (m) => {
    const ev = JSON.parse(m.data);
    if (ev.type === 'hello') { (ev.recent || []).forEach((r) => { const d = describeEvent(r); if (d) logLine($('timeline'), r, d); }); return; }
    if (ev.type === 'reset') { $('timeline').innerHTML = ''; return refresh(); }
    const d = describeEvent(ev);
    if (d) logLine($('timeline'), ev, d);
    refresh();
  };
  ws.onclose = () => setTimeout(connect, 2000);
}

(async () => {
  const h = await (await fetch('/api/health')).json();
  $('modeText').textContent = h.mode === 'sim' ? 'Simulation mode (no Gemini)' : `Live on Gemini`;
  $('modeDot').className = `dot ${h.mode === 'sim' ? 'warn' : 'ok'}`;
})();
makeMap($('map')).then((u) => { updateMap = u; refresh(); });
refresh(); connect();
