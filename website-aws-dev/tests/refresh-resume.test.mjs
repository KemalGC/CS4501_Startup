import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { test } from 'node:test';
import { runInNewContext } from 'node:vm';

const source = readFileSync(new URL('../assets/aws-client.js', import.meta.url), 'utf8');
const jobId = 'b'.repeat(32);
const apiBase = 'https://example.execute-api.us-east-1.amazonaws.com';
const reportUrl = 'https://private-bucket.s3.us-east-1.amazonaws.com/reports/test/report.json?X-Amz-Signature=test';
const authKey = 'strokesense-aws-dev-auth';
const jobKey = 'strokesense-aws-dev-active-job';
const response = (body, status = 200) => ({ ok: status >= 200 && status < 300, status,
  json: async () => body, headers: { get() { return null; } } });
const account = () => ({ allowance: { policy_version: 'weekly-v1', limit_bytes: 300_000_000,
  remaining_bytes: 300_000_000, reserved_bytes: 0, used_bytes: 0,
  period_seconds: 604800, period_start: null, period_end: null },
  admission: { policy_version: 'account-v1', scope: 'account', allowed: true,
    daily: { limit: 15, used: 1, remaining: 14, resets_at: Math.floor(Date.now() / 1000) + 86400 },
    monthly: { limit: 50, used: 1, remaining: 49, resets_at: Math.floor(Date.now() / 1000) + 2_592_000 } } });
const saved = () => new Map([[authKey, JSON.stringify({ accessToken: 'owner-access-token', expiresAt: Date.now() + 600_000 })], [jobKey, jobId]]);
const deferred = () => { let resolve; const promise = new Promise(yes => { resolve = yes; }); return { promise, resolve }; };

function loadPage(storage, { tier = 'free', reportTier = tier, schema = 'strokesense-' + reportTier + '-report-v1',
  intercept = () => undefined, session = null } = {}) {
  const elements = new Map();
  const handlers = new Map();
  const requests = [];
  const events = new Map();
  const timers = new Map();
  let timerId = 0;
  let renderCount = 0;
  class Element {
    constructor(id) {
      this.id = id;
      this.hidden = true;
      this.disabled = false;
      this.textContent = '';
      this.dataset = {};
      this.checked = id === 'tier-free';
      this.clickCount = 0;
      this.attributes = new Map();
      this.classList = { toggle() {}, add() {}, remove() {} };
    }
    addEventListener(name, callback) { handlers.set(`${this.id}:${name}`, callback); }
    removeAttribute(name) { this.attributes.delete(name); }
    setAttribute(name, value) { this.attributes.set(name, String(value)); }
    click() { this.clickCount += 1; }
  }
  const element = id => {
    if (!elements.has(id)) elements.set(id, new Element(id));
    return elements.get(id);
  };
  const fetch = async (url, options = {}) => {
    requests.push({ url, method: options.method || 'GET', body: options.body, headers: options.headers });
    const replacement = intercept(url, options);
    if (replacement !== undefined) return replacement;
    if (url === `${apiBase}/account`) return response(account());
    if (url === `${apiBase}/analysis/jobs/${jobId}`) return response({ job_id: jobId, status: 'succeeded', tier, filename: 'Morning crew.mp4', size_bytes: 23_700_000 });
    if (url === `${apiBase}/reports/${jobId}`) return response({ download_url: reportUrl });
    if (url === `${apiBase}/reports/${jobId}/artifacts`) return response({ job_id: jobId, rowers: {} });
    if (url === reportUrl) return response({
      schema_version: schema,
      tier: reportTier,
      job_id: jobId,
      report_html: '<html><body>Restored coaching report</body></html>'
    });
    throw Error(`Unexpected request: ${url}`);
  };
  class SafeURL extends URL {}
  SafeURL.createObjectURL = () => 'blob:restored-report';
  SafeURL.revokeObjectURL = () => {};
  runInNewContext(source, {
    window: {
      STROKESENSE_AWS_CONFIG: {
        apiBaseUrl: apiBase,
        cognitoDomain: 'https://example.auth.us-east-1.amazoncognito.com',
        cognitoClientId: 'test-client', cpuAnalysisEnabled: true, deepAnalysisEnabled: false
      },
      location: { origin: 'https://strokesense-aws-dev.vercel.app', search: '', hash: '' },
      addEventListener(name, callback) { events.set(name, callback); },
      ...(session ? { StrokeSenseSession: session } : {}),
      StrokeSenseMediaViewer: {
        clear() {},
        render() { renderCount += 1; }
      }
    },
    document: { getElementById: element, querySelectorAll: () => [] },
    sessionStorage: {
      getItem: key => storage.get(key) || null,
      setItem: (key, value) => storage.set(key, value),
      removeItem: key => storage.delete(key)
    },
    URL: SafeURL, URLSearchParams, Blob, fetch, AbortController, Date, Promise,
    setTimeout(callback) { timers.set(++timerId, callback); return timerId; },
    clearTimeout(id) { timers.delete(id); }
  });
  return {
    elements, handlers, requests, events,
    nextPoll() { const next = timers.entries().next().value; if (next) { timers.delete(next[0]); next[1](); } },
    get renderCount() { return renderCount; },
    async settle() { await new Promise(resolve => setImmediate(resolve)); }
  };
}

