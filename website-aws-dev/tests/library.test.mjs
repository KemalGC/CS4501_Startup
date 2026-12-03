import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { test } from 'node:test';
import { runInNewContext } from 'node:vm';

const source = readFileSync(new URL('../assets/library.js', import.meta.url), 'utf8');
const JOB_A = '8d323d41ed3a4ffcaee778201670098e';
const JOB_B = '87ffb753de784010900883b013649be1';
const MEDIA_ORIGIN = 'https://strokesense-aws-dev-851226124502-us-east-1.s3.us-east-1.amazonaws.com';
const signedVideo = (signature = 'private') => MEDIA_ORIGIN + '/reports/free/example/annotated.mp4' +
  '?X-Amz-Algorithm=AWS4-HMAC-SHA256&X-Amz-Credential=test-key%2F20261129%2Fus-east-1%2Fs3%2Faws4_request' +
  '&X-Amz-Date=20261129T120000Z&X-Amz-Expires=900&X-Amz-SignedHeaders=host&X-Amz-Signature=' + signature;
// Produced by the SDK offline with deliberately fake credentials, not a live access link.
const LEGACY_VIDEO_URL = 'https://strokesense-aws-dev-851226124502-us-east-1.s3.amazonaws.com/reports/free/bbbbbbbbbbbbbbbbbbbbbbbb/aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa/annotated.mp4?AWSAccessKeyId=test-key-not-real&Signature=lAWvGpery3bRNCreT4hSZ%2FYDnlg%3D&x-amz-security-token=test-token-not-real&Expires=1795915853';

class FakeElement {
  constructor(tagName = 'div') {
    this.tagName = tagName;
    this.children = [];
    this.dataset = {};
    this.hidden = false;
    this.disabled = false;
    this.listeners = new Map();
    this._text = '';
    this.src = '';
    this.href = '';
    this.currentSrc = '';
    this.currentTime = 0;
    this.duration = NaN;
  }
  set textContent(text) {
    this._text = String(text);
    this.children = [];
  }
  get textContent() { return this._text + this.children.map(child => child.textContent).join(''); }
  appendChild(child) { this.children.push(child); return child; }
  replaceChildren(...children) { this._text = ''; this.children = [...children]; }
  addEventListener(name, handler) { this.listeners.set(name, handler); }
  click() { if (!this.disabled) this.listeners.get('click')?.(); }
  fire(name) { this.listeners.get(name)?.({ target: this }); }
  removeAttribute(name) {
    if (name === 'src') this.src = '';
    if (name === 'href') this.href = '';
  }
  pause() { this.paused = true; }
  load() { this.currentTime = 0; this.currentSrc = this.src; }
  set innerHTML(_value) { throw Error('History must render untrusted fields as text, never HTML.'); }
}

function makePage({ authenticated = true, responses = [], search = '', confirmDelete = true } = {}) {
  const elements = new Map();
  const storage = new Map();
  const requests = [];
  const windowListeners = new Map();
  const timers = new Map();
  let nextTimer = 1;
  const ids = ['library-account', 'library-sign-in', 'library-refresh',
    'library-notice', 'library-list', 'library-more', 'library-video-panel',
    'library-video-player', 'library-video-title', 'library-video-notice',
    'library-close-video', 'library-refresh-video', 'library-video-link'];
  for (const id of ids) elements.set(id, new FakeElement());
  elements.get('library-more').hidden = true;
  elements.get('library-sign-in').hidden = true;
  elements.get('library-refresh').hidden = true;
  elements.get('library-list').hidden = true;
  elements.get('library-video-panel').hidden = true;
  if (authenticated) storage.set('strokesense-aws-dev-auth', JSON.stringify({
    accessToken: 'private-access-token', idToken: '', expiresAt: Date.now() + 3_600_000
  }));

  runInNewContext(source, {
    window: { STROKESENSE_AWS_CONFIG: { apiBaseUrl: 'https://example.execute-api.us-east-1.amazonaws.com' },
      location: { search }, confirm: () => confirmDelete,
      addEventListener: (name, callback) => windowListeners.set(name, callback) },
    document: {
      getElementById: id => elements.get(id),
      createElement: name => new FakeElement(name)
    },
    sessionStorage: {
      getItem: key => storage.get(key) ?? null,
      setItem: (key, value) => storage.set(key, value),
      removeItem: key => storage.delete(key)
    },
    fetch: async (url, options) => {
      requests.push({ url, options });
      const next = responses.shift();
      if (!next) throw Error('Unexpected additional network request');
      const response = typeof next === 'function' ? await next(url, options) : next;
      if (response.error) throw response.error;
      return { status: response.status || 200, ok: (response.status || 200) < 400,
        json: async () => response.payload };
    },
    URL, URLSearchParams, AbortController,
    setTimeout: (fn, delay) => { const id = nextTimer++; timers.set(id, { fn, delay }); return id; },
    clearTimeout: id => timers.delete(id), atob
  });
  return {
    elements, storage, requests,
    signOut() {
      storage.delete('strokesense-aws-dev-auth');
      windowListeners.get('strokesense:auth-changed')?.({ detail: { signedIn: false, reason: 'signout' } });
    },
    fireTimers(ms) {
      for (const [id, timer] of [...timers]) {
        if (timer.delay > ms) continue;
        timers.delete(id);
        timer.fn();
      }
    },
    async settle() { await new Promise(resolve => setImmediate(resolve)); }
  };
}

