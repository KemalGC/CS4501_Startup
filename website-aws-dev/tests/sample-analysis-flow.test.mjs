import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { webcrypto } from 'node:crypto';
import { runInNewContext } from 'node:vm';
import { test } from 'node:test';

const client = readFileSync(new URL('../assets/aws-client.js', import.meta.url), 'utf8');
const backendLibrary = readFileSync(new URL('../../strokesense/aws_app/library.py', import.meta.url), 'utf8');
const historyPageLimit = Number(backendLibrary.match(/^MAX_PAGE_SIZE = (\d+)$/m)?.[1]);
assert.ok(Number.isSafeInteger(historyPageLimit) && historyPageLimit > 0, 'The history fixture must enforce the backend page-size contract');
const sampleClient = readFileSync(new URL('../assets/sample-video.js', import.meta.url), 'utf8');
const sampleBytes = readFileSync(new URL('../sample-media/rowing-20s.mp4', import.meta.url));
const samplePath = '/sample-media/rowing-20s.mp4';
const sampleName = 'strokesense-rowing-20s.mp4';
const apiBase = 'https://analysis.example.test';
const authKey = 'strokesense-aws-dev-auth';
const pkceKey = 'strokesense-aws-dev-pkce';
const activeJobKey = 'strokesense-aws-dev-active-job';
const jobId = 'e'.repeat(32);
const partSize = 5 * 1024 * 1024;
const periodStart = Math.floor(Date.now() / 1000);
const reportHtml = '<html><body>Report generated for this uploaded sample and job.</body></html>';
const json = (body = {}, status = 200) => new Response(JSON.stringify(body), {
  status, headers: { 'Content-Type': 'application/json' }
});
const auth = (now = Date.now()) => JSON.stringify({ accessToken: 'test-access-token', expiresAt: now + 600_000 });
const initialAllowance = () => ({ policy_version: 'weekly-v1', limit_bytes: 300_000_000,
  remaining_bytes: 300_000_000, reserved_bytes: 0, used_bytes: 0,
  period_seconds: 604800, period_start: null, period_end: null });
const perVideoAllowance = () => ({ policy_version: 'per-video-v1', max_video_bytes: 100_000_000,
  limit_bytes: null, remaining_bytes: null, reserved_bytes: null, used_bytes: null,
  period_seconds: null, period_start: null, period_end: null });
const initialAdmission = () => ({ allowed: true, scope: 'account', policy_version: 'account-v1',
  daily: { limit: 15, used: 0, remaining: 15, resets_at: periodStart + 86400 },
  monthly: { limit: 50, used: 0, remaining: 50, resets_at: periodStart + 2_592_000 } });
const deferred = () => {
  let resolve;
  let reject;
  const promise = new Promise((yes, no) => { resolve = yes; reject = no; });
  return { promise, resolve, reject };
};

async function eventually(check, message = 'Expected browser state did not arrive') {
  const end = Date.now() + 3_000;
  while (Date.now() < end) {
    if (check()) return;
    await new Promise(resolve => setImmediate(resolve));
  }
  assert.ok(check(), message);
}

function page({ signedIn = true, storage = new Map(), search = '', preview = false,
  allowance = initialAllowance(), admission = initialAdmission(), intercept = () => undefined, states = ['runnable', 'running', 'succeeded'], now, guestDemo = null, session = null } = {}) {
  if (signedIn && !storage.has(authKey)) storage.set(authKey, auth(now));
  const PageDate = now === undefined ? Date : class extends Date {
    constructor(...args) { super(...(args.length ? args : [now])); }
    static now() { return now; }
  };
  const elements = new Map();
  const requests = [];
  const navigation = [];
  const historyEvents = [];
  const mediaRenders = [];
  const balanceLabels = [];
  const feedbackMessages = [];
  const timers = new Map();
  const events = new Map();
  let timerId = 0;
  let poll = 0;
  let balance = structuredClone(allowance);
  let capability = preview;
  let submissionLimits = structuredClone(admission);
  let uploadSize = 0;
  const element = id => {
    if (!elements.has(id)) elements.set(id, {
      id, listeners: new Map(), hidden: false, disabled: false, checked: false,
      value: '', dataset: {}, attributes: new Map(), clicks: 0, focused: false,
      _textContent: '',
      get textContent() { return this._textContent; },
      set textContent(value) {
        this._textContent = String(value);
        if (id === 'account-allowance') balanceLabels.push(this._textContent);
        if (id === 'upload-feedback') feedbackMessages.push(this._textContent);
      },
      classList: { toggle() {}, add() {}, remove() {} },
      setAttribute(name, value) { this.attributes.set(name, String(value)); },
      removeAttribute(name) { this.attributes.delete(name); if (name === 'srcdoc') this.srcdoc = ''; },
      addEventListener(name, callback) { this.listeners.set(name, callback); },
      click() { this.clicks += 1; return this.listeners.get('click')?.(); },
      pause() {}, load() {}, scrollIntoView() {}, focus() { this.focused = true; }
    });
    return elements.get(id);
  };
  class LocalURL extends URL {}
  LocalURL.createObjectURL = () => 'blob:local-test';
  LocalURL.revokeObjectURL = () => {};
  const window = {
    STROKESENSE_AWS_CONFIG: { apiBaseUrl: apiBase, cognitoDomain: 'https://login.example.test',
      cognitoClientId: 'public-client', cpuAnalysisEnabled: true },
    location: { origin: 'https://strokesense.example.test', search, hash: '',
      assign: value => navigation.push(value), replace: value => navigation.push(value) },
    crypto: webcrypto, addEventListener(name, callback) { events.set(name, callback); },
    StrokeSenseAllowance: { isWeekly: true },
    ...(guestDemo ? { StrokeSenseGuestDemo: guestDemo } : {}),
    ...(session ? { StrokeSenseSession: session } : {}),
    StrokeSenseMediaViewer: { clear() {}, render: (...args) => mediaRenders.push(args) },
    StrokeSenseRecentAnalyses: {
      refresh() {}, signedOut() {},
      notifySubmitted: (...args) => historyEvents.push(['submitted', ...args]),
      notifyCompleted: (...args) => historyEvents.push(['completed', ...args]),
      notifyAborted: (...args) => historyEvents.push(['aborted', ...args])
    }
  };
  const defaultRequest = async (url, options) => {
    if (url === samplePath) return new Response(sampleBytes, {
      headers: { 'Content-Type': 'video/mp4', 'Content-Length': String(sampleBytes.length) }
    });
    if (url === apiBase + '/account') return json({ capabilities: { premium_cpu_preview: capability }, allowance: balance, admission: submissionLimits });
    if (url.startsWith(apiBase + '/analysis/jobs?')) {
      const pageSize = new URL(url).searchParams.get('limit') || '';
      if (!/^\d+$/.test(pageSize) || Number(pageSize) < 1 || Number(pageSize) > historyPageLimit) {
        return json({ error: { code: 'invalid_page_size' } }, 400);
      }
      return json({ jobs: [], next_cursor: null });
    }
    if (url.endsWith('/oauth2/token')) return json({ access_token: 'test-access-token', expires_in: 3600 });
    if (url === apiBase + '/uploads/start') {
      const body = JSON.parse(options.body);
      uploadSize = body.size_bytes;
      if (balance.policy_version !== 'per-video-v1') balance = { ...balance,
        remaining_bytes: balance.remaining_bytes - uploadSize, reserved_bytes: balance.reserved_bytes + uploadSize,
        period_start: periodStart, period_end: periodStart + 604800 };
      return json({ video_id: jobId, part_size_bytes: partSize, part_count: Math.ceil(body.size_bytes / partSize) });
    }
    if (url === apiBase + '/uploads/part') {
      return json({ url: 'https://private-media.example.test/part/' + JSON.parse(options.body).part_number });
    }
    if (url.startsWith('https://private-media.example.test/part/')) {
      return new Response('', { headers: { ETag: '"etag-' + url.split('/').at(-1) + '"' } });
    }
    if (url === apiBase + '/uploads/complete') return json({});
    if (url === apiBase + '/uploads/abort') {
      if (balance.policy_version !== 'per-video-v1') balance = { ...balance,
        remaining_bytes: balance.remaining_bytes + uploadSize, reserved_bytes: balance.reserved_bytes - uploadSize };
      uploadSize = 0;
      return json({});
    }
    if (url === apiBase + '/analysis/jobs' && options.method === 'POST') return json({ job_id: jobId });
    if (url === apiBase + '/analysis/jobs/' + jobId) {
      const status = states[poll++] || 'succeeded';
      if (status === 'succeeded' && balance.policy_version !== 'per-video-v1') balance = {
        ...balance, used_bytes: balance.used_bytes + balance.reserved_bytes, reserved_bytes: 0 };
      return json({ job_id: jobId, status, tier: 'free' });
    }
    if (url === apiBase + '/reports/' + jobId) return json({ download_url: 'https://private-media.example.test/report.json' });
    if (url === 'https://private-media.example.test/report.json') return json({
      schema_version: 'strokesense-free-report-v1', tier: 'free', job_id: jobId, report_html: reportHtml
    });
    if (url === apiBase + '/reports/' + jobId + '/artifacts') return json({
      job_id: jobId, annotated_video: { available: true, url: 'https://private-media.example.test/annotated.mp4' }
    });
    throw Error('Unexpected mock request: ' + url);
  };
  const context = {
    window, document: { getElementById: element },
    sessionStorage: { getItem: key => storage.get(key) || null,
      setItem: (key, value) => storage.set(key, value), removeItem: key => storage.delete(key) },
    history: { replaceState(_state, _title, url) { window.location.search = new URL(url).search; } },
    fetch: async (url, options = {}) => {
      requests.push({ url, options });
      const replacement = intercept(url, options);
      return replacement === undefined ? defaultRequest(url, options) : replacement;
    },
    crypto: webcrypto, URL: LocalURL, URLSearchParams, File, Blob, Uint8Array, AbortController,
    TextEncoder, atob, btoa, Date: PageDate, Promise,
    setTimeout(callback, delay) {
      const id = ++timerId;
      if (delay === 5000) queueMicrotask(callback);
      else timers.set(id, { callback, delay });
      return id;
    },
    clearTimeout: id => timers.delete(id)
  };
  runInNewContext(client, context);
  runInNewContext(sampleClient, context);
  return {
    element, storage, requests, navigation, historyEvents, mediaRenders, balanceLabels, feedbackMessages, window, events,
    expireTimeouts(delay) {
      for (const [id, timer] of timers) {
        if (timer.delay === delay) { timers.delete(id); timer.callback(); }
      }
    },
    click: id => element(id).click(),
    async sample() {
      element('use-sample-video').click();
      await eventually(() => element('selected-file-name').textContent === sampleName, 'Verified sample was not selected');
    },
    choose(file) { element('video-upload').files = [file]; element('video-upload').listeners.get('change')(); },
    capability(value) { capability = value; },
    balance(value) { balance = structuredClone(value); },
    admission(value) { submissionLimits = structuredClone(value); },
    async ready() { await eventually(() => requests.some(item => item.url === apiBase + '/account') &&
      !element('refresh-account').disabled, 'Account read did not settle'); },
    posts: () => requests.filter(({ options }) => options.method === 'POST' && !(options.body instanceof URLSearchParams))
  };
}

