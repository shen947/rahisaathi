// Supervisor decision tickets (shared by the hub console and the demo page).
import { esc } from '/static/describe.js';

const rs = (n) => `₹${Number(n).toLocaleString('en-IN')}`;
const KIND = { refund: 'Damage refund', cod_waiver: 'Cash shortfall waiver', high_value_return: 'High-value return' };

export function renderTickets(el, approvals, shipmentsById, { emptyText = 'Nothing waiting.', limit = 20 } = {}) {
  if (!approvals.length) { el.innerHTML = `<p class="lede">${esc(emptyText)}</p>`; return; }
  el.innerHTML = approvals.slice(0, limit).map((a) => {
    const sh = shipmentsById[a.order_id] || {};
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
  el.querySelectorAll('img[data-photo]').forEach(async (img) => {
    const r = await (await fetch(`/api/photo/${img.dataset.photo}`)).json();
    if (r.data_url) img.src = r.data_url; else img.remove();
  });
}

export function bindTickets(el, after) {
  el.addEventListener('click', async (e) => {
    const b = e.target.closest('button[data-approve]');
    if (!b) return;
    const id = b.closest('.ticket').dataset.id;
    b.closest('.row').querySelectorAll('button').forEach((x) => (x.disabled = true));
    await fetch(`/api/approvals/${id}`, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ approve: b.dataset.approve === '1' }) });
    after && after();
  });
  setInterval(() => {
    el.querySelectorAll('.waiting[data-created]').forEach((w) => {
      const s = Math.round(Date.now() / 1000 - Number(w.dataset.created));
      w.textContent = `Rider waiting ${s} s`;
      w.classList.toggle('long', s > 60);
    });
  }, 1000);
}