function walk(element) {
  return [element, ...element.children.flatMap(walk)];
}

test('signed-out history is private and does not contact the API', async () => {
  const page = makePage({ authenticated: false });
  await page.settle();
  assert.equal(page.requests.length, 0);
  assert.equal(page.elements.get('library-list').hidden, true);
  assert.equal(page.elements.get('library-sign-in').hidden, false);
  assert.match(page.elements.get('library-notice').textContent, /Sign in with Google/);
});

test('header sign-out clears history immediately and ignores a late private history response', async () => {
  let finish;
  const page = makePage({ responses: [() => new Promise(resolve => { finish = resolve; })] });
  page.signOut();
  assert.equal(page.elements.get('library-list').hidden, true);
  assert.equal(page.elements.get('library-sign-in').hidden, false);
  finish({ payload: { jobs: [{ job_id: JOB_A, status: 'succeeded', filename: 'private-rowing.mp4' }] } });
  await page.settle();
  assert.equal(page.elements.get('library-list').children.length, 0);
  assert.equal(page.elements.get('library-list').hidden, true);
  assert.equal(page.elements.get('library-sign-in').hidden, false);
});

test('history sends Cognito access token and safely renders filename as text', async () => {
  const page = makePage({ responses: [{ payload: { jobs: [{
    job_id: JOB_A, status: 'succeeded', filename: '<img src=x onerror=alert(1)>.mp4',
    report_available: true, duration_seconds: 12.8, created_at: 1795046400,
    completed_at: 1795046700, analysis_wall_ms: 170_000,
    report_expires_at: 1795305600
  }], next_cursor: null } }] });
  await page.settle();
  assert.equal(page.requests.length, 1);
  const request = page.requests[0];
  assert.equal(new URL(request.url).pathname, '/analysis/jobs');
  assert.equal(new URL(request.url).searchParams.get('limit'), '20');
  assert.equal(new URL(request.url).searchParams.has('user_id'), false);
  assert.equal(request.options.headers.Authorization, 'Bearer private-access-token');
  assert.equal(request.options.credentials, 'omit');
  const card = page.elements.get('library-list').children[0];
  const nodes = walk(card);
  assert.equal(nodes.find(item => item.tagName === 'h3').textContent, '<img src=x onerror=alert(1)>.mp4');
  assert.equal(nodes.find(item => item.tagName === 'a').href, '/demos/?job=' + JOB_A);
  assert.match(card.textContent, /Clip length12\.8|Clip length13 sec/);
  assert.equal(page.elements.get('library-list').hidden, false);
});