test('a completed private job restores on every refresh without resubmitting or redownloading', async () => {
  const storage = new Map([
    [authKey, JSON.stringify({ accessToken: 'owner-access-token', expiresAt: Date.now() + 600_000 })],
    [jobKey, jobId]
  ]);

  for (let refresh = 0; refresh < 2; refresh += 1) {
    const page = loadPage(storage);
    await page.settle();
    assert.equal(storage.get(jobKey), jobId, 'restoring a successful report must not forget the job');
    assert.equal(page.elements.get('analysis-result').hidden, false);
    assert.equal(page.elements.get('report-preview').hidden, false);
    assert.match(page.elements.get('report-frame').srcdoc, /Restored coaching report/);
    assert.equal(page.elements.get('download-report').clickCount, 0,
      'refresh must not trigger another automatic download');
    assert.equal(page.renderCount, 1, 'saved media must be rehydrated through owner-scoped routes');
    assert.ok(page.requests.every(request => request.method === 'GET'));
    const reportRequests = page.requests.filter(request => request.url !== `${apiBase}/account`);
    assert.equal(reportRequests.length, 4, 'balance refreshes must not cause duplicate report or job requests');
    assert.equal(reportRequests[0].url, `${apiBase}/analysis/jobs/${jobId}`);
  }

  const signedInPage = loadPage(storage);
  await signedInPage.settle();
  signedInPage.handlers.get('google-logout:click')();
  assert.equal(storage.has(jobKey), false, 'signing out must clear the saved job ID');
  assert.equal(storage.has(authKey), false, 'signing out must clear account tokens');
  assert.equal(signedInPage.elements.get('analysis-result').hidden, true);
});

test('a paid CPU report restores through owner routes without enabling paid submission', async () => {
  const storage = new Map([
    [authKey, JSON.stringify({ accessToken: 'owner-access-token', expiresAt: Date.now() + 600_000 })],
    [jobKey, jobId]
  ]);
  const page = loadPage(storage, { tier: 'paid' });
  await page.settle();
  assert.equal(page.elements.get('report-preview').hidden, false);
  assert.match(page.elements.get('report-frame').srcdoc, /Restored coaching report/);
  assert.equal(page.renderCount, 1);
  assert.ok(page.requests.every(request => request.method === 'GET'));
  assert.equal(page.elements.get('download-report').clickCount, 0);
});

test('mismatched or unknown report tiers and schemas do not render HTML', async () => {
  for (const options of [
    { tier: 'paid', reportTier: 'free' },
    { tier: 'free', reportTier: 'paid' },
    { tier: 'paid', schema: 'strokesense-free-report-v1' },
    { tier: 'other' }
  ]) {
    const storage = new Map([
      [authKey, JSON.stringify({ accessToken: 'owner-access-token', expiresAt: Date.now() + 600_000 })],
      [jobKey, jobId]
    ]);
    const page = loadPage(storage, options);
    await page.settle();
    assert.equal(page.elements.get('report-preview').hidden, true, JSON.stringify(options));
    assert.ok(page.requests.every(request => request.method === 'GET'));
  }
});

test('queued and running jobs restore their authorized filename without restoring a File or repeating upload', async () => {
  let status = 'runnable';
  const storage = saved();
  const page = loadPage(storage, { intercept: url => url === `${apiBase}/analysis/jobs/${jobId}`
    ? response({ job_id: jobId, status, filename: 'Evening eight.mp4', size_bytes: 23_700_000 }) : undefined });
  await page.settle();
  assert.equal(page.elements.get('current-analysis').hidden, false);
  assert.equal(page.elements.get('current-analysis-heading').textContent, 'Currently analyzing');
  assert.equal(page.elements.get('current-analysis-name').textContent, 'Evening eight.mp4');
  assert.equal(page.elements.get('current-analysis-meta').textContent, '23.7 MB');
  assert.equal(page.elements.get('current-analysis-status').textContent, 'Queued');
  assert.equal(page.elements.get('sample-preview').hidden, false, 'the fixed demo preview remains available alongside restored private jobs');
  assert.equal(page.elements.get('upload-heading').textContent, 'Your current video');
  assert.equal(page.elements.get('local-preview').src, undefined, 'a reloaded browser cannot recreate private local video bytes');
  status = 'running';
  page.nextPoll();
  await page.settle();
  assert.equal(page.elements.get('current-analysis-status').textContent, 'Analyzing');
  assert.ok(page.requests.every(request => request.method === 'GET'));
  assert.equal(storage.get(jobKey), jobId);
});