test('the verified 20-second sample goes through real multipart upload, submission, polling, and owner report rendering', async () => {
  const app = page();
  await app.ready();
  assert.equal(app.requests.filter(item => item.url === samplePath).length, 0, 'initial preview must not download the clip');
  assert.equal(app.element('premium-private-preview').hidden, true);
  assert.equal(app.element('account-allowance').textContent, '300 MB left of 300 MB');
  await app.sample();
  assert.equal(app.element('local-preview').hidden, false);
  assert.equal(app.element('sample-preview').hidden, false, 'the fixed demo remains visible after choosing the sample');
  assert.equal(app.posts().length, 0, 'sample selection must not reserve allowance or start a job');
  assert.equal(app.element('run-analysis').disabled, false);
  assert.equal(app.element('run-analysis').focused, true);
  await app.click('run-analysis');
  await app.ready();
  const start = app.requests.find(item => item.url === apiBase + '/uploads/start');
  assert.deepEqual(JSON.parse(start.options.body), { filename: sampleName, content_type: 'video/mp4',
    size_bytes: 7_773_815, tier: 'free', allow_admin_review: false });
  const parts = app.requests.filter(item => item.options.method === 'PUT');
  assert.equal(parts.length, 2);
  assert.deepEqual(parts.map(item => item.options.body.size).sort((a, b) => b - a), [partSize, sampleBytes.length - partSize]);
  const uploaded = Buffer.concat(await Promise.all(parts.map(async item => Buffer.from(await item.options.body.arrayBuffer()))));
  assert.deepEqual(uploaded, sampleBytes, 'the uploaded bytes must be the verified local sample');
  const complete = app.requests.find(item => item.url === apiBase + '/uploads/complete');
  assert.deepEqual(JSON.parse(complete.options.body), { video_id: jobId,
    parts: [{ part_number: 1, etag: '"etag-1"' }, { part_number: 2, etag: '"etag-2"' }] });
  const submit = app.requests.find(item => item.url === apiBase + '/analysis/jobs');
  assert.deepEqual(JSON.parse(submit.options.body), { video_id: jobId });
  for (const request of app.requests.filter(item => item.url.startsWith(apiBase))) {
    assert.equal(request.options.headers.Authorization, 'Bearer test-access-token');
  }
  assert.equal(app.requests.filter(item => item.url === apiBase + '/analysis/jobs/' + jobId).length, 3);
  assert.equal(app.element('report-frame').srcdoc, reportHtml);
  assert.equal(app.element('analysis-result').hidden, false);
  assert.equal(app.element('analysis-status').textContent, 'Report ready');
  assert.equal(app.element('download-report').download, 'strokesense-report-' + jobId + '.html');
  assert.equal(app.mediaRenders[0][0].job_id, jobId);
  assert.equal(app.mediaRenders[0][1].annotated_video.available, true);
  assert.ok(app.historyEvents.some(event => event[0] === 'completed' && event[1] === jobId));
  assert.equal(app.requests.filter(item => item.url === apiBase + '/account').length, 5, 'account reads cover auth, preflight, reservation, submission count, and final outcome, not every poll');
  assert.equal(app.element('allowance-meter').value, 300_000_000 - sampleBytes.length);
  assert.match(app.element('account-allowance-detail').textContent, /7\.8 MB used · 0 MB reserved/);
});

test('the per-video policy shows daily counts with no second balance, meter, or weekly renewal', async () => {
  const admission = initialAdmission();
  admission.daily.used = 3;
  admission.daily.remaining = 12;
  admission.monthly.used = 3;
  admission.monthly.remaining = 47;
  const app = page({ allowance: perVideoAllowance(), admission });
  await app.ready();
  assert.equal(app.element('account-submissions').textContent, '12 of 15 analyses left today');
  assert.equal(app.element('account-submissions-detail').textContent, '3 used today · 47 of 50 left this month.');
  assert.equal(app.element('submission-meter').hidden, false);
  assert.equal(app.element('submission-meter').value, 12);
  assert.match(app.element('account-submissions-reset').textContent, /Daily count resets/);
  assert.equal(app.element('legacy-upload-allowance').hidden, true);
  assert.equal(app.element('account-upload-policy').hidden, true);
  assert.equal(app.element('allowance-meter').hidden, true);
  for (const id of ['account-allowance', 'account-allowance-detail', 'account-allowance-renewal', 'account-allowance-checked']) {
    assert.equal(app.element(id).textContent, '', id);
  }
  assert.match(app.element('backend-detail').textContent, /100 MB/);
  const html = readFileSync(new URL('../demos/index.html', import.meta.url), 'utf8');
  assert.match(html, /100 MB maximum per video/);
  assert.match(html, /id="legacy-upload-allowance"[^>]*hidden/);
  assert.doesNotMatch(html, /300 MB/);
});

test('four 100 MB videos can complete under the per-video policy while personal submission counts are refreshed', async () => {
  let submissions = 0;
  const app = page({ allowance: perVideoAllowance(), states: ['succeeded'], intercept: (url, options) => {
    if (url === apiBase + '/analysis/jobs' && options.method === 'POST') {
      submissions += 1;
      const admission = initialAdmission();
      for (const period of ['daily', 'monthly']) {
        admission[period].used = submissions;
        admission[period].remaining -= submissions;
      }
      app.admission(admission);
    }
    return undefined;
  } });
  await app.ready();
  // One backing Blob can serve each selection without allocating four videos.
  const footage = new Blob(Array(100).fill(new Uint8Array(1_000_000)), { type: 'video/mp4' });
  for (let index = 1; index <= 4; index += 1) {
    app.choose(new File([footage], 'rowing-session-' + index + '.mp4', { type: 'video/mp4' }));
    assert.equal(app.element('run-analysis').disabled, false);
    await app.click('run-analysis');
    await app.ready();
    assert.equal(app.element('analysis-status').textContent, 'Report ready');
    assert.equal(app.element('account-submissions').textContent, (15 - index) + ' of 15 analyses left today');
    assert.equal(app.element('legacy-upload-allowance').hidden, true);
  }
  const starts = app.posts().filter(item => item.url === apiBase + '/uploads/start');
  assert.equal(starts.length, 4);
  assert.equal(starts.reduce((sum, item) => sum + JSON.parse(item.options.body).size_bytes, 0), 400_000_000);
  assert.equal(app.requests.filter(item => item.options.method === 'PUT')
    .reduce((sum, item) => sum + item.options.body.size, 0), 400_000_000);
  assert.equal(submissions, 4);
  assert.equal(app.element('account-submissions-detail').textContent, '4 used today · 46 of 50 left this month.');
  assert.equal(app.element('account-allowance').textContent, '');
});