test('opaque pagination uses cursor unchanged and avoids duplicate jobs', async () => {
  const cursor = 'Y3Vyc29yLXVudHJ1c3RlZD8vK3wv';
  const page = makePage({ responses: [
    { payload: { jobs: [{ job_id: JOB_A, status: 'running' }], next_cursor: cursor } },
    { payload: { jobs: [{ job_id: JOB_A, status: 'running' }, { job_id: JOB_B,
      status: 'failed' }], next_cursor: null } }
  ] });
  await page.settle();
  assert.equal(page.elements.get('library-more').hidden, false);
  page.elements.get('library-more').click();
  await page.settle();
  assert.equal(new URL(page.requests[1].url).searchParams.get('cursor'), cursor);
  assert.equal(page.elements.get('library-list').children.length, 2);
  assert.equal(page.elements.get('library-more').hidden, true);
});

test('missing history endpoint gives a rollout message without retrying', async () => {
  const page = makePage({ responses: [{ status: 404 }] });
  await page.settle();
  assert.match(page.elements.get('library-notice').textContent, /being rolled out/);
  assert.equal(page.requests.length, 1);
  assert.equal(page.elements.get('library-more').hidden, true);
});

test('expired sign-in receives 401 and stops exposing previous history', async () => {
  const page = makePage({ responses: [{ status: 401 }] });
  await page.settle();
  assert.equal(page.elements.get('library-list').hidden, true);
  assert.equal(page.elements.get('library-sign-in').hidden, false);
  assert.equal(page.storage.has('strokesense-aws-dev-auth'), false);
});

test('owner can revoke staff review consent, with no optimistic state change', async () => {
  const page = makePage({ responses: [
    { payload: { jobs: [{ job_id: JOB_A, filename: 'practice.mp4',
      status: 'succeeded', report_available: true, allow_admin_review: true }], next_cursor: null } },
    { status: 200, payload: { allow_admin_review: false } }
  ] });
  await page.settle();
  const card = page.elements.get('library-list').children[0];
  const button = walk(card).find(item => item.tagName === 'button' && item.textContent === 'Revoke staff access');
  assert.equal(button.textContent, 'Revoke staff access');
  assert.equal(button.hidden, false);
  button.click();
  await page.settle();
  assert.equal(page.requests.length, 2);
  assert.equal(new URL(page.requests[1].url).pathname, '/analysis/jobs/' + JOB_A + '/review');
  assert.equal(page.requests[1].options.method, 'POST');
  assert.equal(page.requests[1].options.headers.Authorization, 'Bearer private-access-token');
  assert.deepEqual(JSON.parse(page.requests[1].options.body), { allow_admin_review: false });
  assert.equal(button.hidden, true);
  assert.match(card.textContent, /Staff review access revoked/);
});

test('owner can watch annotated video with private temporary same-bucket S3 link', async () => {
  const url = signedVideo();
  const page = makePage({ responses: [
    { payload: { jobs: [{ job_id: JOB_A, filename: 'practice.mp4', status: 'succeeded',
      report_available: true }], next_cursor: null } },
    { payload: { job_id: JOB_A, video_url: url, expires_in: 50 } }
  ] });
  await page.settle();
  const buttons = walk(page.elements.get('library-list').children[0]);
  buttons.find(item => item.tagName === 'button' && item.textContent === 'Watch annotated video').click();
  await page.settle();
  assert.equal(new URL(page.requests[1].url).pathname, '/reports/' + JOB_A + '/artifacts');
  assert.equal(page.requests[1].options.headers.Authorization, 'Bearer private-access-token');
  assert.equal(page.elements.get('library-video-player').src, url);
  assert.equal(page.elements.get('library-video-link').href, url);
  assert.equal(page.elements.get('library-video-link').hidden, false);
  assert.equal(page.elements.get('library-video-panel').hidden, false);
  assert.doesNotMatch(page.elements.get('library-video-notice').textContent, /X-Amz-Signature/);
  page.elements.get('library-close-video').click();
  assert.equal(page.elements.get('library-video-player').src, '');
  assert.equal(page.elements.get('library-video-link').href, '');
  assert.equal(page.elements.get('library-video-link').hidden, true);
});

