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
  // The Vercel rewrite is deliberately limited to this one public route.
  // Do not silently forward a different environment's requests to AWS dev.
  const SAMPLE_API_ORIGIN = 'https://jzk7fbck01.execute-api.us-east-1.amazonaws.com';
  const SAMPLE_ROUTE = '/guest-sample/';
  const available = () => Boolean(origin === SAMPLE_API_ORIGIN && config.cpuAnalysisEnabled === true);
  const update = () => {
    button.disabled = !available() || busy;
    button.textContent = busy ? 'Demo in progress…' : 'Try the demo video';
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
  async function request(method, signal) {
    let response;
    try {
      response = await fetch(SAMPLE_ROUTE, {
        method, signal, credentials: 'omit', mode: 'same-origin', cache: 'no-store', redirect: 'error'
      });
    } catch (error) {
      if (signal.aborted) throw error;
      throw Error('Could not reach the free demo service. Check your connection and select Try the demo video to reconnect.');
    }
    if (!response.ok) {
      const error = Error('The free demo service returned HTTP ' + response.status + '. Select Try the demo video to reconnect.');
      error.status = response.status;
      throw error;
    }
    let data;
    try { data = await response.json(); }
    catch (_) { throw Error('The free demo service returned an unexpected response. Please try again.'); }
    if (data?.sample !== 'rowing-20s-v1' ||
        (data.status !== 'ready' && !/^[a-f0-9]{32}$/.test(data.job_id || ''))) {
      throw Error('The sample response could not be verified.');
    }
    return data;
  }
  async function showReport(data, signal) {
    const url = mediaUrl(data.report_url);
    if (!url) throw Error('The sample report link is unavailable.');
    download.href = url;
    const annotated = mediaUrl(data.video_url);
    if (annotated) {
      video.src = annotated;
      video.hidden = false;
    }
    output.hidden = false;
    try {
      const response = await fetch(url, { credentials: 'omit', cache: 'no-store', redirect: 'error', signal });
      if (!response.ok || Number(response.headers.get('Content-Length') || 0) > 32 * 1024 * 1024) throw Error('invalid_report');
      const report = await response.json();
      if (report?.job_id !== data.job_id || report.schema_version !== 'strokesense-free-report-v1' ||
          typeof report.report_html !== 'string' || report.report_html.length > 24 * 1024 * 1024) throw Error('invalid_report');
      window.StrokeSenseAutoReportFrame?.attach(frame);
      frame.srcdoc = report.report_html;
      preview.hidden = false;
    } catch (_) {
      // The verified download link and annotated video remain available.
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
    frame.removeAttribute('srcdoc');
    video.pause();
    video.removeAttribute('src');
    video.hidden = true;
    video.load();
    download.removeAttribute('href');
    status.textContent = 'Opening the free shared sample…';
    update();
    result.scrollIntoView?.({ behavior: 'smooth', block: 'start' });
    try {
      let data = await request('POST', signal);
      const deadline = Date.now() + 90 * 60 * 1000;
      while (Date.now() < deadline) {
        if (data.status === 'succeeded') {
          status.textContent = 'Sample analysis ready. Explore the annotated video and report below.';
          await showReport(data, signal);
          return;
        }
        if (['failed', 'aborted', 'cancelled'].includes(data.status)) {
          throw Error('Today’s shared sample did not finish. Please try another day, or sign in to analyze your own footage.');
        }
        if (data.status === 'ready') {
          throw Error('The sample session changed. Select Try the demo video to reconnect.');
        }
        status.textContent = ['running', 'starting'].includes(data.status)
          ? 'Analyzing the public rowing sample…'
          : 'Preparing or waiting for the shared sample analysis…';
        await sleep(6000, signal);
        try {
          data = await request('GET', signal);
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