test('the per-video policy still rejects a video one byte over 100 MB before upload', async () => {
  const app = page({ allowance: perVideoAllowance() });
  await app.ready();
  app.choose({ name: 'too-large.mp4', size: 100_000_001, type: 'video/mp4' });
  assert.equal(app.element('run-analysis').disabled, true);
  assert.match(app.element('upload-feedback').textContent, /100 MB/);
  await app.click('run-analysis');
  assert.equal(app.posts().length, 0);
});

test('per-video policy parsing rejects missing, non-null, or incompatible contract fields', async () => {
  const malformed = [
    { limit_bytes: 300_000_000 }, { remaining_bytes: 0 }, { remaining_bytes: undefined },
    { used_bytes: 300_000_000 }, { reserved_bytes: 0 }, { period_seconds: 604800 },
    { period_start: periodStart }, { period_end: periodStart + 604800 },
    { max_video_bytes: 100_000_001 }, { max_video_bytes: undefined }, { policy_version: 'per-video-v2' }
  ];
  for (const change of malformed) {
    const app = page({ allowance: { ...perVideoAllowance(), ...change } });
    await app.ready();
    app.choose(new File(['video'], 'rowing.mp4', { type: 'video/mp4' }));
    assert.equal(app.element('run-analysis').disabled, true, JSON.stringify(change));
    assert.match(app.element('run-helper').textContent, /could not confirm/);
    await app.click('run-analysis');
    assert.equal(app.posts().length, 0);
  }
});

test('the per-video policy cannot bypass missing, legacy, or malformed personal admission', async () => {
  const legacy = initialAdmission();
  delete legacy.scope;
  delete legacy.policy_version;
  for (const admission of [null, legacy, { ...initialAdmission(), scope: 'global' },
    { ...initialAdmission(), allowed: undefined }]) {
    const app = page({ allowance: perVideoAllowance(), admission });
    await app.ready();
    app.choose(new File(['video'], 'rowing.mp4', { type: 'video/mp4' }));
    assert.equal(app.element('run-analysis').disabled, true);
    assert.match(app.element('run-helper').textContent, /could not confirm your daily and monthly/);
    await app.click('run-analysis');
    assert.equal(app.posts().length, 0);
  }
});

test('daily and monthly caps still block new uploads after the combined byte budget is removed', async () => {
  for (const period of ['daily', 'monthly']) {
    const admission = initialAdmission();
    admission.allowed = false;
    admission[period].used = admission[period].limit;
    admission[period].remaining = 0;
    const app = page({ allowance: perVideoAllowance(), admission });
    await app.ready();
    app.choose(new File(['video'], 'rowing.mp4', { type: 'video/mp4' }));
    assert.equal(app.element('run-analysis').disabled, true);
    assert.match(app.element('run-helper').textContent, new RegExp('Your account.*' + period + ' limit'));
    await app.click('run-analysis');
    assert.equal(app.posts().length, 0);
    assert.equal(app.element('legacy-upload-allowance').hidden, true);
  }
});

test('per-video preflight catches another tab consuming the last daily slot', async () => {
  const app = page({ allowance: perVideoAllowance() });
  await app.ready();
  app.choose(new File(['video'], 'rowing.mp4', { type: 'video/mp4' }));
  const admission = initialAdmission();
  admission.allowed = false;
  admission.daily.used = 15;
  admission.daily.remaining = 0;
  app.admission(admission);
  await app.click('run-analysis');
  assert.equal(app.posts().length, 0);
  assert.equal(app.element('run-analysis').disabled, true);
  assert.match(app.element('run-helper').textContent, /daily limit of 15/);
  assert.equal(app.element('selected-file-name').textContent, 'rowing.mp4');
});

test('losing a previously available account route cannot reopen the old upload fallback', async () => {
  let unavailable = false;
  const app = page({ allowance: perVideoAllowance(), intercept: url =>
    unavailable && url === apiBase + '/account' ? json({}, 404) : undefined });
  await app.ready();
  app.choose(new File(['video'], 'rowing.mp4', { type: 'video/mp4' }));
  assert.equal(app.element('run-analysis').disabled, false);
  unavailable = true;
  await app.click('run-analysis');
  assert.equal(app.element('run-analysis').disabled, true);
  assert.equal(app.posts().length, 0);
  await app.click('refresh-account');
  await app.click('run-analysis');
  assert.equal(app.element('run-analysis').disabled, true);
  assert.equal(app.posts().length, 0);
  assert.equal(app.element('selected-file-name').textContent, 'rowing.mp4');
});

test('a verified public per-video policy can deny the old-route fallback but cannot authorize uploads itself', async () => {
  const app = page({ intercept: url => url === apiBase + '/account' ? json({}, 404) : undefined });
  await app.ready();
  app.window.StrokeSenseAllowance.isPerVideo = true;
  app.choose(new File(['video'], 'rowing.mp4', { type: 'video/mp4' }));
  assert.equal(app.element('run-analysis').disabled, true);
  await app.click('run-analysis');
  assert.equal(app.posts().length, 0);
});

test('an exhausted legacy byte budget remains enforced until a valid account policy activates the update', async () => {
  const app = page({ allowance: { ...initialAllowance(), remaining_bytes: 0, used_bytes: 300_000_000 } });
  await app.ready();
  app.choose(new File(['video'], 'rowing.mp4', { type: 'video/mp4' }));
  app.window.StrokeSenseAllowance.isPerVideo = true;
  assert.equal(app.element('run-analysis').disabled, true, 'a public health hint is not upload authorization');
  assert.equal(app.element('legacy-upload-allowance').hidden, false);
  assert.match(app.element('account-upload-policy').textContent, /still applying a weekly upload limit/);
  assert.equal(app.element('account-allowance').textContent, '0 MB left of 300 MB');
  await app.click('run-analysis');
  assert.equal(app.posts().length, 0);
  app.balance(perVideoAllowance());
  await app.click('refresh-account');
  assert.equal(app.element('run-analysis').disabled, false);
  assert.equal(app.element('legacy-upload-allowance').hidden, true);
  assert.equal(app.element('account-upload-policy').textContent, '');
  assert.equal(app.element('account-allowance').textContent, '');
});

test('Google sign-in restores only the fixed public sample without forwarding preview-share parameters or starting analysis', async () => {
  const first = page({ signedIn: false, search: '?_vercel_share=test-preview-share' });
  await first.sample();
  assert.equal(first.element('run-analysis').disabled, true);
  assert.equal(first.element('google-login').focused, true);
  await first.click('run-analysis');
  assert.equal(first.posts().length, 0);
  await first.click('google-login');
  const pending = JSON.parse(first.storage.get(pkceKey));
  assert.equal(pending.publicSample, 'rowing-20s-v1');
  assert.deepEqual(Object.keys(pending).sort(), ['createdAt', 'publicSample', 'returnTo', 'state', 'verifier']);
  assert.equal(first.navigation.length, 1);
  assert.equal(new URL(first.navigation[0]).searchParams.get('redirect_uri'), 'https://strokesense.example.test/demos/');
  assert.doesNotMatch(first.navigation[0] + first.storage.get(pkceKey), /test-preview-share|_vercel_share/);
  const callback = page({ signedIn: false, storage: first.storage,
    search: '?code=test-code&state=' + encodeURIComponent(pending.state) });
  await eventually(() => callback.element('selected-file-name').textContent === sampleName);
  assert.equal(callback.requests.filter(item => item.url === samplePath).length, 1);
  assert.equal(callback.element('run-analysis').disabled, false);
  assert.equal(callback.posts().length, 0, 'an OAuth return must never start analysis automatically');
  assert.equal(callback.storage.has(pkceKey), false);
});

test('a protected same-origin sample uses the host access cookie while account requests retain bearer-only authorization', async () => {
  const app = page({ intercept: (url, options) => {
    if (url === samplePath && options.credentials !== 'same-origin') {
      return new Response('<html>Preview authentication required</html>', {
        status: 401, headers: { 'Content-Type': 'text/html' }
      });
    }
    return undefined;
  } });
  await app.ready();
  await app.sample();
  const sample = app.requests.find(item => item.url === samplePath);
  assert.equal(sample.options.mode, 'same-origin');
  assert.equal(sample.options.redirect, 'error');
  assert.equal(sample.options.headers, undefined);
  assert.equal(sample.url.includes('?'), false);
  const account = app.requests.find(item => item.url === apiBase + '/account');
  assert.equal(account.options.credentials, 'omit');
  assert.equal(account.options.headers.Authorization, 'Bearer test-access-token');
  assert.equal(app.posts().length, 0);
});

