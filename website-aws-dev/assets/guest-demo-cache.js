/* One public demo per browser; no private uploads or signed URLs are persisted. */
(() => {
  'use strict';
  if (!window.indexedDB) return;
  const NAME = 'strokesense-public-demo-v1';
  const STORE = 'latest';
  const LIMIT = 120 * 1024 * 1024;
  function transaction(mode, work) {
    return new Promise((resolve, reject) => {
      const open = window.indexedDB.open(NAME, 1);
      open.onupgradeneeded = () => open.result.createObjectStore(STORE);
      open.onerror = () => reject(Error('Demo storage is unavailable.'));
      open.onblocked = () => reject(Error('Demo storage is blocked.'));
      open.onsuccess = () => {
        const db = open.result;
        let tx, value;
        try {
          tx = db.transaction(STORE, mode);
          tx.oncomplete = () => { db.close(); resolve(value); };
          tx.onerror = tx.onabort = () => { db.close(); reject(Error('Could not save the demo in this browser.')); };
          work(tx.objectStore(STORE), result => { value = result; });
        } catch (error) { db.close(); reject(error); }
      };
    });
  }
  function read() {
    return transaction('readonly', (store, done) => {
      const req = store.get('result');
      req.onsuccess = () => done(req.result || null);
    });
  }
  function save(token, report) {
    // Keep only display data for the verified public clip.
    const record = {token, report: {job_id: report.job_id, schema_version: report.schema_version,
      report_html: report.report_html, metrics: report.metrics, coaching: report.coaching}, video: null};
    return transaction('readwrite', store => store.put(record, 'result'));
  }
  function saveVideo(token, job, blob) {
    if (!(blob instanceof Blob) || !blob.size || blob.size > LIMIT || blob.type !== 'video/mp4')
      return Promise.reject(Error('Invalid saved video.'));
    return transaction('readwrite', (store, done) => {
      const req = store.get('result');
      req.onsuccess = () => {
        const record = req.result;
        // A delayed download must never recreate a deleted/replaced report.
        if (!record || record.token !== token || record.report.job_id !== job) { done(false); return; }
        record.video = blob;
        store.put(record, 'result');
        done(true);
      };
    });
  }
  function remove() { return transaction('readwrite', store => store.delete('result')); }
  async function downloadVideo(url, signal) {
    const response = await fetch(url, {method:'GET', credentials:'omit', cache:'no-store',
      redirect:'error', signal});
    if (!response.ok) throw Error('Video download failed.');
    const declared = Number(response.headers.get('Content-Length') || 0);
    if (declared > LIMIT || declared < 0) throw Error('Video is too large to save.');
    const type = (response.headers.get('Content-Type') || '').split(';')[0].toLowerCase();
    if (type !== 'video/mp4' && type !== 'application/octet-stream') throw Error('Invalid video response.');
    const reader = response.body?.getReader();
    if (!reader) throw Error('Streaming video download is unavailable.');
    let total = 0;
    const chunks = [];
    try {
      while (true) {
        const {done, value} = await reader.read();
        if (done) break;
        total += value.byteLength;
        if (total > LIMIT) throw Error('Video is too large to save.');
        chunks.push(value);
      }
    } finally {
      try { await reader.cancel(); } catch (_) {}
    }
    const blob = new Blob(chunks, {type:'video/mp4'});
    const header = new Uint8Array(await blob.slice(0, 12).arrayBuffer());
    if (header.length < 12 || String.fromCharCode(...header.slice(4,8)) !== 'ftyp')
      throw Error('Invalid MP4 video.');
    return blob;
  }
  window.StrokeSenseGuestCache = Object.freeze({read, save, saveVideo, remove, downloadVideo});
})();
