/* Fixed public sample. Never attaches Cognito tokens or uploads a visitor file. */
(() => {
  'use strict';
  const $ = id => document.getElementById(id);
  const button = $('run-free-demo');
  const result = $('guest-demo-result');
  const status = $('guest-demo-status');
  const progress = $('guest-demo-progress');
  const output = $('guest-demo-output');
  const video = $('guest-demo-video');
  const download = $('guest-demo-download');
  const preview = $('guest-demo-preview');
  const frame = $('guest-demo-frame');
  if (!button || !result || !status || !progress || !output || !video || !download || !preview || !frame) return;
  const config = window.STROKESENSE_AWS_CONFIG || {};
  let origin = '';
  try {
    const url = new URL(config.apiBaseUrl);
    if (url.protocol === 'https:' && !url.username && !url.password) origin = url.origin;
  } catch (_) {}
  let busy = false;
  let controller = null;
  let demoToken = "";
  let downloadedReportUrl = '';
  let reportRetry = false;
  const TOKEN_KEY = "strokesense.guest-demo.pending.v1";
  const TOKEN_PATTERN = /^[0-9a-f]{64}$/;
  function sessionToken() {
    if (TOKEN_PATTERN.test(demoToken)) return demoToken;
    try { demoToken = window.sessionStorage.getItem(TOKEN_KEY) || ""; } catch (_) {}
    if (!TOKEN_PATTERN.test(demoToken)) {
      demoToken = Array.from(window.crypto.getRandomValues(new Uint8Array(32)), value => value.toString(16).padStart(2, "0")).join("");
      try { window.sessionStorage.setItem(TOKEN_KEY, demoToken); } catch (_) {}
    }
    return demoToken;
  }
  function finishSession() {
    demoToken = "";
    try { window.sessionStorage.removeItem(TOKEN_KEY); } catch (_) {}
  }
  // The Vercel rewrite is deliberately limited to this one public route.
  // Do not silently forward a different environment's requests to AWS dev.
  const SAMPLE_API_ORIGIN = 'https://jzk7fbck01.execute-api.us-east-1.amazonaws.com';
  const SAMPLE_ROUTE = '/guest-sample/';
  const available = () => Boolean(origin === SAMPLE_API_ORIGIN && config.cpuAnalysisEnabled === true && window.crypto?.getRandomValues);
  const update = () => {
    button.disabled = !available() || busy;
    button.textContent = busy ? 'Demo in progress…' : reportRetry ? 'Retry loading technique report' : 'Try the demo video';
    document.dispatchEvent(new Event('strokesense:guest-demo-state'));
  };
  function mediaUrl(value) {
    if (typeof value !== 'string') return '';
    try {
      const url = new URL(value);
      return url.protocol === 'https:' && !url.username && !url.password &&
        /^[a-z0-9][a-z0-9.-]*\.s3(?:\.us-east-1)?\.amazonaws\.com$/.test(url.hostname)
        ? url.href : '';
    } catch (_) { return ''; }
  }
  async function request(method, signal, token) {
    let response;
    try {
      response = await fetch(SAMPLE_ROUTE, {
        method, signal, credentials: 'omit', mode: 'same-origin', cache: 'no-store', redirect: 'error',
        headers: { 'X-StrokeSense-Demo-Token': token }
      });
    } catch (error) {
      if (signal.aborted) throw error;
      throw Error('Could not reach the free demo service. Check your connection and select Try the demo video to reconnect.');
    }
    if (!response.ok) {
      const error = Error(response.status === 429
        ? 'The free demo is busy or has reached its daily or monthly limit. Please try again later.'
        : 'The free demo service returned HTTP ' + response.status + '. Select Try the demo video to reconnect.');
      error.status = response.status;
      throw error;
    }
    let data;
    try { data = await response.json(); }
    catch (_) { throw Error('The free demo service returned an unexpected response. Please try again.'); }
    if (data?.mode !== 'per-visitor-v1') throw Error('The independent demo is not active yet. Please try again after the service update.');
    if (data?.sample !== 'rowing-20s-v1' ||
        (data.status !== 'ready' && !/^[a-f0-9]{32}$/.test(data.job_id || ''))) {
      throw Error('The sample response could not be verified.');
    }
    return data;
  }
  function clearReportDownload() {
    if (downloadedReportUrl) URL.revokeObjectURL(downloadedReportUrl);
    downloadedReportUrl = '';
    download.removeAttribute('href');
    download.removeAttribute('download');
    download.hidden = true;
  }
  async function showReport(data, signal) {
    // Retain the completed run's token until its actual report is loaded.
    reportRetry = true;
    const url = mediaUrl(data.report_url);
    if (!url) throw Error('The technique report link is unavailable. Select Retry loading technique report.');
    const annotated = mediaUrl(data.video_url);
    const videoNote = $('guest-demo-video-note');
    if (annotated) {
      video.src = annotated;
      video.hidden = false;
    }
    if (videoNote) videoNote.textContent = annotated ? '' : 'No annotated video is available for this run.';
    output.hidden = false;
    try {
      const response = await fetch(url, { credentials: 'omit', cache: 'no-store', redirect: 'error', signal });
      if (!response.ok || Number(response.headers.get('Content-Length') || 0) > 32 * 1024 * 1024) throw Error('invalid_report');
      const report = await response.json();
      if (report?.job_id !== data.job_id || report.schema_version !== 'strokesense-free-report-v1' ||
          typeof report.report_html !== 'string' || report.report_html.length > 24 * 1024 * 1024) throw Error('invalid_report');
      if (signal.aborted) throw Error('Demo check stopped.');
      // The signed JSON is only the transport envelope. Download the visual,
      // self-contained HTML report, including its embedded charts and photos.
      downloadedReportUrl = URL.createObjectURL(new Blob([report.report_html], {
        type: 'text/html;charset=utf-8'
      }));
      download.href = downloadedReportUrl;
      download.download = 'strokesense-technique-report-' + data.job_id + '.html';
      download.hidden = false;
      reportRetry = false;
      try { window.StrokeSenseGuestFrames?.render(report); } catch (_) {}
      window.StrokeSenseAutoReportFrame?.attach(frame);
      frame.srcdoc = report.report_html;
      preview.hidden = false;
    } catch (_) {
      if (!downloadedReportUrl) {
        clearReportDownload();
        reportRetry = true;
        throw Error('Your analysis is complete, but the technique report could not be loaded. Select Retry loading technique report to reopen this run.');
      }
      // A preview issue must not remove the valid HTML download.
    }
  }
  function sleep(ms, signal) {
    return new Promise((resolve, reject) => {
      if (signal.aborted) { reject(Error('Demo check stopped.')); return; }
      const stop = () => { clearTimeout(timer); reject(Error('Demo check stopped.')); };
      const timer = setTimeout(() => { signal.removeEventListener('abort', stop); resolve(); }, ms);
      signal.addEventListener('abort', stop, { once: true });
    });
  }
  async function start() {
    if (!available() || busy) return;
    busy = true;
    controller = new AbortController();
    const signal = controller.signal;
    result.hidden = false;
    progress.hidden = false;
    output.hidden = true;
    preview.hidden = true;
    window.StrokeSenseGuestFrames?.clear();
    frame.removeAttribute('srcdoc');
    video.pause();
    video.removeAttribute('src');
    video.hidden = true;
    video.load();
    clearReportDownload();
    status.textContent = reportRetry ? 'Reopening your completed technique report…' : 'Preparing your free demo analysis…';
    update();
    result.scrollIntoView?.({ behavior: 'smooth', block: 'start' });
    try {
      const token = sessionToken();
      // GET is read-only and detects an older API before spending a job slot.
      let data = await request('GET', signal, token);
      if (['ready', 'uploaded'].includes(data.status)) data = await request('POST', signal, token);
      const deadline = Date.now() + 90 * 60 * 1000;
      while (Date.now() < deadline) {
        if (data.status === 'succeeded') {
          status.textContent = 'Sample analysis ready. Explore the annotated video and report below.';
          await showReport(data, signal);
          // A later deliberate click starts a genuinely new run. Refreshing
          // or retrying before completion keeps the same pending token.
          finishSession();
          return;
        }
        if (['failed', 'aborted', 'cancelled', 'expired'].includes(data.status)) {
          finishSession();
          reportRetry = false;
          throw Error('This demo run is no longer available. Select Try the demo video to start another run.');
        }
        if (data.status === 'ready') {
          throw Error('The sample session changed. Select Try the demo video to reconnect.');
        }
        status.textContent = ['running', 'starting'].includes(data.status)
          ? 'Analyzing the public rowing sample…'
          : 'Preparing or waiting for your sample analysis…';
        // Keep queue checks moderate; detect real completion promptly once running.
        const active = data.status === 'running' || data.status === 'starting';
        await sleep((active ? 2500 : 5000) + Math.floor(Math.random() * 1500), signal);
        try {
          data = await request('GET', signal, token);
          if (data.status === 'uploaded') data = await request('POST', signal, token);
        } catch (error) {
          if (error.status !== 429) throw error;
          await sleep(10000, signal);
        }
      }
      throw Error('The sample is still processing. Select Try the demo video to check again.');
    } catch (error) {
      if (!signal.aborted) status.textContent = error?.message || 'The free demo is temporarily unavailable.';
    } finally {
      busy = false;
      controller = null;
      progress.hidden = true;
      update();
    }
  }
  window.StrokeSenseGuestDemo = Object.freeze({ available, busy: () => busy, start });
  button.addEventListener('click', () => start());
  $('preview-sample-video')?.addEventListener('click', () => {
    $('sample-preview')?.scrollIntoView?.({ behavior: 'smooth', block: 'nearest' });
    button.focus?.();
  });
  window.addEventListener('pagehide', () => controller?.abort());
  update();
})();
