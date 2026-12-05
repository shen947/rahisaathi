// Route map: numbered stops coloured by status, the rider's live position, and the 250 m geofence
// around the current stop (green when the rider is inside it, red when not). Leaflet + OpenStreetMap tiles.
const STATUS_COLOR = {
  out_for_delivery: '#5b6168', rescheduled: '#1f4e9c', delivered: '#0b7a3e', attempted: '#8a5a00',
  return_to_hub: '#d7261e', damaged_claim_filed: '#d7261e',
};

function loadLeaflet() {
  if (window.L) return Promise.resolve(window.L);
  return new Promise((res, rej) => {
    const css = document.createElement('link');
    css.rel = 'stylesheet';
    css.href = 'https://unpkg.com/leaflet@1.9.4/dist/leaflet.css';
    document.head.appendChild(css);
    const js = document.createElement('script');
    js.src = 'https://unpkg.com/leaflet@1.9.4/dist/leaflet.js';
    js.onload = () => res(window.L);
    js.onerror = rej;
    document.head.appendChild(js);
  });
}

export async function makeMap(el) {
  let L;
  try { L = await loadLeaflet(); } catch { el.innerHTML = '<p class="lede">Map unavailable offline.</p>'; return () => {}; }
  const map = L.map(el, { zoomControl: false, attributionControl: true, scrollWheelZoom: false }).setView([19.137, 72.826], 14);
  L.tileLayer('https://tile.openstreetmap.org/{z}/{x}/{y}.png', {
    maxZoom: 19, attribution: '&copy; OpenStreetMap contributors',
    className: 'tiles', referrerPolicy: 'strict-origin-when-cross-origin',
  }).addTo(map);
  L.control.zoom({ position: 'bottomright' }).addTo(map);
  const layer = L.layerGroup().addTo(map);
  let fitted = false;

  return function update(s) {
    if (!s || !s.shipments) return;
    layer.clearLayers();
    const cur = s.shipments.find((x) => x.order_id === s.current_stop);
    const pts = [];
    s.shipments.forEach((x) => {
      const color = STATUS_COLOR[x.status] || '#5b6168';
      const isCur = x.order_id === s.current_stop;
      const icon = L.divIcon({
        className: '', iconSize: [28, 28], iconAnchor: [14, 14],
        html: `<div class="pin ${isCur ? 'pin-cur' : ''}" style="--c:${color}">${x.stop_no}</div>`,
      });
      L.marker([x.lat, x.lng], { icon, keyboard: false })
        .bindTooltip(`#${x.order_id} ${x.customer}<br>${x.status.replace(/_/g, ' ')}${x.slot ? ', ' + x.slot : ''}`, { direction: 'top' })
        .addTo(layer);
      pts.push([x.lat, x.lng]);
    });
    if (cur) {
      const inside = (cur.distance_from_rider_m ?? 0) <= (s.policy?.geofence_m || 250);
      L.circle([cur.lat, cur.lng], { radius: s.policy?.geofence_m || 250, color: inside ? '#0b7a3e' : '#d7261e', weight: 2, fillOpacity: 0.08, dashArray: '6 6' }).addTo(layer);
    }
    const r = s.rider;
    const riderIcon = L.divIcon({ className: '', iconSize: [34, 34], iconAnchor: [17, 17], html: '<div class="rider-pin" title="Rider">🛵</div>' });
    L.marker([r.lat, r.lng], { icon: riderIcon, zIndexOffset: 1000 }).bindTooltip('Rider R-07', { direction: 'right' }).addTo(layer);
    pts.push([r.lat, r.lng]);
    if (!fitted) { map.fitBounds(pts, { padding: [24, 24] }); fitted = true; }
  };
}
