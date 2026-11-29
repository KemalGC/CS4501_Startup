(function () {
  'use strict';

  const form = document.getElementById('feedback-form');
  const status = document.getElementById('feedback-status');
  const submit = document.getElementById('feedback-submit');
  const availability = document.getElementById('feedback-availability');
  const signIn = document.getElementById('feedback-sign-in');
  const refresh = document.getElementById('feedback-refresh');
  if (!form || !status || !submit) return;

  const apiBase = String((window.STROKESENSE_AWS_CONFIG || {}).apiBaseUrl || '').replace(/\/+$/, '');
  const session = window.StrokeSenseSession;
  const WEEK_SECONDS = 7 * 24 * 60 * 60;
  let sending = false;
  let checking = false;
  let eligibility = null;
  let requestVersion = 0;
  let eligibilityToken = '';

  function setStatus(message, tone = '') {
    status.textContent = message;
    status.dataset.tone = tone;
  }

  function currentToken() {
    return session?.get()?.accessToken || '';
  }

  function validEligibility(data) {
    if (!data || data.feedback_policy_version !== 'weekly-v1' || data.cooldown_seconds !== WEEK_SECONDS ||
        typeof data.can_submit !== 'boolean' || !Number.isInteger(data.retry_after_seconds) ||
        data.retry_after_seconds < 0 || data.retry_after_seconds > WEEK_SECONDS ||
        data.can_submit !== (data.retry_after_seconds === 0)) return null;
    if (data.next_allowed_at !== null &&
        (!Number.isInteger(data.next_allowed_at) || data.next_allowed_at <= 0 ||
         data.next_allowed_at > 8640000000000)) return null;
    if (!data.can_submit && data.next_allowed_at === null) return null;
    return data;
  }

  function nextDate(data) {
    return new Date(data.next_allowed_at * 1000).toLocaleString(undefined, {
      dateStyle: 'medium', timeStyle: 'short'
    });
  }

  function renderAvailability() {
    const signedIn = Boolean(currentToken());
    // Do not flash a second Google sign-in prompt while the shared session
    // checks or refreshes credentials after navigation from the analyzer.
    if (signIn) signIn.hidden = signedIn || checking;
    if (refresh) { refresh.hidden = !signedIn; refresh.disabled = checking || sending; }
    submit.disabled = checking || sending || !signedIn || !eligibility?.can_submit;
    if (!availability) return;
    if (!signedIn && checking) availability.textContent = 'Checking your existing Google session…';
    else if (!signedIn) availability.textContent = 'Sign in to share feedback. Each account can submit one review every 7 days.';
    else if (checking) availability.textContent = 'Checking when you can submit feedback…';
    else if (!eligibility) availability.textContent = 'We could not verify your review availability. Select Check availability to try again.';
    else if (!eligibility.can_submit) availability.textContent = `You have already sent a review. You can submit another on ${nextDate(eligibility)}. One review per account every 7 days.`;
    else availability.textContent = 'You can send a review now. Your next review will be available 7 days after this one is accepted.';
  }

  async function request(path, options, token) {
    const controller = new AbortController();
    const timeout = window.setTimeout(() => controller.abort(), 15000);
    try {
      const response = await fetch(apiBase + path, {
        ...options,
        headers: { ...(options.headers || {}), Authorization: 'Bearer ' + token },
        credentials: 'omit', cache: 'no-store', signal: controller.signal
      });
      let data = null;
      try { data = await response.json(); } catch (_) { /* Unsupported or temporary service response. */ }
      return { response, data };
    } finally {
      window.clearTimeout(timeout);
    }
  }

  async function checkEligibility() {
    const version = ++requestVersion;
    eligibility = null;
    eligibilityToken = '';
    checking = true;
    renderAvailability();
    try {
      await session.ensure();
      const token = currentToken();
      if (!token) return false;
      const { response, data } = await request('/feedback', { method: 'GET' }, token);
      if (version !== requestVersion || token !== currentToken()) return false;
      if (!response.ok) {
        if (response.status === 401) setStatus('Your sign-in could not be verified. Please sign in again.', 'error');
        else setStatus('Feedback is temporarily unavailable. Please try again later.', 'error');
        return false;
      }
      eligibility = validEligibility(data);
      if (!eligibility) {
        // An older API has no authoritative weekly cooldown. Keep submission
        // closed until that contract is deployed, rather than allowing repeats.
        setStatus('Feedback is temporarily unavailable while review availability is being updated.', 'error');
        return false;
      }
      eligibilityToken = token;
      if (!eligibility.can_submit) setStatus(`Your next review is available on ${nextDate(eligibility)}.`);
      return eligibility.can_submit;
    } catch (_) {
      if (version === requestVersion) setStatus('Could not check review availability. Check your connection and try again.', 'error');
      return false;
    } finally {
      if (version === requestVersion) {
        checking = false;
        renderAvailability();
      }
    }
  }

  if (!/^https:\/\/[^/]+/.test(apiBase) || !session?.ensure || !session?.get) {
    submit.disabled = true;
    setStatus('Feedback is temporarily unavailable. Please try again later.', 'error');
    return;
  }

  form.addEventListener('submit', async (event) => {
    event.preventDefault();
    if (sending || checking) return;
    if (!currentToken()) {
      renderAvailability();
      setStatus('Please sign in before submitting your review.', 'error');
      return;
    }

    const selected = form.querySelector('input[name="rating"]:checked');
    const rating = Number(selected && selected.value);
    if (!Number.isInteger(rating) || rating < 1 || rating > 5) {
      setStatus('Choose a usability rating from 1 to 5.', 'error');
      return;
    }

    const comment = form.elements.comment.value.trim();
    if (comment.length > 1000) {
      setStatus('Keep your comment under 1,000 characters.', 'error');
      return;
    }

    sending = true;
    let submissionVersion = null;
    renderAvailability();
    setStatus('Checking your review availability…');
    try {
      if (!await checkEligibility()) return;
      const token = currentToken();
      if (!token || token !== eligibilityToken) return;
      const version = requestVersion;
      submissionVersion = version;
      setStatus('Sending your feedback…');
      const { response, data } = await request('/feedback', {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ rating, comment })
      }, token);
      if (version !== requestVersion || token !== currentToken()) return;

      if (response.status === 429 && data?.error?.code === 'feedback_cooldown') {
        eligibility = validEligibility(data.feedback);
        setStatus(eligibility ? `Your next review is available on ${nextDate(eligibility)}.` : 'You can submit feedback once every 7 days. Check availability before trying again.', 'error');
        return;
      }
      if (!response.ok) {
        if (response.status === 429) setStatus('Feedback submissions are full for today. Please try again tomorrow.', 'error');
        else if (response.status === 401) setStatus('Your sign-in could not be verified. Please sign in again.', 'error');
        else setStatus('Your feedback could not be submitted. Please try again later.', 'error');
        eligibility = null;
        return;
      }

      eligibility = validEligibility(data);
      if (data?.submitted !== true || !eligibility || eligibility.can_submit) {
        eligibility = null;
        setStatus('The response could not be verified. Check availability before submitting again.', 'error');
        return;
      }
      form.reset();
      setStatus(`Thank you! Your feedback has been sent. You can share another review on ${nextDate(eligibility)}.`, 'success');
    } catch (error) {
      if (submissionVersion !== null && submissionVersion !== requestVersion) return;
      eligibility = null;
      setStatus(error?.name === 'AbortError'
        ? 'The request timed out. Check availability before trying again; your review may have been received.'
        : 'Could not confirm your review was received. Check availability before trying again.', 'error');
    } finally {
      sending = false;
      renderAvailability();
    }
  });

  refresh?.addEventListener('click', () => { setStatus(''); checkEligibility(); });
  window.addEventListener('strokesense:auth-changed', () => {
    requestVersion += 1;
    eligibility = null;
    eligibilityToken = '';
    checking = false;
    setStatus('');
    renderAvailability();
    checkEligibility();
  });
  document.addEventListener('visibilitychange', () => {
    if (document.visibilityState === 'visible' && !sending) checkEligibility();
  });
  renderAvailability();
  checkEligibility();
})();
