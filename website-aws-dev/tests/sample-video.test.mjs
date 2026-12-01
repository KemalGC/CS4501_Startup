import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { runInNewContext } from 'node:vm';
import { test } from 'node:test';

const source = readFileSync(new URL('../assets/sample-video.js', import.meta.url), 'utf8');
const page = readFileSync(new URL('../demos/index.html', import.meta.url), 'utf8');
const config = JSON.parse(readFileSync(new URL('../vercel.json', import.meta.url), 'utf8'));
const SAMPLE_BYTES = 7_773_815;
const SAMPLE_HASH = '05f0e673576a0ceb1f37eb83ca4a31ab9a0645f3535dc8432f0b56cb4a74186b';
const SAMPLE_PATH = '/sample-media/rowing-20s.mp4';

class Element {
  constructor() {
    this.listeners = new Map();
    this.dataset = {};
    this.textContent = '';
    this.disabled = false;
    this.hidden = false;
    this.paused = false;
  }
  addEventListener(event, callback) { this.listeners.set(event, callback); }
  click() { this.listeners.get('click')?.(); }
  pause() { this.paused = true; }
}

function deferred() {
  let resolve;
  const promise = new Promise(done => { resolve = done; });
  return { promise, resolve };
}

function response({ size = SAMPLE_BYTES, declared = String(SAMPLE_BYTES), type = 'video/mp4', status = 200 } = {}) {
  let delivered = false;
  const body = {
    cancelled: false,
    getReader() {
      return {
        async read() {
          if (delivered) return { done: true };
          delivered = true;
          return { done: false, value: new Uint8Array(size) };
        },
        async cancel() { body.cancelled = true; },
        releaseLock() {}
      };
    }
  };
  return {
    ok: status >= 200 && status < 300, status, body,
    headers: { get(name) { return name === 'Content-Length' ? declared : name === 'Content-Type' ? type : null; } }
  };
}

function harness({ fetchResult, hash = SAMPLE_HASH, busy = false } = {}) {
  const elements = new Map(['use-sample-video', 'cancel-sample-video', 'sample-video-status', 'sample-video-player']
    .map(id => [id, new Element()]));
  elements.get('cancel-sample-video').hidden = true;
  const requests = [];
  const selected = [];
  const digestCalls = [];
  const state = { revision: 0, busy };
  const timers = new Map();
  const events = new Map();
  let nextTimer = 0;
  const window = {
    addEventListener: (name, callback) => events.set(name, callback),
    StrokeSenseSampleSelection: {
      revision: () => state.revision,
      canSelect: () => !state.busy,
      select(file, revision) {
        if (state.busy || state.revision !== revision) return false;
        selected.push(file);
        state.revision += 1;
        return true;
      }
    },
    crypto: { subtle: { async digest(algorithm, bytes) {
      digestCalls.push({ algorithm, length: bytes.byteLength });
      return Uint8Array.from(hash.match(/../g), value => Number.parseInt(value, 16)).buffer;
    } } }
  };
  runInNewContext(source, {
    window,
    document: { getElementById: id => elements.get(id) },
    fetch: async (url, options) => {
      requests.push({ url, options });
      return await (typeof fetchResult === 'function' ? fetchResult() : fetchResult || response());
    },
    File: class {
      constructor(parts, name, options) {
        this.name = name;
        this.type = options.type;
        this.size = parts.reduce((total, bytes) => total + bytes.byteLength, 0);
      }
    },
    Uint8Array, AbortController,
    setTimeout: (callback, delay) => { const id = ++nextTimer; timers.set(id, { callback, delay }); return id; },
    clearTimeout: id => timers.delete(id)
  });
  return {
    elements, requests, selected, digestCalls, state, events,
    status: () => elements.get('sample-video-status').textContent,
    async settle() { await new Promise(resolve => setImmediate(resolve)); },
    timeout() { for (const { callback } of [...timers.values()]) callback(); }
  };
}

test('one public demo action previews without preloading or asking for an account', () => {
  assert.doesNotMatch(page, /id="use-sample-video"|id="cancel-sample-video"|Use this sample/);
  assert.match(page, /id="sample-video-player"[^>]*controls[^>]*playsinline[^>]*preload="none"/);
  assert.match(page, /Try your own free demo analysis without signing in/);
  assert.equal((page.match(/id="run-free-demo"/g) || []).length, 1);
  assert.match(page, /id="run-free-demo"[^>]*>Try the demo video<\/button>/);
  assert.doesNotMatch(page, /300 MB/);
  assert.match(page, /20 seconds/);
  assert.match(page, /poster="\/sample-media\/rowing-20s-poster\.jpg"/);
  assert.match(page, /\/assets\/guest-demo\.js/);
  assert.doesNotMatch(page, /\/assets\/sample-video\.js/);
  assert.equal((config.rewrites || []).some(item => item.source.startsWith('/sample-media/')), false,
    'the sample is a local static asset, never a proxy to another analysis service');
  assert.equal(readFileSync(new URL('../sample-media/rowing-20s.mp4', import.meta.url)).length, SAMPLE_BYTES);
});

