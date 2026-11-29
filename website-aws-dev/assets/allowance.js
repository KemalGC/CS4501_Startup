/* Display only the allowance policy confirmed by the analysis service. */
(() => {
  'use strict';
  let policy = 'unknown';
  window.StrokeSenseAllowance = Object.freeze({
    get isWeekly() { return policy === 'weekly'; }
  });

  function show(period, detail) {
    for (const element of document.querySelectorAll('[data-free-allowance-period]')) element.textContent = period;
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
      if (allowance?.policy_version === 'weekly-v1' && allowance.period_seconds === 604800 &&
          allowance.limit_bytes === 300_000_000 && allowance.max_video_bytes === 100_000_000) {
        policy = 'weekly';
        show('Every 7 days', '300 MB per week. Your seven-day period begins when you start your first analysis; unused allowance does not roll over.');
      } else if (!allowance || allowance.policy_version === 'lifetime-v1') {
        policy = 'lifetime';
        show('Per account', '300 MB total per account. Weekly renewals are coming soon.');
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
