import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { test } from 'node:test';
import { runInNewContext } from 'node:vm';

const page = readFileSync(new URL('../feedback/index.html', import.meta.url), 'utf8');
const main = readFileSync(new URL('../index.html', import.meta.url), 'utf8');
const analyzer = readFileSync(new URL('../demos/index.html', import.meta.url), 'utf8');
const oldStudy = readFileSync(new URL('../study/index.html', import.meta.url), 'utf8');
const client = readFileSync(new URL('../assets/feedback.js', import.meta.url), 'utf8');
const eligible = { feedback_policy_version: 'weekly-v1', cooldown_seconds: 604800, can_submit: true, next_allowed_at: null, retry_after_seconds: 0 };
const cooldown = { ...eligible, can_submit: false, next_allowed_at: 1800604800, retry_after_seconds: 604800 };
const flush = async () => { for (let i = 0; i < 20; i++) await Promise.resolve(); };

function harness({ api = 'https://example.execute-api.us-east-1.amazonaws.com', rating = '4', comment = 'Clear reports', signedIn = true, getStatus = 200, getData = eligible, postStatus = 201, postData = { submitted: true, ...cooldown }, fetcher } = {}) {
  const requests = [];
  const events = {};
  let onSubmit;
  let token = signedIn ? 'verified-access-token' : '';
  let resets = 0;
  const status = { textContent: '', dataset: {} };
  const submit = { disabled: false };
  const availability = { textContent: '' };
  const signIn = { hidden: false };
  const refresh = { hidden: false, disabled: false, addEventListener(name, callback) { this.click = callback; } };
  const form = {
    elements: { comment: { value: comment } },
    addEventListener(event, handler) { if (event === 'submit') onSubmit = handler; },
    querySelector(selector) { return selector === 'input[name="rating"]:checked' && rating ? { value: rating } : null; },
    reset() { resets++; this.elements.comment.value = ''; }
  };
  const elements = { 'feedback-form': form, 'feedback-status': status, 'feedback-submit': submit, 'feedback-availability': availability, 'feedback-sign-in': signIn, 'feedback-refresh': refresh };
  runInNewContext(client, {
    document: {
      getElementById(id) { return elements[id]; },
      addEventListener(name, callback) { events[name] = callback; },
      visibilityState: 'visible'
    },
    window: {
      STROKESENSE_AWS_CONFIG: { apiBaseUrl: api },
      StrokeSenseSession: { get() { return token ? { accessToken: token } : null; }, async ensure() {} },
      addEventListener(name, callback) { events[name] = callback; },
      setTimeout() { return 1; }, clearTimeout() {}
    },
    AbortController,
    fetch: async (url, options) => {
      requests.push({ url, options });
      if (fetcher) return fetcher(url, options, requests.length);
      const responseStatus = options.method === 'GET' ? getStatus : postStatus;
      return { ok: responseStatus >= 200 && responseStatus < 300, status: responseStatus, async json() { return options.method === 'GET' ? getData : postData; } };
    }
  });
  return {
    requests, status, submit, availability, signIn, refresh, form,
    get resets() { return resets; },
    ready: flush,
    async submitForm() { await flush(); await onSubmit({ preventDefault() {} }); await flush(); },
    async auth(next) { token = next; events['strokesense:auth-changed']?.(); await flush(); },
    async revisit() { events.visibilitychange?.(); await flush(); }
  };
}

test('feedback page explains weekly eligibility and provides a sign-in return path', () => {
  assert.match(page, /<title>Website Feedback/);
  assert.match(page, /id="feedback-form"/);
  assert.match(page, /name="comment"[^>]*maxlength="1000"/);
  assert.match(page, /one review every 7 days/);
  assert.match(page, /href="\/demos\/\?login=feedback"/);
  assert.match(page, /id="feedback-availability"[^>]*role="status"/);
  assert.doesNotMatch(page, /No account is needed/);
  const ratings = [...page.matchAll(/type="radio" name="rating" value="(\d)" required/g)].map((match) => Number(match[1]));
  assert.deepEqual(ratings, [1, 2, 3, 4, 5]);
  assert.match(main, /href="\/feedback\/">Feedback/);
  assert.match(analyzer, /href="\/feedback\/">Feedback/);
  assert.match(oldStudy, /http-equiv="refresh" content="0; url=\/feedback\/"/);
});

test('feedback reuses the existing session instead of prompting a second sign-in', async () => {
  assert.match(page, /id="feedback-sign-in"[^>]*hidden/);
  assert.doesNotMatch(page, /comment is optional\. Sign in to send/);
  assert.match(client, /signIn\.hidden = signedIn \|\| checking/);
  const app = harness({ signedIn: true });
  await app.ready();
  assert.equal(app.signIn.hidden, true);
  assert.equal(app.submit.disabled, false);
  assert.equal(app.requests[0].options.headers.Authorization, 'Bearer verified-access-token');
});