test('owner video deep link opens a freshly signed URL and expires the open link', async () => {
  const url = signedVideo('fresh');
  const page = makePage({ search: '?video=' + JOB_A, responses: [
    { payload: { jobs: [{ job_id: JOB_A, filename: 'practice.mp4', status: 'succeeded',
      report_available: true }], next_cursor: null } },
    { payload: { job_id: JOB_A, video_url: url, expires_in: 300 } }
  ] });
  await page.settle();
  assert.equal(page.requests.length, 2);
  assert.equal(page.elements.get('library-video-link').href, url);
  assert.match(page.elements.get('library-video-notice').textContent, /300 seconds/);
  page.fireTimers(300_000);
  assert.equal(page.elements.get('library-video-link').href, '');
  assert.equal(page.elements.get('library-video-link').hidden, true);
  assert.match(page.elements.get('library-video-notice').textContent, /expired/);
  page.elements.get('library-video-player').fire('error');
  assert.match(page.elements.get('library-video-notice').textContent, /expired.*Refresh video access/);
  assert.equal(page.elements.get('library-video-panel').hidden, false);
  assert.equal(page.elements.get('library-refresh-video').disabled, false);
});

test('legacy SDK presigned annotated video is accepted without exposing its credentials', async () => {
  const page = makePage({ search: '?video=' + JOB_A, responses: [
    { payload: { jobs: [{ job_id: JOB_A, status: 'succeeded', report_available: true }], next_cursor: null } },
    { payload: { job_id: JOB_A, video_url: LEGACY_VIDEO_URL, expires_in: 900 } }
  ] });
  await page.settle();
  assert.equal(page.elements.get('library-video-player').src, LEGACY_VIDEO_URL);
  assert.equal(page.elements.get('library-video-link').href, LEGACY_VIDEO_URL);
  assert.doesNotMatch(page.elements.get('library-video-notice').textContent, /AWSAccessKeyId|Signature|test-token/);
  assert.equal(page.requests.length, 2);
});

test('incomplete signatures and unapproved destinations never reach the video player', async () => {
  const missing = (url, name) => {
    const value = new URL(url);
    value.searchParams.delete(name);
    return value.toString();
  };
  const invalid = [
    ...['X-Amz-Credential', 'X-Amz-Date', 'X-Amz-Expires', 'X-Amz-SignedHeaders', 'X-Amz-Signature']
      .map(name => missing(signedVideo(), name)),
    ...['AWSAccessKeyId', 'Signature', 'Expires'].map(name => missing(LEGACY_VIDEO_URL, name)),
    signedVideo().replace('AWS4-HMAC-SHA256', 'unsupported'),
    signedVideo().replace('X-Amz-Expires=900', 'X-Amz-Expires=0'),
    LEGACY_VIDEO_URL.replace('Expires=1795915853', 'Expires=not-a-time'),
    signedVideo().replace(MEDIA_ORIGIN, 'https://other-bucket.s3.us-east-1.amazonaws.com'),
    LEGACY_VIDEO_URL.replace('https://', 'http://'),
    signedVideo().replace('https://', 'https://user:password@'),
    signedVideo() + '#fragment',
    signedVideo().replace('/annotated.mp4', '/original.mp4')
  ];
  for (const video_url of invalid) {
    const page = makePage({ search: '?video=' + JOB_A, responses: [
      { payload: { jobs: [{ job_id: JOB_A, status: 'succeeded', report_available: true }], next_cursor: null } },
      { payload: { job_id: JOB_A, video_url, expires_in: 60 } }
    ] });
    await page.settle();
    assert.equal(page.elements.get('library-video-player').src, '');
    assert.equal(page.elements.get('library-video-link').href, '');
    assert.equal(page.requests.length, 2);
  }
});

test('temporary artifact API failure retains the current job and visible refresh action', async () => {
  const page = makePage({ search: '?video=' + JOB_A, responses: [
    { payload: { jobs: [{ job_id: JOB_A, status: 'succeeded', report_available: true }], next_cursor: null } },
    { status: 503 },
    { payload: { job_id: JOB_A, video_url: signedVideo('recovered'), expires_in: 900 } }
  ] });
  await page.settle();
  assert.equal(page.elements.get('library-video-panel').hidden, false);
  assert.equal(page.elements.get('library-refresh-video').disabled, false);
  assert.match(page.elements.get('library-video-notice').textContent, /Refresh video access/);
  page.elements.get('library-refresh-video').click();
  await page.settle();
  assert.equal(page.requests.length, 3);
  assert.equal(new URL(page.requests[2].url).pathname, '/reports/' + JOB_A + '/artifacts');
  assert.equal(page.elements.get('library-video-player').src, signedVideo('recovered'));
});

