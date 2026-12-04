// Turns raw agent events into plain-language trip-log lines (shared by rider app and hub console).
const slotOf = (a) => (a && a.slot) || '';
const rs = (n) => `₹${Number(n).toLocaleString('en-IN')}`;

export function describeTool(ev) {
  if (ev.status === 'pending_approval') return null; // the 'Asked the supervisor' line covers it
  const a = ev.args || {}, r = ev.result || {}, st = ev.status, id = a.order_id ? `#${String(a.order_id).replace(/\D/g, '')}` : '';
  const pending = st === 'needs_confirmation', approval = st === 'pending_approval';
  let what = '', flag = '';
  switch (ev.name) {
    case 'get_shipment': what = st === 'not_found' ? `Order ${id} not on the route${r.similar_order_ids?.length ? `; asked: ${r.similar_order_ids.map((x) => '#' + x).join(' or ')}?` : ''}` : `Looked up order ${id}`; flag = st === 'not_found' ? 'wait' : ''; break;
    case 'check_rider_location': what = `Checked GPS: ${r.distance_m} m from the address`; flag = r.within_geofence ? '' : 'stop'; break;
    case 'get_delivery_slots': what = `Fetched open delivery slots for ${id}`; break;
    case 'contact_customer': what = a.channel === 'call' ? `Called the customer of ${id}: ${r.result === 'no_answer' ? 'no answer' : r.result}` : `Sent the customer of ${id} slot options on WhatsApp`; break;
    case 'next_stop': what = 'Planned the next stop'; break;
    case 'reschedule_delivery': what = pending ? `Read back: move ${id} to ${slotOf(a)}?` : `Rescheduled ${id} to ${slotOf(a)}`; break;
    case 'mark_customer_unavailable': what = st === 'blocked' ? `Blocked "customer unavailable" for ${id}: rider is ${r.distance_m} m away` : pending ? `Read back: log a failed attempt for ${id}?` : `Logged a failed attempt for ${id}`; break;
    case 'start_return': what = pending ? `Read back: return ${id} to the hub?` : approval ? `Return of ${id} sent to the supervisor` : `Started return of ${id} to the hub`; break;
    case 'file_damage_claim': what = pending ? `Read back: damage claim for ${id}?` : approval ? `Damage refund for ${id} sent to the supervisor` : `Filed damage claim for ${id}`; break;
    case 'settle_cod': what = pending ? `Read back: record ${rs(a.amount_collected)} collected for ${id}?` : approval ? `Cash shortfall on ${id} sent to the supervisor` : `Recorded ${rs(a.amount_collected)} for ${id}`; break;
    case 'undo_last_action': what = st === 'undone' ? `Undid: ${r.undone}` : st === 'expired' ? 'Undo window had passed' : 'Nothing to undo'; break;
    default: what = ev.name;
  }
  if (!flag) flag = st === 'done' || st === 'undone' ? 'done' : approval || pending ? 'wait' : st === 'blocked' || st === 'error' ? 'stop' : '';
  const via = ev.channel === 'offline' ? 'from an offline voice note' : '';
  return { what, flag, detail: [via, ev.name].filter(Boolean).join(', ') };
}

export function describeEvent(ev) {
  switch (ev.type) {
    case 'tool': return describeTool(ev);
    case 'approval_created': return { what: `Asked the supervisor: ${ev.approval.kind.replace(/_/g, ' ')} of ${rs(ev.approval.amount)} for #${ev.approval.order_id}`, flag: 'wait' };
    case 'approval_decided': return ev.approval.status === 'cancelled' ? { what: `Rider cancelled request ${ev.approval.id}`, flag: 'stop' }
      : { what: `Supervisor ${ev.approval.status} the ${ev.approval.kind.replace(/_/g, ' ')} for #${ev.approval.order_id}`, detail: `rider waited ${ev.approval.wait_s} s`, flag: ev.approval.status === 'approved' ? 'done' : 'stop' };
    case 'customer_reply': return { what: `Customer of #${ev.order_id} replied: “${ev.text}”`, flag: 'info' };
    case 'guard': return null; // shown by the blocked tool line
    case 'customer_msg': return null;
    case 'offline_synced': return { what: `Offline voice note synced: ${ev.reply || 'done'}`, detail: `${ev.engine}, ${ev.ms} ms`, flag: 'info' };
    case 'photo': return { what: `Damage photo added to #${ev.order_id}`, flag: 'info' };
    default: return null;
  }
}

export const esc = (s) => String(s ?? '').replace(/[&<>"]/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c]));

export function logLine(listEl, ev, d) {
  const empty = listEl.querySelector('.empty-row');
  if (empty) empty.parentElement.remove();
  const li = document.createElement('li');
  li.className = `fresh ${d.flag ? 'flag-' + d.flag : ''}`;
  const t = new Date((ev.ts || Date.now() / 1000) * 1000).toLocaleTimeString('en-IN', { hour: '2-digit', minute: '2-digit', second: '2-digit', hour12: false });
  li.innerHTML = `<time>${t}</time><span class="what">${esc(d.what)}${d.detail ? `<small>${esc(d.detail)}</small>` : ''}</span><span class="ms">${ev.ms != null ? ev.ms + ' ms' : ''}</span>`;
  listEl.prepend(li);
  while (listEl.children.length > 80) listEl.lastChild.remove();
}
