/* One verified public example. Selecting it never uploads or starts a job. */
(() => {
  'use strict';
  const SAMPLE = Object.freeze({
    path: '/sample-media/rowing-20s.mp4',
    filename: 'strokesense-rowing-20s.mp4',
    bytes: 7_773_815,
    sha256: '05f0e673576a0ceb1f37eb83ca4a31ab9a0645f3535dc8432f0b56cb4a74186b'
  });
  const useButton = document.getElementById('use-sample-video');
  const cancelButton = document.getElementById('cancel-sample-video');
  const status = document.getElementById('sample-video-status');
  const preview = document.getElementById('sample-video-player');
  const previewButton = document.getElementById('preview-sample-video');
  if (!useButton || !cancelButton || !status) return;
  let active = null;

  function focusControls() {
    const controls = document.getElementById('analysis-controls');
    controls?.scrollIntoView?.({ behavior: 'smooth', block: 'nearest' });
    const login = document.getElementById('google-login');
    const run = document.getElementById('run-analysis');
    const target = window.StrokeSenseGuestDemo?.available() && run && !run.disabled ? run : login && !login.hidden && !login.disabled ? login : run && !run.disabled ? run : controls;
    target?.focus?.({ preventScroll: true });
  }

  function notice(message, tone = '') {
    status.textContent = message;
    status.dataset.state = tone;
  }

  function setLoading(loading) {
    useButton.disabled = loading;
    useButton.textContent = loading ? 'Preparing sample…' : 'Use this sample';
    cancelButton.hidden = !loading;
  }

  function isCurrent(request) {
    return active === request && !request.controller.signal.aborted;
  }

  function cancelDownload(showNotice = true) {
    if (!active) return;
    const request = active;
    active = null;
    request.controller.abort();
    clearTimeout(request.timeout);
    setLoading(false);
    if (showNotice) notice('Sample download cancelled. Your selected video has not changed.');
  }

  async function boundedBytes(response, request) {
    if (!response.ok || response.status !== 200) throw Error('sample_unavailable');
    const type = (response.headers.get('Content-Type') || '').split(';')[0].trim().toLowerCase();
    if (type !== 'video/mp4') throw Error('sample_unavailable');
    const declared = response.headers.get('Content-Length');
    if (declared && (!/^\d+$/.test(declared) || Number(declared) !== SAMPLE.bytes)) {
      throw Error('sample_changed');
    }
    // Do not fall back to an unbounded arrayBuffer() download. Verify the
    // actual body length even when a proxy omits or changes Content-Length.
    if (!response.body || typeof response.body.getReader !== 'function') throw Error('stream_unavailable');
    const reader = response.body.getReader();
    const bytes = new Uint8Array(SAMPLE.bytes);
    let received = 0;
    let complete = false;
    try {
      while (true) {
        const { done, value } = await reader.read();
        if (!isCurrent(request)) throw Error('sample_cancelled');
        if (done) break;
        if (!(value instanceof Uint8Array) || received + value.byteLength > SAMPLE.bytes) {
          throw Error('sample_changed');
        }
        bytes.set(value, received);
        received += value.byteLength;
        notice('Preparing sample: ' + Math.floor(received / SAMPLE.bytes * 100) + '% downloaded. Nothing has been uploaded.');
      }
      if (received !== SAMPLE.bytes) throw Error('sample_changed');
      complete = true;
      return bytes;
    } finally {
      if (!complete) void reader.cancel().catch(() => {});
      reader.releaseLock();
    }
  }

  async function useSample() {
    if (active) return;
    const selection = window.StrokeSenseSampleSelection;
    if (!selection || typeof selection.revision !== 'function' ||
        typeof selection.canSelect !== 'function' || typeof selection.select !== 'function') {
      notice('The sample selector is unavailable. Reload the page, or choose your own video below.', 'error');
      return;
    }
    if (!selection.canSelect()) {
      notice('Finish or check your current analysis before choosing a sample. Your current video has been kept.', 'error');
      return;
    }
    if (!window.crypto?.subtle || typeof File !== 'function') {
      notice('This browser cannot prepare the sample securely. You can still preview it or choose your own video below.', 'error');
      return;
    }
    const request = {
      controller: new AbortController(), revision: selection.revision(),
      timedOut: false, timeout: null
    };
    active = request;
    request.timeout = setTimeout(() => {
      request.timedOut = true;
      request.controller.abort();
    }, 90_000);
    setLoading(true);
    notice('Downloading the sample to your browser. Nothing has been uploaded.');
    try {
      const response = await fetch(SAMPLE.path, {
        // Match the same-origin video player's access to a protected preview.
        // The fixed local asset may use its host's access cookie; app tokens
        // are never attached, and cross-origin requests/redirects are refused.
        method: 'GET', credentials: 'same-origin', mode: 'same-origin',
        cache: 'no-cache', redirect: 'error',
        signal: request.controller.signal
      });
      if (!isCurrent(request)) throw Error('sample_cancelled');
      const bytes = await boundedBytes(response, request);
      notice('Checking the sample before selecting it…');
      const hash = await window.crypto.subtle.digest('SHA-256', bytes);
      if (!isCurrent(request)) throw Error('sample_cancelled');
      const hex = Array.from(new Uint8Array(hash), byte => byte.toString(16).padStart(2, '0')).join('');
      if (hex !== SAMPLE.sha256) throw Error('sample_changed');
      const file = new File([bytes], SAMPLE.filename, { type: 'video/mp4', lastModified: 0 });
      if (!selection.select(file, request.revision)) {
        notice('Your selection or analysis changed while the sample downloaded. Your current choice was kept. Try Use this sample again when ready.');
        return;
      }
      if (preview && typeof preview.pause === 'function') preview.pause();
      notice(window.StrokeSenseGuestDemo?.available() ? '20-second sample selected. Run the free demo or sign in to save your own report.' : '20-second sample selected. Sign in if needed, then choose Start analysis to create your own report.', 'success');
      focusControls();
    } catch (error) {
      if (active !== request) return;
      request.controller.abort();
      if (request.timedOut) {
        notice('The sample download took too long. Try again, or choose your own video below.', 'error');
      } else if (error?.message === 'sample_changed') {
        notice('The sample could not be verified and was not selected. Please try again later or choose your own video.', 'error');
      } else {
        notice('The sample could not be loaded. Try again, or choose your own video below. Your current selection was kept.', 'error');
      }
    } finally {
      clearTimeout(request.timeout);
      if (active === request) {
        active = null;
        setLoading(false);
      }
    }
  }

  useButton.addEventListener('click', () => void useSample());
  previewButton?.addEventListener('click', () => {
    if (!window.StrokeSenseSampleSelection?.canSelect()) return;
    cancelDownload(false);
    if (window.StrokeSenseSampleSelection.preview()) {
      notice('Preview the 20-second clip, then choose Use this sample to prepare your own analysis.');
      preview?.scrollIntoView?.({ behavior: 'smooth', block: 'nearest' });
    }
  });
  cancelButton.addEventListener('click', () => cancelDownload());
  preview?.addEventListener('error', () => {
    if (!active) notice('The sample preview is temporarily unavailable. Try again later or choose your own video below.', 'error');
  });
  window.addEventListener('pagehide', () => {
    cancelDownload(false);
    if (preview && typeof preview.pause === 'function') preview.pause();
  });
  // Restore only the public clip explicitly selected before a verified Google
  // sign-in. The client also checks that no newer selection or job exists.
  window.StrokeSenseSampleSelection?.restoreAfterSignIn?.().then(restore => {
    if (restore) void useSample();
  }).catch(() => {});
})();