test('a forged OAuth state, unknown sample ID, or newer local file cannot trigger sample restoration', async () => {
  for (const [state, publicSample] of [['wrong-state', 'rowing-20s-v1'], ['good-state', 'https://untrusted.test/private.mp4']]) {
    const storage = new Map([[pkceKey, JSON.stringify({ verifier: 'test', state: 'good-state', createdAt: Date.now(), publicSample })]]);
    const app = page({ signedIn: false, storage, search: '?code=test&state=' + state });
    await new Promise(resolve => setImmediate(resolve));
    assert.equal(app.requests.filter(item => item.url === samplePath).length, 0);
    assert.equal(app.posts().length, 0);
  }
  const exchange = deferred();
  const storage = new Map([[pkceKey, JSON.stringify({ verifier: 'test', state: 'valid', createdAt: Date.now(), publicSample: 'rowing-20s-v1' })]]);
  const app = page({ signedIn: false, storage, search: '?code=test&state=valid',
    intercept: url => url.endsWith('/oauth2/token') ? exchange.promise : undefined });
  app.choose(new File(['private recording'], 'my-new-video.mp4', { type: 'video/mp4' }));
  exchange.resolve(json({ access_token: 'test-access-token', expires_in: 3600 }));
  await app.ready();
  assert.equal(app.element('selected-file-name').textContent, 'my-new-video.mp4');
  assert.equal(app.requests.filter(item => item.url === samplePath).length, 0);
});

test('a saved analysis takes precedence over restoring a sample after sign-in', async () => {
  const storage = new Map([
    [activeJobKey, jobId],
    [pkceKey, JSON.stringify({ verifier: 'test', state: 'valid', createdAt: Date.now(), publicSample: 'rowing-20s-v1' })]
  ]);
  const app = page({ signedIn: false, storage, search: '?code=test&state=valid', states: ['succeeded'] });
  await eventually(() => app.element('analysis-status').textContent === 'Report ready');
  assert.equal(app.requests.filter(item => item.url === samplePath).length, 0);
  assert.equal(app.posts().length, 0);
  assert.equal(app.element('report-frame').srcdoc, reportHtml);
});

test('the sample receives the normal server quota denial before upload or job submission', async () => {
  const app = page({ intercept: url => url === apiBase + '/uploads/start'
    ? json({ error: { code: 'free_quota_exhausted' } }, 403) : undefined });
  await app.ready();
  await app.sample();
  await app.click('run-analysis');
  assert.equal(app.posts().length, 1);
  assert.equal(app.requests.some(item => item.options.method === 'PUT'), false);
  assert.match(app.element('upload-feedback').textContent, /still applying an upload allowance/);
});

test('only a current server capability exposes the private preview, which still spends Free allowance', async () => {
  const app = page({ preview: true });
  await app.ready();
  assert.equal(app.element('premium-private-preview').hidden, false);
  app.element('premium-preview-toggle').checked = true;
  await app.sample();
  await app.click('run-analysis');
  const upload = JSON.parse(app.requests.find(item => item.url === apiBase + '/uploads/start').options.body);
  assert.equal(upload.tier, 'free');
  assert.equal(upload.compute_mode, 'premium_preview');
  assert.equal(upload.size_bytes, sampleBytes.length);
  assert.equal(app.element('file-limit').textContent, 'Up to 100 MB');
  app.capability(false);
  await app.click('refresh-account');
  assert.equal(app.element('premium-private-preview').hidden, true);
  assert.equal(app.element('premium-preview-toggle').checked, false);
});

test('a forged checkbox or token display email cannot grant private preview access', async () => {
  const storage = new Map([[authKey, JSON.stringify({ accessToken: 'test-access-token', expiresAt: Date.now() + 600_000,
    idToken: 'header.' + Buffer.from(JSON.stringify({ email: 'owner@example.test', premium_cpu_preview: true })).toString('base64url') + '.signature' })]]);
  const app = page({ storage });
  await app.ready();
  app.element('premium-preview-toggle').checked = true;
  await app.sample();
  await app.click('run-analysis');
  const upload = JSON.parse(app.requests.find(item => item.url === apiBase + '/uploads/start').options.body);
  assert.equal(upload.tier, 'free');
  assert.equal(Object.hasOwn(upload, 'compute_mode'), false);
  assert.equal(app.element('premium-private-preview').hidden, true);
});

test('balances include reservations, explain renewal timing, and never invent a full balance on failures', async () => {
  const app = page({ allowance: { ...initialAllowance(), remaining_bytes: 150_000_000,
    reserved_bytes: 50_000_000, used_bytes: 100_000_000, period_start: periodStart, period_end: periodStart + 604800 } });
  await app.ready();
  assert.equal(app.element('account-allowance').textContent, '150 MB left of 300 MB');
  assert.equal(app.element('allowance-meter').value, 150_000_000);
  assert.match(app.element('account-allowance-detail').textContent, /100 MB used · 50 MB reserved/);
  assert.match(app.element('account-allowance-renewal').textContent, /Weekly upload allowance renews .+\(.+ remaining\)/);
  assert.equal(app.element('account-submissions').textContent, '15 of 15 analyses left today');
  for (const result of [json({}, 404), json({ error: { code: 'forbidden', message: 'PRIVATE ERROR' } }, 403),
    json({ capabilities: { premium_cpu_preview: false }, allowance: { ...initialAllowance(), remaining_bytes: -1 } })]) {
    const unavailable = page({ intercept: url => url === apiBase + '/account' ? result : undefined });
    await unavailable.ready();
    assert.equal(unavailable.element('account-allowance').textContent, 'Allowance temporarily unavailable');
    assert.equal(unavailable.element('allowance-meter').hidden, true);
    assert.equal(unavailable.element('premium-private-preview').hidden, true);
    assert.doesNotMatch(unavailable.element('account-allowance-detail').textContent, /PRIVATE ERROR|300 MB left/);
    unavailable.choose(new File(['video'], 'rowing.mp4', { type: 'video/mp4' }));
    assert.equal(unavailable.element('run-analysis').disabled, result.status !== 404,
      'only the older missing account route can fall back to server-side upload authorization');
  }
});

test('the primary daily reset and secondary upload renewal show their own dates and time zones', async () => {
  const now = Date.UTC(2026, 10, 29, 16, 36);
  const renewal = Date.UTC(2026, 11, 6, 3, 26) / 1000;
  const admission = initialAdmission();
  admission.daily.resets_at = Date.UTC(2026, 10, 30) / 1000;
  admission.monthly.resets_at = Date.UTC(2026, 11, 1) / 1000;
  const app = page({ now, admission, allowance: { ...initialAllowance(), remaining_bytes: 166_000_000,
    used_bytes: 134_000_000, period_start: renewal - 604800, period_end: renewal } });
  await app.ready();
  const weekly = app.element('account-allowance-renewal').textContent;
  const submissions = app.element('account-submissions-reset').textContent;
  assert.match(weekly, /6 days 10 hours remaining/);
  assert.doesNotMatch(weekly, /7 days/);
  const zone = new Intl.DateTimeFormat(undefined, { timeZoneName: 'short' })
    .formatToParts(new Date(renewal * 1000)).find(part => part.type === 'timeZoneName').value;
  assert.ok(weekly.includes(zone), 'the weekly renewal must identify the displayed time zone');
  assert.ok(submissions.includes(zone), 'the daily reset must identify the displayed time zone');
  assert.match(submissions, /Daily count resets/);
  assert.doesNotMatch(app.element('backend-detail').textContent, /count resets|Weekly upload|reserved/);
  if (Intl.DateTimeFormat().resolvedOptions().timeZone === 'America/New_York') {
    assert.match(weekly, /Dec 5, 10:26 PM EST/);
    assert.match(submissions, /Daily count resets Nov 29, 7:00 PM EST/);
  }
  assert.equal(app.element('account-allowance').textContent, '166 MB left of 300 MB');
  assert.equal(app.posts().length, 0);
});

test('renewal countdown handles near-boundary times without rounding up or inventing a renewed balance', async () => {
  const now = Date.UTC(2026, 10, 29, 16, 36);
  const cases = [
    [604800, '7 days remaining'],
    [86399, '23 hours 59 minutes remaining'],
    [3599, '59 minutes remaining'],
    [30, 'Less than a minute remaining'],
    [0, 'renewal time has arrived'],
    [-60, 'renewal time has arrived']
  ];
  for (const [seconds, expected] of cases) {
    const end = now / 1000 + seconds;
    const app = page({ now, allowance: { ...initialAllowance(), remaining_bytes: 166_000_000,
      used_bytes: 134_000_000, period_start: end - 604800, period_end: end } });
    await app.ready();
    const text = app.element('account-allowance-renewal').textContent;
    assert.ok(text.includes(expected), `${seconds}s: ${text}`);
    if (seconds <= 0) assert.match(text, /Select Refresh.*amount above is from the last check/);
    assert.equal(app.element('account-allowance').textContent, '166 MB left of 300 MB');
    assert.equal(app.posts().length, 0);
  }
});

