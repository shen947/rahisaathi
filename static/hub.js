// Hub supervisor console: decisions with context, live activity, today's numbers and the hub agent.
import { describeEvent, logLine, esc } from '/static/describe.js';

const $ = (id) => document.getElementById(id);
const rs = (n) => `₹${Number(n).toLocaleString('en-IN')}`;
const KIND = { refund: 'Damage refund', cod_waiver: 'Cash shortfall waiver', high_value_return: 'High-value return' };
let shipments = {};

async function refresh() {
  const s = await (await fetch('/api/state')).json();
  shipments = Object.fromEntries(s.shipments.map((x) => [x.order_id, x]));
  const k = s.kpis;
  $('kpis').innerHTML = [
    [k.exceptions_today, 'delivery exceptions today'],
    [k.resolved_by_voice, 'resolved by voice, live'],
    [k.pending_approvals, 'waiting for you'],
    [k.avg_approval_wait_s == null ? '–' : `${k.avg_approval_wait_s} s`, 'average rider wait for a decision'],
    [k.blocked_fake_attempts, 'fake attempts blocked by GPS'],
  ].map(([v, l]) => `<div><b>${esc(v)}</b><span>${esc(l)}</span></div>`).join('');
  renderApprovals(s.approvals);
}

function renderApprovals(list) {
  if (!list.length) return;
  $('approvals').innerHTML = list.map((a) => {
    const sh = shipments[a.order_id] || {};
    const pending = a.status === 'pending';
    return `<article class="ticket ${a.status}" data-id="${a.id}">
      <div class="row"><span class="kind">${esc(KIND[a.kind] || a.kind)} for #${a.order_id}</span><span class="amt">${rs(a.amount)}</span></div>
      <div class="meta">${esc(sh.customer)}, ${esc(sh.items)}, order value ${rs(sh.value)} (${sh.payment === 'cod' ? 'cash on delivery' : 'prepaid'}). Rider ${esc(a.rider_id)}.</div>
      <div class="quote">${esc(a.reason)}</div>
      ${sh.has_photo ? `<img data-photo="${a.order_id}" alt="Damage photo for #${a.order_id}">` : pending && a.kind === 'refund' ? '<div class="meta">No photo yet.</div>' : ''}
      <div class="row">
        ${pending ? `<span class="waiting" data-created="${a.created}">Rider waiting ${Math.round(a.wait_s)} s</span>
          <span class="row"><button class="btn no" data-approve="0">Reject</button><button class="btn ok" data-approve="1">Approve</button></span>`
        : `<span class="decided">${a.status === 'cancelled' ? 'Cancelled by the rider' : `${a.status === 'approved' ? 'Approved' : 'Rejected'} by ${esc(a.decided_by)}`} after ${Math.round(a.wait_s)} s</span>`}
      </div>
    </article>`;
  }).join('');
  document.querySelectorAll('img[data-photo]').forEach(async (img) => {
    const r = await (await fetch(`/api/photo/${img.dataset.photo}`)).json();
    if (r.data_url) img.src = r.data_url; else img.remove();
  });
}

$('approvals').addEventListener('click', async (e) => {
  const b = e.target.closest('button[data-approve]');
  if (!b) return;
  const id = b.closest('.ticket').dataset.id;
  b.closest('.row').querySelectorAll('button').forEach((x) => (x.disabled = true));
  await fetch(`/api/approvals/${id}`, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ approve: b.dataset.approve === '1' }) });
  refresh();
});

setInterval(() => {
  document.querySelectorAll('.waiting[data-created]').forEach((el) => {
    const s = Math.round(Date.now() / 1000 - Number(el.dataset.created));
    el.textContent = `Rider waiting ${s} s`;
    el.classList.toggle('long', s > 60);
  });
}, 1000);

function handle(ev) {
  if (ev.type === 'hello') { (ev.recent || []).forEach(handle); return; }
  if (ev.type === 'reset') { $('feed').innerHTML = ''; return refresh(); }
  const d = describeEvent(ev);
  if (d) logLine($('feed'), ev, d);
  if (['tool', 'approval_created', 'approval_decided', 'photo', 'offline_synced'].includes(ev.type)) refresh();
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
  out.textContent = 'Checking the data…';
  log.appendChild(out);
  log.scrollTop = log.scrollHeight;
  try {
    const r = await (await fetch('/api/hub/ask', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ q }) })).json();
    const used = (r.tools || []).length ? `Looked at ${r.tools.map((t) => t.replace(/_/g, ' ')).join(', ')}` : 'Answered without a lookup';
    out.innerHTML = `${esc((r.answer || '').replace(/\*\*/g, '').replace(/^\s*[-*]\s+/gm, '• '))}<div class="how">${esc(used)}. ${esc(r.engine)}, ${r.ms} ms.</div>`;
  } catch (e) { out.className = 'msg err'; out.textContent = `Couldn't reach the server: ${e}`; }
  log.scrollTop = log.scrollHeight;
}
$('askForm').onsubmit = (e) => { e.preventDefault(); const q = $('askInput').value.trim(); if (q) { $('askInput').value = ''; ask(q); } };
document.querySelectorAll('[data-q]').forEach((b) => (b.onclick = () => ask(b.dataset.q)));

(async () => {
  const h = await (await fetch('/api/health')).json();
  $('modeText').textContent = h.mode === 'sim' ? 'Simulation mode (no Gemini)' : 'Gemini connected';
  $('modeDot').className = `dot ${h.mode === 'sim' ? 'warn' : 'ok'}`;
})();
refresh(); connect();
