/* Public sample reports are read-only, precomputed and tied to the exact
 * shipped clip. An absent or invalid artifact bundle leaves the button hidden.
 * This code NEVER contacts AWS, creates jobs or handles private uploads. */
(() => {
  'use strict';
  const BASE = '/sample-media/public-results/';
  const SAMPLE_HASH = '05f0e673576a0ceb1f37eb83ca4a31ab9a0645f3535dc8432f0b56cb4a74186b';
  const ready = document.getElementById('public-sample-ready');
  const button = document.getElementById('public-sample-analyze');
  const result = document.getElementById('public-sample-results');
  const movie = document.getElementById('public-sample-annotated');
  const frame = document.getElementById('public-sample-report-frame');
  if (!ready || !button || !result || !movie || !frame) return;

  async function available() {
    try {
      const response = await fetch(BASE + 'manifest.json', {
        credentials: 'same-origin', mode: 'same-origin',
        redirect: 'error', cache: 'no-store'
      });
      if (!response.ok || response.status !== 200) return false;
      const raw = await response.text();
      if (raw.length > 4096) return false;
      const meta = JSON.parse(raw);
      return meta?.version === 1 &&
        meta?.source_sha256 === SAMPLE_HASH &&
        meta?.clip_seconds === 20 &&
        meta?.mode === 'precomputed-full-result' &&
        meta?.fresh_tail_seconds_at_build === 4 &&
        /^[a-f0-9]{64}$/.test(meta?.report_sha256) &&
        /^[a-f0-9]{64}$/.test(meta?.annotated_sha256);
    } catch (_) { return false; }
  }

  void available().then(ok => { if (ok) ready.hidden = false; });
  button.addEventListener('click', async () => {
    // Revalidate on click; do not expose placeholder or stale output.
    button.disabled = true;
    try {
      if (!await available()) throw Error('sample_unavailable');
      // All paths are hardcoded same-origin paths. No input URLs, query
      // parameters, bearer tokens, or untrusted media origins are accepted.
      movie.src = BASE + 'annotated.mp4';
      frame.src = BASE + 'report.html';
      result.hidden = false;
      window.StrokeSenseAutoReportFrame?.attach?.(frame);
      result.scrollIntoView?.({behavior:'smooth', block:'start'});
    } catch (_) {
      ready.hidden = true;
      movie.removeAttribute('src');
      frame.removeAttribute('src');
      result.hidden = true;
    } finally {
      button.disabled = false;
    }
  });
})();
