// IndexedDB queue for voice notes recorded in dead zones.
const DB = 'rahisaathi', STORE = 'notes';
function open() {
  return new Promise((res, rej) => {
    const r = indexedDB.open(DB, 1);
    r.onupgradeneeded = () => r.result.createObjectStore(STORE, { keyPath: 'id' });
    r.onsuccess = () => res(r.result);
    r.onerror = () => rej(r.error);
  });
}
async function tx(mode, fn) {
  const db = await open();
  return new Promise((res, rej) => {
    const t = db.transaction(STORE, mode);
    const out = fn(t.objectStore(STORE));
    t.oncomplete = () => res(out && out.result !== undefined ? out.result : out);
    t.onerror = () => rej(t.error);
  });
}
export const queueNote = (note) => tx('readwrite', (s) => s.put(note));
export const deleteNote = (id) => tx('readwrite', (s) => s.delete(id));
export const listNotes = () => tx('readonly', (s) => s.getAll()).then((r) => (r || []).sort((a, b) => a.recorded_at - b.recorded_at));