test('an unfinished multipart upload restores as interrupted and only an explicit discard releases it', async () => {
  const storage = saved();
  const page = loadPage(storage, { intercept: (url, options) => {
    if (url === `${apiBase}/analysis/jobs/${jobId}`) return response({ job_id: jobId, status: 'uploading', filename: 'Unfinished.mp4' });
    if (url === `${apiBase}/uploads/abort`) return response({ video_id: jobId, status: 'aborted' });
  } });
  await page.settle();
  assert.equal(page.elements.get('current-analysis-heading').textContent, 'Upload interrupted');
  assert.equal(page.elements.get('current-analysis-continue').hidden, true);
  assert.equal(page.elements.get('current-analysis-discard').hidden, false);
  assert.equal(page.elements.get('current-analysis-discard').disabled, false);
  assert.equal(page.elements.get('sample-preview').hidden, false, 'the fixed demo preview remains available alongside restored private jobs');
  assert.ok(page.requests.every(request => request.method === 'GET'));
  await page.handlers.get('current-analysis-discard:click')();
  assert.equal(storage.has(jobKey), false);
  assert.equal(page.elements.get('current-analysis').hidden, true);
  assert.equal(page.elements.get('current-analysis-name').textContent, '');
  assert.equal(page.requests.filter(request => request.method === 'POST').length, 1);
  assert.equal(page.requests.find(request => request.method === 'POST').url, `${apiBase}/uploads/abort`);
});

test('an already-uploaded video is never auto-submitted and explicit continuation accepts reserved bytes with zero remaining', async () => {
  let status = 'uploaded';
  const balance = account();
  balance.allowance.remaining_bytes = 0;
  balance.allowance.reserved_bytes = 300_000_000;
  const page = loadPage(saved(), { intercept: (url, options) => {
    if (url === `${apiBase}/account`) return response(balance);
    if (url === `${apiBase}/analysis/jobs/${jobId}`) return response({ job_id: jobId, status, filename: 'Already uploaded.mp4' });
    if (url === `${apiBase}/analysis/jobs` && options.method === 'POST') {
      status = 'succeeded';
      return response({ job_id: jobId });
    }
  } });
  await page.settle();
  assert.equal(page.elements.get('current-analysis-status').textContent, 'Ready to analyze');
  assert.equal(page.elements.get('current-analysis-continue').disabled, false);
  assert.ok(page.requests.every(request => request.method === 'GET'));
  const before = page.requests.filter(request => request.url === `${apiBase}/account`).length;
  await page.handlers.get('current-analysis-continue:click')();
  assert.ok(page.requests.filter(request => request.url === `${apiBase}/account`).length > before,
    'explicit continuation rechecks current submission limits');
  const posts = page.requests.filter(request => request.method === 'POST');
  assert.equal(posts.length, 1);
  assert.equal(posts[0].url, `${apiBase}/analysis/jobs`);
  assert.deepEqual(JSON.parse(posts[0].body), { video_id: jobId });
  assert.equal(page.elements.get('report-preview').hidden, false);
  assert.equal(page.elements.get('download-report').clickCount, 0);
});

test('explicit uploaded continuation refuses newly exhausted or malformed daily/monthly account data', async () => {
  for (const mode of ['daily', 'monthly', 'malformed']) {
    let balance = account();
    const page = loadPage(saved(), { intercept: url => {
      if (url === `${apiBase}/account`) return response(balance);
      if (url === `${apiBase}/analysis/jobs/${jobId}`) return response({ job_id: jobId, status: 'uploaded', filename: 'Reserved.mp4' });
    } });
    await page.settle();
    assert.equal(page.elements.get('current-analysis-continue').disabled, false);
    if (mode === 'malformed') balance = { allowance: balance.allowance, admission: {} };
    else {
      balance.admission[mode].used = balance.admission[mode].limit;
      balance.admission[mode].remaining = 0;
      balance.admission.allowed = false;
    }
    await page.handlers.get('current-analysis-continue:click')();
    assert.ok(page.requests.every(request => request.method === 'GET'), mode);
    assert.equal(page.elements.get('current-analysis-continue').disabled, true, mode);
    assert.match(page.elements.get('upload-feedback').textContent, /limit|verify/, mode);
  }
});