test('a late account response after sign-out cannot expose allowance or private preview controls', async () => {
  const account = deferred();
  const app = page({ intercept: url => url === apiBase + '/account' ? account.promise : undefined });
  await eventually(() => app.requests.some(item => item.url === apiBase + '/account'));
  app.click('google-logout');
  account.resolve(json({ capabilities: { premium_cpu_preview: true }, allowance: initialAllowance() }));
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(app.element('premium-private-preview').hidden, true);
  assert.equal(app.element('allowance-meter').hidden, true);
  assert.equal(app.element('account-allowance').textContent, 'Sign in to see your remaining allowance.');
});

test('an old account 401 cannot erase a newer authenticated session', async () => {
  const oldAccount = deferred();
  const app = page({ intercept: (url, options) => url === apiBase + '/account' &&
    options.headers.Authorization === 'Bearer test-access-token' ? oldAccount.promise : undefined });
  await eventually(() => app.requests.some(item => item.url === apiBase + '/account'));
  app.click('google-logout');
  app.storage.set(authKey, JSON.stringify({ accessToken: 'new-session-token', expiresAt: Date.now() + 600_000 }));
  await app.click('refresh-account');
  oldAccount.resolve(json({ error: { code: 'unauthorized' } }, 401));
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(JSON.parse(app.storage.get(authKey)).accessToken, 'new-session-token');
  assert.equal(app.element('google-login').hidden, true);
  assert.equal(app.element('account-allowance').textContent, '300 MB left of 300 MB');
});

test('a known pre-admission Premium gate rejection releases the upload and allows standard retry', async () => {
  const app = page({ preview: true, intercept: (url, options) =>
    url === apiBase + '/analysis/jobs' && options.method === 'POST'
      ? json({ error: { code: 'premium_preview_unavailable' } }, 503) : undefined });
  await app.ready();
  app.element('premium-preview-toggle').checked = true;
  await app.sample();
  await app.click('run-analysis');
  await app.ready();
  assert.equal(app.requests.filter(item => item.url === apiBase + '/uploads/abort').length, 1);
  assert.equal(app.requests.filter(item => item.url === apiBase + '/analysis/jobs/' + jobId).length, 0);
  assert.equal(app.storage.has(activeJobKey), false);
  assert.equal(app.element('resume-analysis').hidden, true);
  assert.equal(app.element('run-analysis').disabled, false);
  assert.equal(app.element('account-allowance').textContent, '300 MB left of 300 MB');
  assert.match(app.element('upload-feedback').textContent, /Turn off the preview to use standard analysis/);
});

test('returning from browser history refreshes the account snapshot without starting analysis', async () => {
  const app = page();
  await app.ready();
  assert.match(app.element('account-allowance-checked').textContent, /Last checked at/);
  app.balance({ ...initialAllowance(), remaining_bytes: 100_000_000, used_bytes: 200_000_000 });
  app.events.get('pageshow')({ persisted: true });
  await app.ready();
  assert.equal(app.element('account-allowance').textContent, '100 MB left of 300 MB');
  assert.equal(app.requests.filter(item => item.url === apiBase + '/account').length, 2);
  assert.equal(app.posts().length, 0);
});

test('a browser-history return after sign-out elsewhere clears stale balance, preview access, and private report', async () => {
  const app = page({ preview: true });
  await app.ready();
  assert.equal(app.element('premium-private-preview').hidden, false);
  app.element('analysis-result').hidden = false;
  app.storage.delete(authKey);
  app.events.get('pageshow')({ persisted: true });
  assert.equal(app.element('premium-private-preview').hidden, true);
  assert.equal(app.element('allowance-meter').hidden, true);
  assert.equal(app.element('account-allowance').textContent, 'Sign in to see your remaining allowance.');
  assert.equal(app.element('google-login').hidden, false);
  assert.equal(app.element('google-logout').hidden, true);
  assert.equal(app.element('analysis-result').hidden, true);
  assert.equal(app.requests.filter(item => item.url === apiBase + '/account').length, 1,
    'a signed-out browser-history return must not contact the private account endpoint');
});

test('a browser-history return under a different valid session clears the previous private report and job', async () => {
  const app = page();
  await app.ready();
  await app.sample();
  await app.click('run-analysis');
  await app.ready();
  assert.equal(app.element('report-frame').srcdoc, reportHtml);
  assert.equal(app.storage.has(activeJobKey), true);
  app.storage.set(authKey, JSON.stringify({ accessToken: 'different-owner-session', expiresAt: Date.now() + 600_000 }));
  app.events.get('pageshow')({ persisted: true });
  assert.equal(app.element('report-frame').srcdoc, '');
  assert.equal(app.element('analysis-result').hidden, true);
  assert.equal(app.storage.has(activeJobKey), false);
  await app.ready();
  assert.equal(JSON.parse(app.storage.get(authKey)).accessToken, 'different-owner-session');
  assert.equal(app.element('account-allowance').textContent, '292.2 MB left of 300 MB');
});

test('cancelling a sample upload refreshes its released reservation without submitting a job', async () => {
  let started = false;
  const app = page({ intercept: (url, options) => {
    if (options.method !== 'PUT') return undefined;
    started = true;
    return new Promise((_resolve, reject) => options.signal.addEventListener('abort', () => reject(Error('cancelled')), { once: true }));
  } });
  await app.ready();
  await app.sample();
  const running = app.click('run-analysis');
  await eventually(() => started && app.element('account-allowance-detail').textContent.includes('reserved for uploads'));
  assert.equal(app.storage.get(activeJobKey), jobId, 'persist the upload ID before transferring parts so refresh can recover its state');
  assert.equal(app.element('current-analysis-name').textContent, sampleName);
  assert.ok(app.element('allowance-meter').value < 300_000_000);
  app.click('cancel-upload');
  await running;
  await app.ready();
  assert.equal(app.element('account-allowance').textContent, '300 MB left of 300 MB');
  assert.equal(app.requests.filter(item => item.url === apiBase + '/uploads/abort').length, 1);
  assert.equal(app.requests.filter(item => item.url === apiBase + '/analysis/jobs').length, 0);
});

test('cancelling before a late upload-start or completion response still aborts the same owned reservation', async () => {
  for (const endpoint of ['/uploads/start', '/uploads/complete']) {
    const pending = deferred();
    const app = page({ intercept: url => url === apiBase + endpoint ? pending.promise : undefined });
    await app.ready();
    await app.sample();
    const running = app.click('run-analysis');
    await eventually(() => app.requests.some(item => item.url === apiBase + endpoint));
    app.click('cancel-upload');
    pending.resolve(json(endpoint === '/uploads/start'
      ? { video_id: jobId, part_size_bytes: partSize, part_count: 2 } : {}));
    await running;
    await app.ready();
    assert.equal(app.requests.filter(item => item.url === apiBase + '/uploads/abort').length, 1, endpoint);
    assert.equal(app.requests.filter(item => item.url === apiBase + '/analysis/jobs').length, 0, endpoint);
    assert.equal(app.storage.has(activeJobKey), false, endpoint);
    assert.equal(app.element('current-analysis').hidden, true, endpoint);
    assert.match(app.element('upload-feedback').textContent, /Upload cancelled/);
  }
});

test('exhausted Free bytes disable new sample analyses even when the click handler is called directly', async () => {
  for (const reserved of [0, 300_000_000]) {
    const app = page({ allowance: { ...initialAllowance(), remaining_bytes: 0,
      used_bytes: 300_000_000 - reserved, reserved_bytes: reserved } });
    await app.ready();
    await app.sample();
    assert.equal(app.element('run-analysis').disabled, true);
    assert.equal(app.element('run-analysis').textContent, 'Allowance used up');
    assert.match(app.element('run-helper').textContent, /fully used or reserved/);
    await app.click('run-analysis');
    assert.equal(app.posts().length, 0);
  }
});

test('file bytes must fit the remaining allowance, and a job spending the last bytes still finishes', async () => {
  const app = page({ allowance: { ...initialAllowance(), remaining_bytes: 1_000_000, used_bytes: 299_000_000 } });
  await app.ready();
  await app.sample();
  assert.equal(app.element('run-analysis').disabled, true);
  assert.match(app.element('run-helper').textContent, /only 1 MB remains/);
  await app.click('run-analysis');
  assert.equal(app.posts().length, 0);
  app.choose(new File([new Uint8Array(1_000_000)], 'small.mp4', { type: 'video/mp4' }));
  assert.equal(app.element('run-analysis').disabled, false, 'an exact fit is allowed');
  await app.click('run-analysis');
  await app.ready();
  assert.equal(app.element('account-allowance').textContent, '0 MB left of 300 MB');
  assert.equal(app.element('analysis-status').textContent, 'Report ready');
  assert.equal(app.element('report-frame').srcdoc, reportHtml);
  assert.equal(app.element('run-analysis').disabled, true, 'only a new job is blocked');
});

