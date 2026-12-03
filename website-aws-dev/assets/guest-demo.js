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
  const videoNote = $('guest-demo-video-note');
  const videoRefresh = $('guest-demo-video-refresh');
  const videoLink = $('guest-demo-video-link');
  const deleteButton = $('guest-demo-delete');
  const persistenceNote = $('guest-demo-persistence');
  const cache = window.StrokeSenseGuestCache;
  const download = $('guest-demo-download');
  const preview = $('guest-demo-preview');
  const frame = $('guest-demo-frame');
  const reopen = $('guest-demo-reopen');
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
  let activeVideo = null;
  let refreshController = null;
  let cacheController = null;
  let videoBlobUrl = '';
  let pendingPlayback = null;
  let restoring = false;
  const TOKEN_KEY = "strokesense.guest-demo.pending.v1";
  const COMPLETED_KEY = "strokesense.guest-demo.completed.v1";
  const TOKEN_PATTERN = /^[0-9a-f]{64}$/;
  // Public-demo-only capabilities. Migrate old tab tokens to browser storage;
  // do not store signed URLs, Cognito tokens or any private report here.
  function readToken(key) {
    try {
      const value = window.localStorage?.getItem(key) || '';
      if (TOKEN_PATTERN.test(value)) {
        window.sessionStorage?.removeItem(key);
        return value;
      }
    } catch (_) {}
    try {
      const value = window.sessionStorage.getItem(key) || '';
      if (!TOKEN_PATTERN.test(value)) return '';
      if (window.localStorage) writeToken(key, value);
      return value;
    } catch (_) { return ''; }
  }
  function writeToken(key, token) {
    const valid = TOKEN_PATTERN.test(token);
    try {
      if (window.localStorage) {
        if (valid) window.localStorage.setItem(key, token);
        else window.localStorage.removeItem(key);
        window.sessionStorage?.removeItem(key);
        return;
      }
    } catch (_) {}
    try {
      if (valid) window.sessionStorage.setItem(key, token);
      else window.sessionStorage.removeItem(key);
    } catch (_) {}
  }
  let completedToken = readToken(COMPLETED_KEY);
  let retryToken = "";
  function sessionToken() {
    if (TOKEN_PATTERN.test(demoToken)) return demoToken;
    demoToken = readToken(TOKEN_KEY);
    if (!demoToken) {
      demoToken = Array.from(window.crypto.getRandomValues(new Uint8Array(32)), value => value.toString(16).padStart(2, "0")).join("");
      writeToken(TOKEN_KEY, demoToken);
    }
    return demoToken;
  }
  function clearPending(token) {
    if (demoToken === token || readToken(TOKEN_KEY) === token) {
      demoToken = "";
      writeToken(TOKEN_KEY, "");
    }
  }
  function rememberCompleted(token) {
    completedToken = token;
    writeToken(COMPLETED_KEY, token);
    clearPending(token);
    retryToken = "";
    reportRetry = false;
  }
  function forgetToken(token) {
    clearPending(token);
    if (completedToken === token) { completedToken = ""; writeToken(COMPLETED_KEY, ""); }
    if (retryToken === token) retryToken = "";
    reportRetry = false;
  }
  // The Vercel rewrite is deliberately limited to this one public route.
  // Do not silently forward a different environment's requests to AWS dev.
  const SAMPLE_API_ORIGIN = 'https://jzk7fbck01.execute-api.us-east-1.amazonaws.com';
  const SAMPLE_ROUTE = '/guest-sample/';
  const available = () => Boolean(origin === SAMPLE_API_ORIGIN && config.cpuAnalysisEnabled === true && window.crypto?.getRandomValues);
  const update = () => {
    button.disabled = !available() || busy || restoring;
    button.textContent = busy ? 'Demo in progress…' : reportRetry ? 'Retry loading technique report'
      : completedToken ? 'Run a new demo' : 'Try the demo video';
    if (reopen) { reopen.hidden = !completedToken; reopen.disabled = busy || restoring; }
    if (deleteButton) { deleteButton.hidden = !completedToken; deleteButton.disabled = busy || restoring; }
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
      const failure = Error('Could not reach the free demo service. Check your connection and select Try the demo video to reconnect.');
      failure.transient = true;
      throw failure;
    }
    if (!response.ok) {
      const error = Error(response.status === 429
        ? 'The free demo is busy or has reached its daily or monthly limit. Please try again later.'
        : 'The free demo service returned HTTP ' + response.status + '. Select Try the demo video to reconnect.');
      error.status = response.status;
      error.transient = response.status >= 500 || response.status === 429;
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
    window.StrokeSenseAutoReportFrame?.setCoachingAttribution?.($('guest-coaching-attribution'), null);
  }
  function sameReportVideo(data) {
    const reportUrl = mediaUrl(data?.report_url);
    const videoUrl = mediaUrl(data?.video_url);
    if (!reportUrl || !videoUrl) return '';
    try {
      const report = new URL(reportUrl), media = new URL(videoUrl);
      const bucket = host => host.toLowerCase().replace(/\.s3(?:\.us-east-1)?\.amazonaws\.com$/, '');
      return !media.hash && bucket(report.hostname) === bucket(media.hostname) &&
        report.pathname.endsWith('/report.json') &&
        media.pathname === report.pathname.replace(/\/report\.json$/, '/annotated.mp4') ? videoUrl : '';
    } catch (_) { return ''; }
  }
  function notePersistence(message) {
    if (persistenceNote) { persistenceNote.textContent = message; persistenceNote.hidden = !message; }
  }
  function clearGuestVideo() {
    activeVideo = null;
    refreshController?.abort();
    refreshController = null;
    cacheController?.abort();
    cacheController = null;
    pendingPlayback = null;
    if (videoRefresh) { videoRefresh.hidden = true; videoRefresh.disabled = false; }
    if (videoLink) { videoLink.hidden = true; videoLink.removeAttribute('href'); }
    video.pause();
    video.removeAttribute('src');
    video.hidden = true;
    video.load();
    if (videoBlobUrl) URL.revokeObjectURL(videoBlobUrl);
    videoBlobUrl = '';
    if (videoNote) videoNote.textContent = '';
  }
  function clearResult() {
    output.hidden = true;
    preview.hidden = true;
    window.StrokeSenseGuestFrames?.clear();
    frame.removeAttribute('srcdoc');
    clearGuestVideo();
    clearReportDownload();
    notePersistence('');
  }
  function playbackPosition() {
    return {time: Number.isFinite(video.currentTime) ? video.currentTime : 0,
      playing: video.paused === false && !video.ended};
  }
  function setVideoSource(url, playback = null) {
    if (!activeVideo) return false;
    if (videoRefresh) videoRefresh.hidden = false;
    if (!url) {
      pendingPlayback = null;
      video.pause();
      video.removeAttribute('src');
      video.hidden = true;
      video.load();
      if (videoLink) { videoLink.hidden = true; videoLink.removeAttribute('href'); }
      if (videoNote) videoNote.textContent = 'Annotated video is unavailable. Select Refresh video access to check this run again.';
      return false;
    }
    activeVideo.url = url;
    pendingPlayback = {active:activeVideo, url, time:playback?.time || 0, playing:playback?.playing === true};
    if (videoLink) { videoLink.href = url; videoLink.hidden = false; }
    if (videoNote) videoNote.textContent = 'Loading annotated video…';
    video.hidden = false;
    video.src = url;
    video.load();
    return true;
  }
  function setSavedVideo(blob, playback = null) {
    if (!activeVideo || !(blob instanceof Blob) || blob.type !== 'video/mp4' ||
        !blob.size || blob.size > 120 * 1024 * 1024) return false;
    if (videoBlobUrl) URL.revokeObjectURL(videoBlobUrl);
    videoBlobUrl = URL.createObjectURL(blob);
    activeVideo.blob = blob;
    return setVideoSource(videoBlobUrl, playback);
  }
  async function persistVideo(data) {
    const active = activeVideo;
    const url = sameReportVideo(data);
    if (!cache || !active?.saved || !url || active.blob || cacheController) return;
    const requestController = new AbortController();
    cacheController = requestController;
    const timeout = setTimeout(() => requestController.abort(), 120000);
    try {
      const blob = await cache.downloadVideo(url, requestController.signal);
      if (activeVideo !== active || requestController.signal.aborted) return;
      if (!(await cache.saveVideo(active.token, active.job, blob))) return;
      if (activeVideo !== active || requestController.signal.aborted) return;
      active.blob = blob;
      notePersistence('Demo report and annotated video saved in this browser until you delete or replace them.');
      if (video.hidden || video.error) setSavedVideo(blob, playbackPosition());
    } catch (_) {
      if (activeVideo === active)
        notePersistence('Demo report saved in this browser. Video access is temporary until its local copy can be saved.');
    } finally {
      clearTimeout(timeout);
      if (cacheController === requestController) cacheController = null;
    }
  }
  async function refreshGuestVideo() {
    const active = activeVideo;
    if (!active || refreshController) return;
    const playback = playbackPosition();
    if (active.blob && active.url !== videoBlobUrl) {
      setSavedVideo(active.blob, playback);
      return;
    }
    const requestController = new AbortController();
    refreshController = requestController;
    const timeout = setTimeout(() => requestController.abort(), 15000);
    if (videoRefresh) videoRefresh.disabled = true;
    if (videoNote) videoNote.textContent = 'Refreshing temporary video access…';
    try {
      // Same completed guest job, GET only. Never resubmit or use account auth.
      const data = await request('GET', requestController.signal, active.token);
      if (activeVideo !== active || requestController.signal.aborted) return;
      if (data.status !== 'succeeded' || data.job_id !== active.job)
        throw Error('The temporary video link has expired or is no longer available.');
      const url = sameReportVideo(data);
      if (!url) throw Error('No verified annotated video link was returned for this run.');
      setVideoSource(url, playback);
      void persistVideo(data);
    } catch (error) {
      if (activeVideo === active && videoNote) videoNote.textContent = active.blob
        ? 'Remote access is unavailable. Open / download the saved annotated video.'
        : requestController.signal.aborted ? 'Video access timed out. Select Refresh video access to retry.'
          : error?.message || 'Could not refresh video access.';
    } finally {
      clearTimeout(timeout);
      if (refreshController === requestController) {
        refreshController = null;
        if (videoRefresh) videoRefresh.disabled = false;
      }
    }
  }
  videoRefresh?.addEventListener('click', () => refreshGuestVideo());
  video.addEventListener('loadedmetadata', () => {
    const playback = pendingPlayback;
    if (!playback || playback.active !== activeVideo || video.hidden ||
        (video.currentSrc || video.src) !== playback.url) return;
    pendingPlayback = null;
    if (playback.time > 0) {
      const duration = Number(video.duration);
      video.currentTime = Number.isFinite(duration) ? Math.min(playback.time, Math.max(0, duration - 0.01)) : playback.time;
    }
    if (playback.playing) video.play()?.catch(() => {});
    if (videoNote) videoNote.textContent = 'Annotated video ready. Use the player controls to watch or seek.';
  });
  video.addEventListener('error', () => {
    if (!activeVideo || video.hidden || refreshController) return;
    if (!activeVideo.retried) { activeVideo.retried = true; return refreshGuestVideo(); }
    if (videoNote) videoNote.textContent = 'The annotated video could not be played. Select Refresh video access or Open / download annotated video.';
  });
  function validReport(report, job) {
    return report?.job_id === job && /^[a-f0-9]{32}$/.test(job || '') &&
      report.schema_version === 'strokesense-free-report-v1' &&
      typeof report.report_html === 'string' && report.report_html.length <= 24 * 1024 * 1024;
  }
  function renderReport(report) {
    report.report_html = window.StrokeSenseAutoReportFrame?.presentationHtml?.(report.report_html) ?? report.report_html;
    clearReportDownload();
    downloadedReportUrl = URL.createObjectURL(new Blob([report.report_html], {type:'text/html;charset=utf-8'}));
    download.href = downloadedReportUrl;
    download.download = 'strokesense-technique-report-' + report.job_id + '.html';
    download.hidden = false;
    output.hidden = false;
    window.StrokeSenseAutoReportFrame?.setCoachingAttribution?.($('guest-coaching-attribution'), report);
    try {
      window.StrokeSenseGuestFrames?.render(report);
      window.StrokeSenseAutoReportFrame?.attach(frame);
      frame.srcdoc = report.report_html;
      preview.hidden = false;
    } catch (_) { /* Keep the valid download available independently. */ }
  }
  async function showReport(data, signal, token) {
    reportRetry = true;
    const url = mediaUrl(data.report_url);
    if (!url) throw Error('The technique report link is unavailable. Select Retry loading technique report.');
    let report;
    try {
      const response = await fetch(url, {credentials:'omit', cache:'no-store', redirect:'error', signal});
      if (!response.ok || Number(response.headers.get('Content-Length') || 0) > 32 * 1024 * 1024)
        throw Error('invalid_report');
      report = await response.json();
      if (!validReport(report, data.job_id) || signal.aborted) throw Error('invalid_report');
      renderReport(report);
    } catch (_) {
      clearReportDownload();
      throw Error('Your analysis is complete, but the technique report could not be loaded. Select Retry loading technique report to reopen this run.');
    }
    reportRetry = false;
    activeVideo = {token, job:data.job_id, url:'', retried:false, saved:false, blob:null};
    setVideoSource(sameReportVideo(data));
    if (cache) {
      try {
        await cache.save(token, report);
        if (signal.aborted || activeVideo?.token !== token) return;
        activeVideo.saved = true;
        notePersistence('Demo report saved in this browser. Saving annotated video…');
      } catch (_) { notePersistence('Browser storage is unavailable. Reopen this demo before its temporary server files expire.'); }
    }
    if (signal.aborted) return;
    rememberCompleted(token);
    if (activeVideo?.saved) void persistVideo(data);
  }
  async function restoreSaved(token) {
    if (!cache) return false;
    let record;
    try { record = await cache.read(); } catch (_) { return false; }
    if (!record || record.token !== token || !validReport(record.report, record.report?.job_id)) return false;
    clearResult();
    renderReport(record.report);
    activeVideo = {token, job:record.report.job_id, url:'', retried:false, saved:true, blob:null};
    if (setSavedVideo(record.video)) {
      notePersistence('Demo report and annotated video saved in this browser until you delete or replace them.');
    } else {
      setVideoSource('');
      notePersistence('Demo report saved in this browser. Select Refresh video access to recover the annotated video.');
      if (available()) void refreshGuestVideo();
    }
    result.hidden = false;
    status.textContent = 'Your saved demo is ready.';
    return true;
  }
  const GUEST_RETRY_DELAYS_MS = [2000, 5000, 10000, 20000, 30000];
  function sleep(ms, signal) {
    return new Promise((resolve, reject) => {
      if (signal.aborted) { reject(Error('Demo check stopped.')); return; }
      const stop = () => { clearTimeout(timer); reject(Error('Demo check stopped.')); };
      const timer = setTimeout(() => { signal.removeEventListener('abort', stop); resolve(); }, ms);
      signal.addEventListener('abort', stop, { once: true });
    });
  }
  async function run(token, { allowSubmit = false, scroll = false } = {}) {
    if (!available() || busy || !TOKEN_PATTERN.test(token)) return;
    reportRetry = retryToken === token;
    busy = true;
    controller = new AbortController();
    const signal = controller.signal;
    result.hidden = false;
    progress.hidden = false;
    clearResult();
    status.textContent = allowSubmit ? 'Preparing your free demo analysis…' : 'Restoring your free demo analysis…';
    update();
    if (scroll) result.scrollIntoView?.({ behavior: 'smooth', block: 'start' });
    try {
      // Refresh/reopen is read-only; only an explicit start may submit work.
      let data = await request('GET', signal, token);
      // POST also resumes a run whose server-side sample copy stalled earlier;
      // the server only retries once no earlier request can still finish it.
      const resumable = state => ['uploading', 'uploaded'].includes(state);
      if (allowSubmit && (data.status === 'ready' || resumable(data.status))) data = await request('POST', signal, token);
      const deadline = Date.now() + 90 * 60 * 1000;
      let transientFailures = 0;
      while (Date.now() < deadline) {
        if (data.status === 'succeeded') {
          await showReport(data, signal, token);
          if (signal.aborted) return;
          status.textContent = 'Free demo ready. Reopen, delete, or run a new demo at any time.';
          return;
        }
        if (['failed', 'aborted', 'cancelled', 'expired'].includes(data.status)) {
          forgetToken(token);
          throw Error('This demo run is no longer available. Select Try the demo video to start another run.');
        }
        if (data.status === 'ready' || (data.status === 'uploaded' && !allowSubmit)) {
          if (token === completedToken || token === retryToken) {
            forgetToken(token);
            status.textContent = 'The saved free demo is no longer available. You can start a new demo.';
          } else {
            status.textContent = 'Your demo has not been submitted yet. Select Try the demo video to continue.';
          }
          return;
        }
        status.textContent = ['running', 'starting'].includes(data.status)
          ? 'Analyzing the public rowing sample…'
          : 'Preparing or waiting for your sample analysis…';
        // Keep queue checks moderate; detect real completion promptly once running.
        const active = data.status === 'running' || data.status === 'starting';
        await sleep((active ? 2500 : 5000) + Math.floor(Math.random() * 1500), signal);
        try {
          data = await request('GET', signal, token);
          if (allowSubmit && resumable(data.status)) data = await request('POST', signal, token);
          transientFailures = 0;
        } catch (error) {
          // A phone switching networks or a brief server error must not end a
          // run that is still processing. GET and the same-token POST are both
          // idempotent. Give up only after a sustained outage.
          if (!error?.transient || transientFailures >= GUEST_RETRY_DELAYS_MS.length) throw error;
          status.textContent = 'Connection interrupted. Reconnecting to your demo automatically…';
          await sleep(error.status === 429 ? 10000 : GUEST_RETRY_DELAYS_MS[transientFailures], signal);
          transientFailures += 1;
        }
      }
      throw Error('The sample is still processing. Select Try the demo video to check again.');
    } catch (error) {
      if (!signal.aborted) {
        if (reportRetry || token === completedToken) { retryToken = token; reportRetry = true; }
        status.textContent = error?.message || 'The free demo is temporarily unavailable.';
      }
    } finally {
      busy = false;
      controller = null;
      progress.hidden = true;
      update();
    }
  }
  async function start() {
    if (!available() || busy || restoring) return;
    return run(retryToken || sessionToken(), { allowSubmit: !retryToken, scroll: true });
  }
  async function reopenSaved() {
    if (busy || restoring || !completedToken) return;
    restoring = true;
    update();
    try {
      if (!(await restoreSaved(completedToken)) && available()) await run(completedToken);
    } finally { restoring = false; update(); }
  }
  async function restore() {
    if (busy || restoring) return;
    completedToken = readToken(COMPLETED_KEY);
    demoToken = demoToken || readToken(TOKEN_KEY);
    if (demoToken && available()) return run(demoToken);
    return reopenSaved();
  }
  async function deleteSaved() {
    if (busy || restoring || !completedToken) return;
    restoring = true;
    update();
    const token = completedToken;
    // Stop in-flight media saves before deleting the durable record.
    clearResult();
    try {
      if (cache) await cache.remove();
      forgetToken(token);
      if (demoToken) forgetToken(demoToken);
      status.textContent = 'Saved demo deleted from this browser. Run a new demo whenever you like.';
    } catch (_) {
      status.textContent = 'Could not delete the saved copy. Select Delete saved demo to retry.';
    } finally { restoring = false; update(); }
  }
  window.StrokeSenseGuestDemo = Object.freeze({available, busy: () => busy || restoring, start, restore});
  button.addEventListener('click', () => start());
  reopen?.addEventListener('click', () => reopenSaved());
  deleteButton?.addEventListener('click', () => deleteSaved());
  window.addEventListener('storage', event => {
    if (event.key !== COMPLETED_KEY && event.key !== null) return;
    if (busy || restoring) return;
    completedToken = readToken(COMPLETED_KEY);
    if (!completedToken) { clearResult(); status.textContent = 'No saved demo in this browser.'; update(); }
    else void reopenSaved();
  });
  $('preview-sample-video')?.addEventListener('click', () => {
    $('sample-preview')?.scrollIntoView?.({ behavior: 'smooth', block: 'nearest' });
    button.focus?.();
  });
  window.addEventListener('pagehide', () => {
    controller?.abort();
    refreshController?.abort();
    cacheController?.abort();
  });
  update();
  if (document.readyState === 'complete') void restore();
  else document.addEventListener?.('DOMContentLoaded', () => restore(), { once: true });
})();
