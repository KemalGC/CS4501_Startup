/* Display only the allowance policy confirmed by the analysis service. */
(() => {
  'use strict';
  let policy = 'unknown';
  window.StrokeSenseAllowance = Object.freeze({
    get isWeekly() { return policy === 'weekly'; },
    get isPerVideo() { return policy === 'per-video'; }
  });

  function show(detail) {
    for (const element of document.querySelectorAll('[data-free-allowance-detail]')) element.textContent = detail;
  }

  async function checkAllowance() {
    let origin;
    try {
      const url = new URL(window.STROKESENSE_AWS_CONFIG?.apiBaseUrl);
      if (url.protocol !== 'https:' || url.username || url.password) return;
      origin = url.origin;
    } catch (_) { return; }
    const controller = new AbortController();
    const timeout = setTimeout(() => controller.abort(), 8000);
    try {
      const response = await fetch(origin + '/health', {
        method: 'GET', credentials: 'omit', cache: 'no-store', signal: controller.signal
      });
      if (!response.ok) return;
      const result = await response.json();
      if (result?.status !== 'ok') return;
      const allowance = result.free_allowance;
      if (allowance?.policy_version === 'per-video-v1' && allowance.period_seconds === null &&
          allowance.limit_bytes === null && allowance.max_video_bytes === 100_000_000) {
        policy = 'per-video';
        show('100 MB maximum per video. Daily and monthly analysis limits apply; there is no combined weekly upload limit.');
      } else if (allowance?.policy_version === 'weekly-v1' && allowance.period_seconds === 604800 &&
          allowance.limit_bytes === 300_000_000 && allowance.max_video_bytes === 100_000_000) {
        policy = 'weekly';
        show('100 MB maximum per video. The service still applies a weekly upload limit until the update is activated. Check the analyzer for your current limits.');
      } else if (!allowance || allowance.policy_version === 'lifetime-v1') {
        policy = 'lifetime';
        show('100 MB maximum per video. The service still applies an account-wide upload limit until the update is activated. Check the analyzer for your current limits.');
      }
    } catch (_) {
      // Keep neutral copy when the policy cannot be verified. This request
      // never enables billing or changes the authoritative upload rules.
    } finally {
      clearTimeout(timeout);
    }
  }
  void checkAllowance();
})();