test('accepted feedback starts the returned cooldown and disables repeat submission', async () => {
  const app = harness({ rating: '4', comment: '   Great interface   ' });
  await app.ready();
  assert.equal(app.submit.disabled, false);
  await app.submitForm();
  const posts = app.requests.filter(r => r.options.method === 'POST');
  assert.equal(posts.length, 1);
  assert.equal(posts[0].url, 'https://example.execute-api.us-east-1.amazonaws.com/feedback');
  assert.equal(posts[0].options.headers.Authorization, 'Bearer verified-access-token');
  assert.equal(posts[0].options.credentials, 'omit');
  assert.deepEqual(JSON.parse(posts[0].options.body), { rating: 4, comment: 'Great interface' });
  assert.match(app.status.textContent, /Thank you/);
  assert.equal(app.status.dataset.tone, 'success');
  assert.equal(app.submit.disabled, true);
  assert.match(app.availability.textContent, /already sent a review/);
  assert.equal(app.resets, 1);
});

test('signed-out visitors are asked to sign in and never call the feedback API', async () => {
  const app = harness({ signedIn: false });
  await app.ready();
  assert.equal(app.requests.length, 0);
  assert.equal(app.submit.disabled, true);
  assert.equal(app.signIn.hidden, false);
  await app.submitForm();
  assert.equal(app.requests.length, 0);
  assert.match(app.status.textContent, /sign in/);
});

test('server cooldown survives reload and blocks a form submission', async () => {
  const app = harness({ getData: cooldown });
  await app.ready();
  assert.equal(app.submit.disabled, true);
  assert.match(app.availability.textContent, /submit another on/);
  await app.submitForm();
  assert.equal(app.requests.filter(r => r.options.method === 'POST').length, 0);
  assert.equal(app.form.elements.comment.value, 'Clear reports');
});

test('unconfigured API and invalid usability scores never submit feedback', async () => {
  const disconnected = harness({ api: '' });
  assert.equal(disconnected.submit.disabled, true);
  assert.match(disconnected.status.textContent, /temporarily unavailable/);
  const invalid = harness({ rating: '' });
  await invalid.submitForm();
  assert.equal(invalid.requests.filter(r => r.options.method === 'POST').length, 0);
  assert.match(invalid.status.textContent, /Choose a usability rating/);
});

test('missing or malformed weekly contract fails closed before POST', async () => {
  for (const getData of [{ submitted: true }, {}, { ...eligible, can_submit: 'yes' }, { ...eligible, cooldown_seconds: 60 }, { ...cooldown, next_allowed_at: null }]) {
    const app = harness({ getData });
    await app.submitForm();
    assert.equal(app.submit.disabled, true);
    assert.equal(app.requests.filter(r => r.options.method === 'POST').length, 0);
    assert.match(app.status.textContent, /temporarily unavailable/);
  }
});

test('a missing deployed status route never falls back to anonymous feedback', async () => {
  const app = harness({ getStatus: 404 });
  await app.submitForm();
  assert.equal(app.submit.disabled, true);
  assert.equal(app.requests.filter(r => r.options.method === 'POST').length, 0);
});

test('concurrent review from another tab displays the server date and preserves draft', async () => {
  const app = harness({ postStatus: 429, postData: { error: { code: 'feedback_cooldown' }, feedback: cooldown }, comment: 'Keep this draft' });
  await app.submitForm();
  assert.equal(app.status.dataset.tone, 'error');
  assert.match(app.status.textContent, /next review is available on/);
  assert.equal(app.submit.disabled, true);
  assert.equal(app.form.elements.comment.value, 'Keep this draft');
  assert.equal(app.resets, 0);
});

test('daily limit is distinguished from the weekly account cooldown', async () => {
  const app = harness({ postStatus: 429, postData: { error: { code: 'feedback_limit_reached' } } });
  await app.submitForm();
  assert.match(app.status.textContent, /try again tomorrow/);
  assert.equal(app.resets, 0);
  assert.equal(app.submit.disabled, true);
});

test('ambiguous submission is not replayed and requires a fresh eligibility check', async () => {
  const app = harness({ fetcher: async (_url, options) => {
    if (options.method === 'POST') throw new Error('Connection lost');
    return { ok: true, status: 200, async json() { return eligible; } };
  } });
  await app.submitForm();
  assert.equal(app.requests.filter(r => r.options.method === 'POST').length, 1);
  assert.equal(app.submit.disabled, true);
  assert.match(app.status.textContent, /Check availability before trying again/);
  assert.equal(app.resets, 0);
});

test('sign-out clears eligibility and a new account reads its own status', async () => {
  const app = harness();
  await app.ready();
  await app.auth('');
  assert.equal(app.submit.disabled, true);
  assert.equal(app.signIn.hidden, false);
  await app.auth('other-account-token');
  assert.equal(app.submit.disabled, false);
  assert.equal(app.requests.at(-1).options.headers.Authorization, 'Bearer other-account-token');
});

test('a return to the tab refreshes authoritative eligibility', async () => {
  const app = harness();
  await app.ready();
  const count = app.requests.length;
  await app.revisit();
  assert.equal(app.requests.length, count + 1);
  assert.equal(app.requests.at(-1).options.method, 'GET');
});