test('individual daily and monthly caps prevent new uploads and show the account reset time', async () => {
  for (const period of ['daily', 'monthly']) {
    const admission = initialAdmission();
    admission.allowed = false;
    admission[period].used = admission[period].limit;
    admission[period].remaining = 0;
    const app = page({ admission });
    await app.ready();
    await app.sample();
    assert.equal(app.element('run-analysis').disabled, true);
    assert.equal(app.element('run-analysis').textContent, 'Your analysis limit reached');
    assert.match(app.element('run-helper').textContent, new RegExp('Your account.*' + period + ' limit.*resets'));
    assert.match(app.element('account-submissions-reset').textContent, new RegExp(period === 'monthly' ? 'Monthly count resets' : 'Daily count resets'));
    assert.doesNotMatch(app.element('backend-detail').textContent, /shared|across all accounts/i);
    assert.equal(app.element('account-allowance').textContent, '300 MB left of 300 MB');
    await app.click('run-analysis');
    assert.equal(app.posts().length, 0);
    app.admission(initialAdmission());
    await app.click('refresh-account');
    assert.equal(app.element('run-analysis').disabled, false);
  }
});

test('verified per-account daily counts are primary with compact monthly usage and a real meter', async () => {
  const admission = initialAdmission();
  admission.daily.used = 13;
  admission.daily.remaining = 2;
  admission.monthly.used = 33;
  admission.monthly.remaining = 17;
  const app = page({ admission });
  await app.ready();
  assert.equal(app.element('account-submissions').textContent, '2 of 15 analyses left today');
  assert.equal(app.element('account-submissions-detail').textContent, '13 used today · 17 of 50 left this month.');
  assert.equal(app.element('submission-meter').max, 15);
  assert.equal(app.element('submission-meter').value, 2);
  assert.equal(app.element('submission-meter').hidden, false);
  assert.match(app.element('account-submissions-reset').textContent, /Daily count resets /);
  assert.doesNotMatch(app.element('backend-detail').textContent, /shared|across all accounts/i);
  app.click('google-logout');
  assert.doesNotMatch(app.element('account-submissions').textContent, /2 of 15|17 of 50/);
  assert.equal(app.element('submission-meter').hidden, true);
  assert.equal(app.element('account-submissions-detail').textContent, '');
  assert.match(app.element('backend-detail').textContent, /Sign in to see your daily/);
});

test('the analyzer displays the verified server limit instead of hardcoding the new daily default during rollout', async () => {
  const admission = initialAdmission();
  admission.daily = { ...admission.daily, limit: 5, used: 1, remaining: 4 };
  const app = page({ admission });
  await app.ready();
  assert.equal(app.element('account-submissions').textContent, '4 of 5 analyses left today');
  assert.equal(app.element('submission-meter').max, 5);
  assert.doesNotMatch(app.element('account-submissions').textContent, /of 15/);
  app.admission(initialAdmission());
  await app.click('refresh-account');
  assert.equal(app.element('account-submissions').textContent, '15 of 15 analyses left today');
});

test('older service counters are never displayed as personal limits and a rollout to account limits releases the old gate', async () => {
  const legacy = initialAdmission();
  delete legacy.scope;
  delete legacy.policy_version;
  const app = page({ admission: legacy });
  await app.ready();
  await app.sample();
  assert.equal(app.element('run-analysis').disabled, false);
  assert.doesNotMatch(app.element('backend-detail').textContent, /15|50|Your account:|submissions left|across all accounts|shared/i);
  legacy.allowed = false;
  legacy.daily.used = 15;
  legacy.daily.remaining = 0;
  app.admission(legacy);
  await app.click('refresh-account');
  assert.equal(app.element('run-analysis').disabled, true);
  assert.equal(app.element('run-analysis').textContent, 'Analysis temporarily paused');
  assert.match(app.element('backend-detail').textContent, /New analyses are temporarily limited/);
  assert.equal(app.element('account-submissions').textContent, 'Daily count unavailable');
  assert.equal(app.element('submission-meter').hidden, true);
  assert.doesNotMatch(app.element('backend-detail').textContent, /Your account has reached|shared|across all accounts/i);
  await app.click('run-analysis');
  assert.equal(app.posts().length, 0);
  app.admission(initialAdmission());
  await app.click('refresh-account');
  assert.equal(app.element('run-analysis').disabled, false);
  assert.equal(app.element('account-submissions').textContent, '15 of 15 analyses left today');
  assert.match(app.element('account-submissions-detail').textContent, /50 of 50 left this month/);
});

test('unknown or incomplete admission scopes cannot be mistaken for personal counters', async () => {
  for (const changes of [
    { scope: 'global' }, { policy_version: 'account-v2' },
    { scope: 'account', policy_version: undefined }, { scope: undefined, policy_version: 'account-v1' }
  ]) {
    const app = page({ admission: { ...initialAdmission(), ...changes } });
    await app.ready();
    await app.sample();
    assert.equal(app.element('run-analysis').disabled, true, JSON.stringify(changes));
    assert.match(app.element('run-helper').textContent, /could not confirm/);
    assert.doesNotMatch(app.element('backend-detail').textContent, /Your account:|15 of 15|50 of 50/);
    assert.equal(app.element('account-submissions').textContent, 'Daily count unavailable');
    assert.equal(app.element('submission-meter').hidden, true);
    await app.click('run-analysis');
    assert.equal(app.posts().length, 0);
  }
});

test('a server account-limit denial needs fresh per-account availability before retrying', async () => {
  let denied = false;
  const legacy = initialAdmission();
  delete legacy.scope;
  delete legacy.policy_version;
  const app = page({ intercept: url => {
    if (url === apiBase + '/uploads/start') {
      denied = true;
      return json({ error: { code: 'account_analysis_limit_reached' } }, 429);
    }
    if (url === apiBase + '/account' && denied) return json({ allowance: initialAllowance(), admission: legacy });
    return undefined;
  } });
  await app.ready();
  await app.sample();
  await app.click('run-analysis');
  await app.ready();
  assert.equal(app.element('run-analysis').textContent, 'Your analysis limit reached');
  assert.match(app.element('upload-feedback').textContent, /Your account has reached its daily or monthly analysis limit/);
  assert.equal(app.element('run-analysis').disabled, true);
  await app.click('refresh-account');
  assert.equal(app.element('run-analysis').disabled, true, 'unscoped old counters cannot clear an individual denial');
  await app.click('run-analysis');
  assert.equal(app.posts().length, 1);
  denied = false;
  await app.click('refresh-account');
  assert.equal(app.element('run-analysis').disabled, false);
});

test('fresh preflight catches capacity consumed since selection before clearing an existing report', async () => {
  const app = page();
  await app.ready();
  await app.sample();
  app.element('report-frame').srcdoc = reportHtml;
  app.element('analysis-result').hidden = false;
  app.balance({ ...initialAllowance(), remaining_bytes: 0, used_bytes: 300_000_000 });
  await app.click('run-analysis');
  assert.equal(app.posts().length, 0);
  assert.equal(app.element('run-analysis').disabled, true);
  assert.equal(app.element('report-frame').srcdoc, reportHtml);
  assert.equal(app.element('analysis-result').hidden, false);
});

test('pending account refresh and malformed individual limits fail closed without losing local video selection', async () => {
  const account = deferred();
  let delay = false;
  const app = page({ intercept: url => delay && url === apiBase + '/account' ? account.promise : undefined });
  await app.ready();
  await app.sample();
  delay = true;
  const refreshing = app.click('refresh-account');
  assert.equal(app.element('run-analysis').disabled, true);
  await app.click('run-analysis');
  assert.equal(app.posts().length, 0);
  account.resolve(json({ allowance: initialAllowance(), admission: { ...initialAdmission(), allowed: 'true' } }));
  await refreshing;
  assert.equal(app.element('run-analysis').disabled, true);
  assert.match(app.element('run-helper').textContent, /could not confirm/);
  assert.equal(app.element('selected-file-name').textContent, sampleName);
  delay = false;
  await app.click('refresh-account');
  assert.equal(app.element('run-analysis').disabled, false);
});

test('a legacy service denial stays neutral and blocked until a fresh authoritative snapshot permits a new job', async () => {
  let legacy = true;
  const app = page({ intercept: url => {
    if (url === apiBase + '/account' && legacy) return json({}, 404);
    if (url === apiBase + '/uploads/start') return json({ error: { code: 'analysis_limit_reached' } }, 429);
    return undefined;
  } });
  await app.ready();
  await app.sample();
  await app.click('run-analysis');
  await app.ready();
  assert.equal(app.element('run-analysis').disabled, true);
  assert.equal(app.element('run-analysis').textContent, 'Analysis temporarily paused');
  assert.match(app.element('upload-feedback').textContent, /service.*temporarily limiting/);
  assert.doesNotMatch(app.element('upload-feedback').textContent, /Your account has reached|shared|across all accounts/i);
  await app.click('run-analysis');
  assert.equal(app.posts().length, 1, 'a direct repeated click cannot reserve another upload');
  legacy = false;
  await app.click('refresh-account');
  assert.equal(app.element('run-analysis').disabled, false);
});

