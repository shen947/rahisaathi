// Hub supervisor console: approvals with context, live activity feed, KPIs and the hub agent.
const $ = (id) => document.getElementById(id);
const esc = (s) => String(s ?? '').replace(/[&<>"]/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c]));
let shipments = {};

async function refresh() {
  const s = await (await fetch('/api/state')).json();
  shipments = Object.fromEntries(s.shipments.map((x) => [x.order_id, x]));
  const k = s.kpis;
  $('kpis').innerHTML = [
    ['Exceptions today', k.exceptions_today], ['Resolved by voice (live)', k.resolved_by_voice],
    ['Pending approvals', k.pending_approvals], ['Avg approval wait', k.avg_approval_wait_s == null ? '—' : `${k.avg_approval_wait_s}s`],
    ['Fake attempts blocked', k.blocked_fake_attempts],
  ].map(([l, v]) => `<div class="kpi"><b>${esc(v)}</b><span>${esc(l)}</span></div>`).join('');
  renderApprovals(s.approvals);
}

function renderApprovals(list) {
  if (!list.length) return;
  $('approvals').innerHTML = list.map((a) => {
    const sh = shipments[a.order_id] || {};
    const pending = a.status === 'pending';
    return `<div class="approval ${a.status}" data-id="${a.id}">
      <div class="row between"><b>${esc(a.kind.replace(/_/g, ' '))} · ₹${a.amount}</b><span class="pill ${pending ? 'warn' : a.status === 'approved' ? 'ok' : 'bad'}">${esc(a.status)}</span></div>
      <div class="small">#${a.order_id} · ${esc(sh.customer)} · ${esc(sh.items)} (₹${sh.value}, ${esc(sh.payment)}) · rider ${esc(a.rider_id)}</div>
      <div class="small muted">“${esc(a.reason)}”</div>
      ${sh.has_photo ? `<img class="thumb" data-photo="${a.order_id}" alt="damage photo">` : '<div class="small muted">No photo attached</div>'}
      <div class="row between small"><span class="muted">${pending ? 'Rider waiting' : 'Decided after'} <b class="wait" data-created="${a.created}" data-decided="${a.decided || ''}">${a.wait_s}s</b></span>
      ${pending ? `<span class="row gap"><button class="btn ok" data-approve="1">Approve</button><button class="btn danger" data-approve="0">Reject</button></span>` : `<span class="muted">by ${esc(a.decided_by)}</span>`}</div>
    </div>`;
  }).join('');
  document.querySelectorAll('img[data-photo]').forEach(async (img) => {
    const r = await (await fetch(`/api/photo/${img.dataset.photo}`)).json();
    if (r.data_url) img.src = r.data_url; else img.remove();
  });
}

$('approvals').addEventListener('click', async (e) => {
  const b = e.target.closest('button[data-approve]');
  if (!b) return;
  const id = b.closest('.approval').dataset.id;
  b.disabled = true;
  await fetch(`/api/approvals/${id}`, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ approve: b.dataset.approve === '1' }) });
  refresh();
});

setInterval(() => {
  document.querySelectorAll('.wait').forEach((el) => {
    if (el.dataset.decided) return;
    el.textContent = `${Math.round(Date.now() / 1000 - Number(el.dataset.created))}s`;
  });
}, 1000);

function feed(html, cls = '') {
  const li = document.createElement('li');
  li.className = cls;
  li.innerHTML = `<time>${new Date().toLocaleTimeString([], { hour: '2-digit', minute: '2-digit', second: '2-digit' })}</time>${html}`;
  $('feed').prepend(li);
  while ($('feed').children.length > 80) $('feed').lastChild.remove();
}

function connect() {
  const ws = new WebSocket(`${location.protocol === 'https:' ? 'wss' : 'ws'}://${location.host}/ws/events`);
  ws.onmessage = (m) => handle(JSON.parse(m.data));
  ws.onclose = () => setTimeout(connect, 2000);
}

function handle(ev) {
  {
    if (ev.type === 'hello') { $('feed').innerHTML = ''; (ev.recent || []).forEach(handle); return; }
    if (ev.type === 'tool' && !['get_delivery_slots'].includes(ev.name)) {
      feed(`rider R-07 · <code>${esc(ev.name)}</code> ${ev.args && ev.args.order_id ? '#' + esc(ev.args.order_id) : ''} → <b>${esc((ev.status || '').replace(/_/g, ' '))}</b> <span class="ms">${ev.ms} ms</span>`,
        ev.status === 'blocked' ? 'bad' : ev.status === 'done' ? 'ok' : '');
    } else if (ev.type === 'approval_created') {
      feed(`🧑‍💼 New approval: ${esc(ev.approval.kind.replace(/_/g, ' '))} ₹${ev.approval.amount} #${ev.approval.order_id}`, 'warn');
      try { new Audio('data:audio/wav;base64,UklGRiQAAABXQVZFZm10IBAAAAABAAEAQB8AAEAfAAABAAgAZGF0YQAAAAA=').play(); } catch {}
    } else if (ev.type === 'approval_decided') {
      feed(`🧑‍💼 ${esc(ev.approval.id)} ${esc(ev.approval.status)} after ${ev.approval.wait_s}s`, ev.approval.status === 'approved' ? 'ok' : 'bad');
    } else if (ev.type === 'guard') {
      feed(`🛡️ ${esc(ev.text)} (#${esc(ev.order_id)})`, 'bad');
    } else if (ev.type === 'customer_reply') {
      feed(`💬 Customer #${esc(ev.order_id)}: “${esc(ev.text)}”`);
    } else if (ev.type === 'offline_synced') {
      feed(`📶 Offline voice note synced: ${esc(ev.reply)}`);
    } else if (ev.type === 'location') {
      return;
    }
    refresh();
  }
}

async function ask(q) {
  const log = $('askLog');
  log.insertAdjacentHTML('beforeend', `<div class="msg user">${esc(q)}</div>`);
  const pending = document.createElement('div');
  pending.className = 'msg sys';
  pending.textContent = 'thinking…';
  log.appendChild(pending);
  log.scrollTop = log.scrollHeight;
  try {
    const r = await (await fetch('/api/hub/ask', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ q }) })).json();
    pending.className = 'msg agent';
    pending.innerHTML = `${esc(r.answer)}<div class="tiny muted">${esc(r.engine)} · tools: ${esc((r.tools || []).join(', ') || '—')} · ${r.ms} ms</div>`;
  } catch (e) { pending.className = 'msg err'; pending.textContent = String(e); }
  log.scrollTop = log.scrollHeight;
}
$('askForm').onsubmit = (e) => { e.preventDefault(); const q = $('askInput').value.trim(); if (q) { $('askInput').value = ''; ask(q); } };
document.querySelectorAll('[data-q]').forEach((b) => (b.onclick = () => ask(b.dataset.q)));

(async () => {
  const h = await (await fetch('/api/health')).json();
  $('modeBadge').textContent = h.mode === 'sim' ? 'Simulation (no Gemini creds)' : `Gemini · ${h.text_model}`;
  $('modeBadge').className = `badge ${h.mode === 'sim' ? 'warn' : 'ok'}`;
})();
refresh(); connect();