test('sample selection downloads only on request, verifies bytes, and never submits an analysis', async () => {
  const ui = harness();
  assert.equal(ui.requests.length, 0);
  ui.elements.get('use-sample-video').click();
  await ui.settle();
  assert.equal(ui.requests.length, 1);
  assert.equal(ui.requests[0].url, SAMPLE_PATH);
  assert.equal(ui.requests[0].options.method, 'GET');
  assert.equal(ui.requests[0].options.credentials, 'same-origin');
  assert.equal(ui.requests[0].options.mode, 'same-origin');
  assert.equal(ui.requests[0].options.headers, undefined, 'the static sample never receives an app bearer token');
  assert.equal(ui.requests[0].options.redirect, 'error');
  assert.deepEqual(ui.digestCalls, [{ algorithm: 'SHA-256', length: SAMPLE_BYTES }]);
  assert.equal(ui.selected.length, 1);
  assert.equal(ui.selected[0].name, 'strokesense-rowing-20s.mp4');
  assert.equal(ui.selected[0].size, SAMPLE_BYTES);
  assert.equal(ui.selected[0].type, 'video/mp4');
  assert.match(ui.status(), /sample selected/);
  assert.equal(ui.elements.get('use-sample-video').disabled, false);
  assert.equal(ui.elements.get('sample-video-player').paused, true);
});

test('an active analysis blocks sample download before any request', async () => {
  const ui = harness({ busy: true });
  ui.elements.get('use-sample-video').click();
  await ui.settle();
  assert.equal(ui.requests.length, 0);
  assert.equal(ui.selected.length, 0);
  assert.match(ui.status(), /current analysis/);
});

test('actual oversized or truncated bodies are refused even with a plausible declared length', async () => {
  for (const size of [SAMPLE_BYTES + 1, SAMPLE_BYTES - 1]) {
    const data = response({ size });
    const ui = harness({ fetchResult: data });
    ui.elements.get('use-sample-video').click();
    await ui.settle();
    assert.equal(ui.selected.length, 0);
    assert.equal(ui.digestCalls.length, 0);
    assert.equal(data.body.cancelled, true);
    assert.match(ui.status(), /could not be verified/);
  }
});

test('a changed hash never replaces the currently selected video', async () => {
  const ui = harness({ hash: '0'.repeat(64) });
  ui.elements.get('use-sample-video').click();
  await ui.settle();
  assert.equal(ui.selected.length, 0);
  assert.equal(ui.digestCalls.length, 1);
  assert.match(ui.status(), /could not be verified/);
});

test('cancelling a sample prevents a late response from selecting it', async () => {
  const request = deferred();
  const ui = harness({ fetchResult: request.promise });
  ui.elements.get('use-sample-video').click();
  ui.elements.get('cancel-sample-video').click();
  request.resolve(response());
  await ui.settle();
  assert.equal(ui.requests[0].options.signal.aborted, true);
  assert.equal(ui.selected.length, 0);
  assert.match(ui.status(), /download cancelled/);
  assert.equal(ui.elements.get('use-sample-video').disabled, false);
});

test('choosing another video while downloading keeps the newer selection', async () => {
  const request = deferred();
  const ui = harness({ fetchResult: request.promise });
  ui.elements.get('use-sample-video').click();
  ui.state.revision += 1;
  request.resolve(response());
  await ui.settle();
  assert.equal(ui.selected.length, 0);
  assert.match(ui.status(), /current choice was kept/);
});

test('timeout, media errors, and partial HTTP responses do not select a sample', async () => {
  for (const data of [response({ type: 'text/html' }), response({ status: 206 }), response({ declared: '999999999' })]) {
    const ui = harness({ fetchResult: data });
    ui.elements.get('use-sample-video').click();
    await ui.settle();
    assert.equal(ui.selected.length, 0);
    assert.equal(ui.requests[0].options.signal.aborted, true);
  }
  const request = deferred();
  const ui = harness({ fetchResult: request.promise });
  ui.elements.get('use-sample-video').click();
  ui.timeout();
  request.resolve(response());
  await ui.settle();
  assert.equal(ui.selected.length, 0);
  assert.match(ui.status(), /took too long/);
});

test('page exit cancels preparation without replacing a file or starting a job', async () => {
  const request = deferred();
  const ui = harness({ fetchResult: request.promise });
  ui.elements.get('use-sample-video').click();
  ui.events.get('pagehide')();
  request.resolve(response());
  await ui.settle();
  assert.equal(ui.requests[0].options.signal.aborted, true);
  assert.equal(ui.selected.length, 0);
  assert.equal(ui.elements.get('sample-video-player').paused, true);
});