test('account admission read failures stop a new upload without exposing service diagnostics', async () => {
  const app = page({ intercept: url => url === apiBase + '/account'
    ? json({ error: { code: 'analysis_limit_unavailable', message: 'PRIVATE DATABASE DETAILS' } }, 503) : undefined });
  await app.ready();
  await app.sample();
  assert.equal(app.element('run-analysis').disabled, true);
  await app.click('run-analysis');
  assert.equal(app.posts().length, 0);
  assert.doesNotMatch(app.element('run-helper').textContent, /PRIVATE DATABASE/);
});

test('a fresh balance after a server quota denial allows a smaller replacement video', async () => {
  const app = page({ intercept: url => {
    if (url !== apiBase + '/uploads/start') return undefined;
    app.balance({ ...initialAllowance(), remaining_bytes: 1_000_000, used_bytes: 299_000_000 });
    return json({ error: { code: 'free_quota_exhausted' } }, 403);
  } });
  await app.ready();
  await app.sample();
  await app.click('run-analysis');
  await app.ready();
  assert.equal(app.element('run-analysis').disabled, true);
  app.choose(new File([new Uint8Array(500_000)], 'smaller.mp4', { type: 'video/mp4' }));
  assert.equal(app.element('run-analysis').disabled, false);
  await app.click('refresh-account');
  assert.equal(app.element('run-analysis').disabled, false);
});

test('an already admitted job restores its report at zero allowance and full individual submission limits', async () => {
  const admission = initialAdmission();
  admission.allowed = false;
  admission.daily.used = admission.daily.limit;
  admission.daily.remaining = 0;
  const app = page({ storage: new Map([[activeJobKey, jobId]]), admission,
    allowance: { ...initialAllowance(), remaining_bytes: 0, used_bytes: 300_000_000 }, states: ['succeeded'] });
  await eventually(() => app.element('analysis-status').textContent === 'Report ready');
  await app.ready();
  assert.equal(app.element('report-frame').srcdoc, reportHtml);
  assert.equal(app.posts().length, 0);
  assert.equal(app.element('run-analysis').disabled, true);
});

test('an editable analysis name changes stored display metadata while preserving the exact uploaded video bytes', async () => {
  const app = page();
  await app.ready();
  const original = new File(['unchanged private footage'], 'rowing-test.mp4', { type: 'video/mp4' });
  app.choose(original);
  assert.equal(app.element('analysis-name').value, original.name);
  app.element('analysis-name').value = 'Morning practice — take 2';
  app.element('analysis-name').listeners.get('input')();
  assert.equal(app.element('selected-file-name').textContent, original.name);
  await app.click('run-analysis');
  const start = app.requests.find(item => item.url === apiBase + '/uploads/start');
  const body = JSON.parse(start.options.body);
  assert.equal(body.filename, 'Morning practice — take 2');
  assert.equal(body.size_bytes, original.size);
  assert.equal(body.content_type, original.type);
  const part = app.requests.find(item => item.options.method === 'PUT');
  assert.equal(await part.options.body.text(), await original.text());
  assert.equal(original.name, 'rowing-test.mp4');
  assert.ok(app.historyEvents.some(event => event[0] === 'submitted' && event[2] === body.filename));
});

test('a normalized duplicate on a later owner-history page prompts an inline rename before reserving bytes', async () => {
  const app = page({ intercept: url => {
    if (url === apiBase + '/analysis/jobs?limit=30') return json({ jobs: [], next_cursor: 'next-owner-page' });
    if (url === apiBase + '/analysis/jobs?limit=30&cursor=next-owner-page') return json({ jobs: [
      { job_id: 'a'.repeat(32), filename: ' ＲＯＷＩＮＧ-test.MP4 ', status: 'succeeded' }
    ], next_cursor: null });
  } });
  await app.ready();
  const original = new File(['retained local footage'], 'rowing-test.mp4', { type: 'video/mp4' });
  app.choose(original);
  await app.click('run-analysis');
  await app.ready();
  assert.equal(app.posts().length, 0, 'a name collision must not reserve bytes, upload, or submit');
  assert.match(app.element('analysis-name-feedback').textContent, /already exists.*Change the analysis name/);
  assert.equal(app.element('analysis-name').attributes.get('aria-invalid'), 'true');
  assert.equal(app.element('analysis-name').focused, true);
  assert.equal(app.element('analysis-name').disabled, false);
  assert.equal(app.element('local-preview').hidden, false);
  assert.equal(app.element('selected-file-name').textContent, original.name);
  assert.equal(app.element('run-analysis').disabled, true);
  assert.equal(app.element('account-allowance').textContent, '300 MB left of 300 MB');
  app.element('analysis-name').value = 'rowing-test-second-session.mp4';
  app.element('analysis-name').listeners.get('input')();
  assert.equal(app.element('analysis-name-feedback').hidden, true);
  assert.equal(app.element('run-analysis').disabled, false);
  await app.click('run-analysis');
  assert.equal(JSON.parse(app.requests.find(item => item.url === apiBase + '/uploads/start').options.body).filename,
    'rowing-test-second-session.mp4');
  assert.equal(app.element('analysis-result').hidden, false);
});

test('aborted uploads do not claim an analysis name and cannot force repeated rename attempts', async () => {
  const app = page({ intercept: url => url.startsWith(apiBase + '/analysis/jobs?')
    ? json({ jobs: [{ job_id: 'a'.repeat(32), filename: 'retry.mp4', status: 'aborted' }], next_cursor: null })
    : undefined });
  await app.ready();
  app.choose(new File(['retry footage'], 'retry.mp4', { type: 'video/mp4' }));
  await app.click('run-analysis');
  assert.ok(app.requests.some(item => item.url === apiBase + '/uploads/start'));
  assert.equal(app.element('analysis-result').hidden, false);
});

test('invalid analysis names are corrected on the website without replacing the selected video', async () => {
  const app = page();
  await app.ready();
  app.choose(new File(['local footage'], 'valid.mp4', { type: 'video/mp4' }));
  for (const value of ['', '   ', '..', 'a'.repeat(129), 'folder/rowing.mp4', 'name\u0000.mp4']) {
    app.element('analysis-name').value = value;
    app.element('analysis-name').listeners.get('input')();
    assert.equal(app.element('run-analysis').disabled, true, JSON.stringify(value));
    assert.equal(app.element('analysis-name').attributes.get('aria-invalid'), 'true');
    await app.click('run-analysis');
    assert.equal(app.posts().length, 0);
    assert.equal(app.element('local-preview').hidden, false);
  }
  app.element('analysis-name').value = 'Evening session';
  app.element('analysis-name').listeners.get('input')();
  assert.equal(app.element('run-analysis').disabled, false);
  app.click('clear-file');
  assert.equal(app.element('analysis-name').value, '');
  assert.equal(app.element('analysis-name-feedback').hidden, true);
});

test('the name check uses the page size accepted by the real owner-history API', async () => {
  const app = page();
  await app.ready();
  app.choose(new File(['local footage'], 'rowing.mp4', { type: 'video/mp4' }));
  await app.click('run-analysis');
  const history = app.requests.find(item => item.url.startsWith(apiBase + '/analysis/jobs?'));
  assert.ok(Number(new URL(history.url).searchParams.get('limit')) <= historyPageLimit);
  assert.ok(!app.feedbackMessages.some(message => /names could not be checked/.test(message)));
  assert.equal(app.element('analysis-result').hidden, false);
});

test('a history network failure remains advisory while the chosen name and original video are uploaded intact', async () => {
  const app = page({ intercept: url => url.startsWith(apiBase + '/analysis/jobs?')
    ? Promise.reject(new TypeError('Failed to fetch')) : undefined });
  await app.ready();
  const original = new File(['local footage'], 'rowing.mp4', { type: 'video/mp4' });
  app.choose(original);
  app.element('analysis-name').value = 'Morning crew';
  app.element('analysis-name').listeners.get('input')();
  await app.click('run-analysis');
  const start = app.requests.find(item => item.url === apiBase + '/uploads/start');
  assert.equal(JSON.parse(start.options.body).filename, 'Morning crew');
  assert.equal(await app.requests.find(item => item.options.method === 'PUT').options.body.text(), await original.text());
  assert.ok(app.feedbackMessages.some(message => /names could not be checked.*Continuing with your chosen name/.test(message)));
  assert.ok(!app.feedbackMessages.some(message => /already exists|duplicate|Change the analysis name/i.test(message)));
  assert.equal(app.element('analysis-name').value, 'Morning crew');
  assert.equal(app.element('analysis-name-feedback').hidden, true);
  assert.equal(app.element('local-preview').hidden, false);
  assert.equal(app.element('analysis-result').hidden, false);
});