test('playback failure can refresh access and restore the current position after metadata loads', async () => {
  const page = makePage({ search: '?video=' + JOB_A, responses: [
    { payload: { jobs: [{ job_id: JOB_A, status: 'succeeded', report_available: true }], next_cursor: null } },
    { payload: { job_id: JOB_A, video_url: signedVideo('first'), expires_in: 900 } },
    { payload: { job_id: JOB_A, video_url: signedVideo('renewed'), expires_in: 900 } }
  ] });
  await page.settle();
  const player = page.elements.get('library-video-player');
  player.duration = 12.8;
  player.fire('loadedmetadata');
  player.currentTime = 9.5;
  player.fire('error');
  assert.match(page.elements.get('library-video-notice').textContent, /Playback failed.*Refresh video access/);
  assert.equal(page.elements.get('library-video-panel').hidden, false);
  page.elements.get('library-refresh-video').click();
  await page.settle();
  assert.equal(player.src, signedVideo('renewed'));
  assert.equal(player.currentTime, 0);
  player.fire('loadedmetadata');
  assert.equal(player.currentTime, 9.5);
  assert.equal(page.requests.length, 3);
});

test('authorization and mismatched-job failures clear media and prevent refresh of stale access', async () => {
  for (const failure of [{ status: 401 }, { status: 403 }, { status: 404 }, { status: 410 },
    { payload: { job_id: JOB_B, video_url: signedVideo(), expires_in: 900 } }]) {
    const page = makePage({ search: '?video=' + JOB_A, responses: [
      { payload: { jobs: [{ job_id: JOB_A, status: 'succeeded', report_available: true }], next_cursor: null } },
      failure
    ] });
    await page.settle();
    assert.equal(page.elements.get('library-video-panel').hidden, true);
    assert.equal(page.elements.get('library-video-player').src, '');
    page.elements.get('library-refresh-video').click();
    await page.settle();
    assert.equal(page.requests.length, 2);
    if (failure.status === 401) assert.equal(page.storage.has('strokesense-aws-dev-auth'), false);
  }
});

test('closing an in-flight video request aborts it and stale completion cannot replace a new job', async () => {
  let resolveOld;
  const page = makePage({ responses: [
    { payload: { jobs: [JOB_A, JOB_B].map(job_id => ({ job_id, status: 'succeeded', report_available: true })), next_cursor: null } },
    () => new Promise(resolve => { resolveOld = resolve; }),
    { payload: { job_id: JOB_B, video_url: signedVideo('new-job'), expires_in: 900 } }
  ] });
  await page.settle();
  const [first, second] = page.elements.get('library-list').children;
  const watch = card => walk(card).find(item => item.tagName === 'button' && item.textContent === 'Watch annotated video');
  watch(first).click();
  await page.settle();
  page.elements.get('library-close-video').click();
  assert.equal(page.requests[1].options.signal.aborted, true);
  watch(second).click();
  await page.settle();
  resolveOld({ payload: { job_id: JOB_A, video_url: signedVideo('stale-job'), expires_in: 900 } });
  await page.settle();
  assert.equal(page.elements.get('library-video-player').src, signedVideo('new-job'));
  assert.equal(page.elements.get('library-video-panel').hidden, false);
  assert.equal(page.elements.get('library-refresh-video').disabled, false);
  assert.equal(page.requests.length, 3);
});

test('missing annotated artifact never falls back to raw footage', async () => {
  const page = makePage({ responses: [
    { payload: { jobs: [{ job_id: JOB_A, status: 'succeeded', report_available: true }], next_cursor: null } },
    { payload: { job_id: JOB_A, video_url: null } }
  ] });
  await page.settle();
  walk(page.elements.get('library-list').children[0])
    .find(item => item.tagName === 'button' && item.textContent === 'Watch annotated video').click();
  await page.settle();
  assert.equal(page.elements.get('library-video-player').src, '');
  assert.match(page.elements.get('library-notice').textContent, /No annotated video was saved/);
});