test('a rejected Premium continuation retains the owned upload for status or discard', async () => {
  const storage = saved();
  const page = loadPage(storage, { intercept: (url, options) => {
    if (url === `${apiBase}/analysis/jobs/${jobId}`) return response({ job_id: jobId, status: 'uploaded', filename: 'Private preview.mp4' });
    if (url === `${apiBase}/analysis/jobs` && options.method === 'POST') return response({ error: { code: 'premium_preview_forbidden' } }, 403);
  } });
  await page.settle();
  await page.handlers.get('current-analysis-continue:click')();
  assert.equal(storage.get(jobKey), jobId);
  assert.equal(page.elements.get('current-analysis').hidden, false);
  assert.equal(page.elements.get('current-analysis-name').textContent, 'Private preview.mp4');
  assert.equal(page.elements.get('current-analysis-discard').hidden, false);
  assert.equal(page.requests.filter(request => request.method === 'POST').length, 1);
});

test('an uploaded video shows when it will be removed and an expired one is not blamed on account limits', async () => {
  let status = 'uploaded';
  const expires = Math.floor(Date.now() / 1000) + 1800;
  const storage = saved();
  const page = loadPage(storage, { intercept: url => {
    if (url === `${apiBase}/analysis/jobs/${jobId}`) {
      return response({ job_id: jobId, status, filename: 'Waiting.mp4', upload_expires_at: expires });
    }
  } });
  await page.settle();
  assert.match(page.elements.get('current-analysis-detail').textContent, /Start it by .+ removed/);
  status = 'aborted';
  await page.handlers.get('current-analysis-continue:click')();
  assert.ok(page.requests.every(request => request.method === 'GET'), 'an expired upload is never submitted');
  const message = page.elements.get('upload-feedback').textContent;
  assert.match(message, /expired before its analysis started/);
  assert.doesNotMatch(message, /daily|monthly|allowance/);
  assert.equal(storage.has(jobKey), false);
});

test('a transient status failure retains the same saved ID while inaccessible jobs are forgotten', async () => {
  for (const status of [503, 403, 404, 410]) {
    const storage = saved();
    const page = loadPage(storage, { intercept: url => url === `${apiBase}/analysis/jobs/${jobId}`
      ? response({ error: { code: status === 503 ? 'service_unavailable' : 'not_found' } }, status) : undefined });
    await page.settle();
    assert.equal(storage.has(jobKey), status === 503);
    assert.equal(page.elements.get('current-analysis').hidden, status !== 503);
    assert.ok(page.requests.every(request => request.method === 'GET'));
  }
});

test('sign-out and a different account suppress private current-job data and late status responses', async () => {
  for (const differentOwner of [false, true]) {
    const pending = deferred();
    const storage = saved();
    const page = loadPage(storage, { intercept: url => url === `${apiBase}/analysis/jobs/${jobId}` ? pending.promise : undefined });
    await page.settle();
    assert.equal(page.elements.get('current-analysis-name').textContent, 'Your rowing video', 'no filename is restored from storage');
    if (differentOwner) storage.set(authKey, JSON.stringify({ accessToken: 'another-owner', expiresAt: Date.now() + 600_000 }));
    else storage.delete(authKey);
    page.events.get('strokesense:auth-changed')({ detail: { reason: differentOwner ? 'signin' : 'signout' } });
    pending.resolve(response({ job_id: jobId, status: 'succeeded', filename: 'PRIVATE old owner.mp4' }));
    await page.settle();
    assert.equal(page.elements.get('current-analysis').hidden, true);
    assert.equal(page.elements.get('current-analysis-name').textContent, '');
    assert.equal(page.elements.get('analysis-result').hidden, true);
    assert.equal(storage.has(jobKey), false);
    assert.equal(page.requests.filter(request => request.url.includes('/reports/')).length, 0);
  }
});

test('a same-owner token refresh retains current metadata and continues GET-only polling', async () => {
  const storage = saved();
  let auth = { accessToken: 'owner-access-token', subject: 'owner-sub', expiresAt: Date.now() + 600_000 };
  const session = { get: () => auth, ensure: async () => auth, identity: value => value?.subject || '' };
  const page = loadPage(storage, { session, intercept: url => url === `${apiBase}/analysis/jobs/${jobId}`
    ? response({ job_id: jobId, status: 'running', filename: 'Same owner.mp4' }) : undefined });
  await page.settle();
  auth = { ...auth, accessToken: 'refreshed-owner-token' };
  page.events.get('strokesense:auth-changed')({ detail: { reason: 'refresh' } });
  page.nextPoll();
  await page.settle();
  assert.equal(page.elements.get('current-analysis-name').textContent, 'Same owner.mp4');
  assert.equal(page.elements.get('current-analysis').hidden, false);
  assert.equal(storage.get(jobKey), jobId);
  assert.ok(page.requests.every(request => request.method === 'GET'));
  assert.equal(page.requests.at(-1).headers.Authorization, 'Bearer refreshed-owner-token');
});