test('a repeated history cursor stops the optional lookup without blocking an authorized upload', async () => {
  const app = page({ intercept: url => url.startsWith(apiBase + '/analysis/jobs?')
    ? json({ jobs: [], next_cursor: 'same-page' }) : undefined });
  await app.ready();
  app.choose(new File(['local footage'], 'rowing.mp4', { type: 'video/mp4' }));
  await app.click('run-analysis');
  assert.equal(app.requests.filter(item => item.url.startsWith(apiBase + '/analysis/jobs?')).length, 2);
  assert.equal(app.element('analysis-result').hidden, false);
  assert.ok(app.feedbackMessages.some(message => /names could not be checked/.test(message)));
});

test('unavailable or malformed history does not become an upload authorization requirement', async () => {
  for (const result of [json({}, 404), json({}, 503), json({ jobs: null }), json({ jobs: [], next_cursor: 1 })]) {
    const app = page({ intercept: url => url.startsWith(apiBase + '/analysis/jobs?') ? result : undefined });
    await app.ready();
    app.choose(new File(['local footage'], 'rowing.mp4', { type: 'video/mp4' }));
    await app.click('run-analysis');
    assert.equal(app.element('analysis-result').hidden, false);
    assert.equal(app.requests.filter(item => item.url === apiBase + '/uploads/start').length, 1);
  }
});

test('history authentication or access errors still stop before an upload is reserved', async () => {
  for (const status of [401, 403]) {
    const app = page({ intercept: url => url.startsWith(apiBase + '/analysis/jobs?')
      ? json({ error: { code: status === 401 ? 'unauthorized' : 'forbidden' } }, status) : undefined });
    await app.ready();
    app.choose(new File(['local footage'], 'rowing.mp4', { type: 'video/mp4' }));
    await app.click('run-analysis');
    assert.equal(app.posts().length, 0);
    assert.equal(app.element('analysis-name').value, 'rowing.mp4');
    assert.equal(app.element('local-preview').hidden, false);
    assert.ok(!app.feedbackMessages.some(message => /Continuing with your chosen name/.test(message)));
  }
});

test('a stalled history lookup is cancelled after its deadline and cannot indefinitely block an upload', async () => {
  const app = page({ intercept: url => url.startsWith(apiBase + '/analysis/jobs?') ? new Promise(() => {}) : undefined });
  await app.ready();
  app.choose(new File(['local footage'], 'rowing.mp4', { type: 'video/mp4' }));
  const analysis = app.click('run-analysis');
  await eventually(() => app.requests.some(item => item.url.startsWith(apiBase + '/analysis/jobs?')));
  const history = app.requests.find(item => item.url.startsWith(apiBase + '/analysis/jobs?'));
  app.expireTimeouts(4000);
  await analysis;
  assert.equal(history.options.signal.aborted, true);
  assert.equal(app.element('analysis-result').hidden, false);
  assert.equal(app.requests.filter(item => item.url === apiBase + '/uploads/start').length, 1);
});

test('cancelling or changing accounts during optional history lookup never uploads under a different owner', async () => {
  for (const action of ['cancel', 'signout', 'different-owner']) {
    const history = deferred();
    const app = page({ intercept: url => url.startsWith(apiBase + '/analysis/jobs?') ? history.promise : undefined });
    await app.ready();
    app.choose(new File(['local footage'], 'rowing.mp4', { type: 'video/mp4' }));
    const analysis = app.click('run-analysis');
    await eventually(() => app.requests.some(item => item.url.startsWith(apiBase + '/analysis/jobs?')));
    if (action === 'cancel') app.click('cancel-upload');
    else if (action === 'signout') app.storage.delete(authKey);
    else app.storage.set(authKey, JSON.stringify({ accessToken: 'different-owner', expiresAt: Date.now() + 600_000 }));
    history.resolve(json({ jobs: [], next_cursor: null }));
    await analysis;
    assert.equal(app.posts().length, 0, action);
    assert.equal(app.element('analysis-name').value, 'rowing.mp4');
    assert.equal(app.element('local-preview').hidden, false);
    assert.equal(app.element('analysis-name-feedback').hidden, true);
  }
});

test('a private-storage network failure preserves the name and local file without suggesting a duplicate', async () => {
  const app = page({ intercept: (_url, options) => options.method === 'PUT'
    ? Promise.reject(new TypeError('Failed to fetch')) : undefined });
  await app.ready();
  app.choose(new File(['local footage'], 'rowing.mp4', { type: 'video/mp4' }));
  app.element('analysis-name').value = 'My next session';
  app.element('analysis-name').listeners.get('input')();
  const run = app.click('run-analysis');
  // A persistent failure is retried with backoff before the upload is abandoned.
  await eventually(() => {
    for (const delay of [1000, 3000, 8000, 20000]) app.expireTimeouts(delay);
    return /interrupted/i.test(app.element('upload-feedback').textContent);
  }, 'The upload never gave up after its retries');
  await run;
  assert.equal(app.requests.filter(item => item.options.method === 'PUT').length, 5, 'one attempt plus four retries');
  assert.match(app.element('upload-feedback').textContent, /connection to private video storage was interrupted/i);
  assert.doesNotMatch(app.element('upload-feedback').textContent, /already exists|duplicate|rename/i);
  assert.equal(app.element('analysis-name').value, 'My next session');
  assert.equal(app.element('local-preview').hidden, false);
  assert.equal(app.element('analysis-name-feedback').hidden, true);
  assert.ok(app.requests.some(item => item.url === apiBase + '/uploads/abort'));
  assert.ok(!app.requests.some(item => item.url === apiBase + '/analysis/jobs' && item.options.method === 'POST'));
});


test('the sole demo action is independent from the authenticated personal upload controls', async () => {
  let starts = 0;
  const app = page({ signedIn: false, guestDemo: { available: () => true, busy: () => false,
    start: async () => { starts += 1; } } });
  await eventually(() => app.element('run-analysis').disabled);
  assert.equal(app.element('run-analysis').textContent, 'Start analysis');
  await app.click('run-analysis');
  assert.equal(starts, 0);
  app.choose(new File(['private video'], 'private.mp4', {type: 'video/mp4'}));
  assert.equal(app.element('run-analysis').disabled, true);
  await app.click('run-analysis');
  assert.equal(starts, 0, 'the personal upload action cannot call the guest path');
  assert.equal(app.posts().length, 0, 'personal upload requires sign-in');
});

test('a video accepted by extension uploads with its supported type even when the browser reports none', async () => {
  for (const [name, reported, expected] of [
    ['windows-clip.MOV', '', 'video/quicktime'],
    ['phone-clip.mp4', 'video/x-m4v', 'video/mp4'],
    ['screen.webm', '', 'video/webm'],
    ['normal.mov', 'video/quicktime', 'video/quicktime']
  ]) {
    const app = page();
    await app.ready();
    app.choose(new File(['private footage'], name, { type: reported }));
    await app.click('run-analysis');
    const start = app.requests.find(item => item.url === apiBase + '/uploads/start');
    assert.equal(JSON.parse(start.options.body).content_type, expected, name);
  }
});

// A shared session whose access token can rotate for the same account, as a
// routine refresh (expiry, window focus or another tab) does.
function rotatingSession() {
  let current = { accessToken: 'token-1', expiresAt: Date.now() + 600_000 };
  let rotate = () => {};
  return {
    session: { get: () => current, ensure: async () => current, invalidate() {},
      identity: auth => auth ? 'https://issuer.example.test/owner-1' : '' },
    bind(app) { rotate = () => {
      current = { accessToken: 'token-' + (Number(current.accessToken.split('-')[1]) + 1), expiresAt: Date.now() + 600_000 };
      app.events.get('strokesense:auth-changed')?.({ detail: { reason: 'refresh' } });
    }; },
    rotate: () => rotate()
  };
}

for (const [moment, matches] of [
  ['during the account check', url => url === apiBase + '/account'],
  ['during the analysis-name check', url => url.startsWith(apiBase + '/analysis/jobs?')]
]) {
  test('a routine token refresh ' + moment + ' still starts the upload for the same account', async () => {
    const auth = rotatingSession();
    let armed = false;
    const app = page({ session: auth.session, intercept: url => {
      if (armed && matches(url)) { armed = false; auth.rotate(); }
    } });
    auth.bind(app);
    await app.ready();
    app.choose(new File(['private footage'], 'rowing.mp4', { type: 'video/mp4' }));
    armed = true;
    await app.click('run-analysis');
    assert.equal(armed, false, 'the token rotated mid-flow');
    assert.ok(app.requests.some(item => item.url === apiBase + '/uploads/start'), 'the upload started');
    assert.doesNotMatch(app.element('upload-feedback').textContent, /sign-in changed/i);
  });
}