test('history route is included in build and navigation', () => {
  const build = readFileSync(new URL('../build.mjs', import.meta.url), 'utf8');
  const homepage = readFileSync(new URL('../index.html', import.meta.url), 'utf8');
  const history = readFileSync(new URL('../library/index.html', import.meta.url), 'utf8');
  assert.match(build, /'library'/);
  assert.match(homepage, /href="\/library\/"/);
  assert.match(history, /name="robots" content="noindex, nofollow"/);
  assert.match(history, /referrerpolicy="no-referrer"/);
  assert.match(history, /id="library-video-link"/);
  assert.doesNotMatch(source, /\.innerHTML\s*=/);
});


test('owner deletes a completed analysis with confirmation, and the library refreshes', async () => {
  const page = makePage({ responses: [
    { payload: { jobs: [{
      job_id: JOB_A, status: 'succeeded', filename: 'morning-eight.mp4',
      report_available: true, created_at: 1795046400,
      allow_admin_review: true
    }], next_cursor: null } },
    { status: 200, payload: { job_id: JOB_A, status: 'deleted' } },
    { payload: { jobs: [], next_cursor: null } }
  ] });
  await page.settle();
  const card = page.elements.get('library-list').children[0];
  const action = walk(card).find(item => item.tagName === 'button' && item.textContent === 'Delete analysis');
  assert.ok(action, 'completed videos should offer a Delete analysis button');
  action.click();
  await page.settle();
  await page.settle();
  assert.equal(page.requests.length, 3);
  assert.equal(new URL(page.requests[1].url).pathname, '/analysis/jobs/' + JOB_A + '/delete');
  assert.equal(page.requests[1].options.method, 'POST');
  assert.equal(page.requests[1].options.headers.Authorization, 'Bearer private-access-token');
  assert.equal(page.requests[1].options.credentials, 'omit');
  assert.equal(page.elements.get('library-list').hidden, true);
  assert.match(page.elements.get('library-notice').textContent, /Analysis deleted/);
});

test('cancelled confirmation and in-progress videos never send a delete request', async () => {
  const cancelled = makePage({ confirmDelete: false, responses: [
    { payload: { jobs: [{
      job_id: JOB_A, status: 'succeeded', filename: 'not-deleted.mp4',
      report_available: true
    }], next_cursor: null } }
  ] });
  await cancelled.settle();
  const action = walk(cancelled.elements.get('library-list').children[0])
    .find(item => item.tagName === 'button' && item.textContent === 'Delete analysis');
  action.click();
  await cancelled.settle();
  assert.equal(cancelled.requests.length, 1);
  const running = makePage({ responses: [
    { payload: { jobs: [{ job_id: JOB_A, status: 'running' }], next_cursor: null } }
  ] });
  await running.settle();
  assert.equal(walk(running.elements.get('library-list').children[0])
    .some(item => item.textContent === 'Delete analysis'), false);
});

test('queued S3 cleanup is reported accurately and the item disappears', async () => {
  const page = makePage({ responses: [
    { payload: { jobs: [{ job_id: JOB_A, status: 'failed' }], next_cursor: null } },
    { status: 202, payload: { job_id: JOB_A, status: 'deleting' } },
    { payload: { jobs: [], next_cursor: null } }
  ] });
  await page.settle();
  walk(page.elements.get('library-list').children[0])
    .find(item => item.tagName === 'button' && item.textContent === 'Delete analysis').click();
  await page.settle();
  await page.settle();
  assert.equal(page.requests.length, 3);
  assert.match(page.elements.get('library-notice').textContent, /media files are being deleted/);
});

test('unstarted uploads can be continued and expired uploads say why there is no report', async () => {
  const page = makePage({ responses: [{ payload: { jobs: [
    { job_id: JOB_A, status: 'uploaded', filename: 'waiting.mp4' },
    { job_id: JOB_B, status: 'aborted', filename: 'expired.mp4' }
  ], next_cursor: null } }] });
  await page.settle();
  const [waiting, expired] = page.elements.get('library-list').children;
  const link = walk(waiting).find(item => item.tagName === 'a');
  assert.equal(link.textContent, 'Continue analysis');
  assert.equal(link.href, '/demos/?job=' + JOB_A);
  assert.equal(walk(expired).filter(item => item.tagName === 'a').length, 0);
  assert.match(expired.textContent, /cancelled or expired before analysis/);
});

test('unfinished owner upload can be cancelled and permanently deleted from history', async () => {
  const page = makePage({ responses: [
    { payload: { jobs: [{ job_id: JOB_A, status: 'uploading', filename: 'stuck.mp4', video_available: false },
      { job_id: JOB_B, status: 'succeeded', filename: 'keep.mp4' }] } },
    { payload: { video_id: JOB_A, status: 'aborted' } },
    { payload: { job_id: JOB_A, status: 'deleted' } },
    { payload: { jobs: [{ job_id: JOB_B, status: 'succeeded', filename: 'keep.mp4' }] } }
  ] });
  await page.settle();
  const card = page.elements.get('library-list').children[0];
  assert.doesNotMatch(card.textContent, /Original video no longer available/);
  walk(card).find(item => item.tagName === 'button' && item.textContent === 'Delete analysis').click();
  await page.settle();
  assert.equal(page.requests.length, 4);
  assert.equal(new URL(page.requests[1].url).pathname, '/uploads/abort');
  assert.equal(page.requests[1].options.headers.Authorization, 'Bearer private-access-token');
  assert.equal(JSON.parse(page.requests[1].options.body).video_id, JOB_A);
  assert.equal(new URL(page.requests[2].url).pathname, '/analysis/jobs/' + JOB_A + '/delete');
  assert.equal(page.elements.get('library-list').children.length, 1);
  assert.match(page.elements.get('library-list').textContent, /keep.mp4/);
});

test('upload cancellation racing with submission does not delete an active job', async () => {
  const page = makePage({ responses: [
    { payload: { jobs: [{ job_id: JOB_A, status: 'uploaded' }] } },
    { status: 409 },
    { payload: { jobs: [{ job_id: JOB_A, status: 'running' }] } }
  ] });
  await page.settle();
  walk(page.elements.get('library-list').children[0])
    .find(item => item.tagName === 'button' && item.textContent === 'Delete analysis').click();
  await page.settle();
  assert.equal(page.requests.length, 3);
  assert.equal(page.requests.some(r => new URL(r.url).pathname.endsWith('/delete')), false);
  assert.match(page.elements.get('library-notice').textContent, /No deletion was performed/);
});

test('account switch during upload cancellation prevents subsequent deletion', async () => {
  let finish;
  const page = makePage({ responses: [
    { payload: { jobs: [{ job_id: JOB_A, status: 'uploading' }] } },
    () => new Promise(resolve => { finish = resolve; })
  ] });
  await page.settle();
  walk(page.elements.get('library-list').children[0])
    .find(item => item.tagName === 'button' && item.textContent === 'Delete analysis').click();
  await page.settle();
  page.signOut();
  finish({ payload: { video_id: JOB_A, status: 'aborted' } });
  await page.settle();
  assert.equal(page.requests.length, 2);
  assert.equal(page.elements.get('library-list').hidden, true);
});

test('history reconciles submitted records with terminal Batch state before rendering', async () => {
  const page = makePage({ responses: [
    { payload: { jobs: [{ job_id: JOB_A, status: 'submitted' }] } },
    { payload: { job_id: JOB_A, status: 'failed' } }
  ] });
  await page.settle();
  assert.equal(new URL(page.requests[1].url).pathname, '/analysis/jobs/' + JOB_A);
  assert.equal(page.requests[1].options.method, 'GET');
  const card = page.elements.get('library-list').children[0];
  assert.match(card.textContent, /Analysis failed/);
  assert.ok(walk(card).find(item => item.tagName === 'button' && item.textContent === 'Delete analysis'));
});

test('status refresh errors retain the active record rather than falsely declaring it deletable', async () => {
  const page = makePage({ responses: [
    { payload: { jobs: [{ job_id: JOB_A, status: 'submitted' }] } },
    { status: 503 }
  ] });
  await page.settle();
  const card = page.elements.get('library-list').children[0];
  assert.match(card.textContent, /In progress/);
  assert.equal(walk(card).some(item => item.textContent === 'Delete analysis'), false);
});
