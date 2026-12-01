import assert from 'node:assert/strict';
import fs from 'node:fs';
import test from 'node:test';
import vm from 'node:vm';
import { webcrypto } from 'node:crypto';

const source = fs.readFileSync(new URL('../assets/guest-demo.js', import.meta.url), 'utf8');
const vercel = JSON.parse(fs.readFileSync(new URL('../vercel.json', import.meta.url), 'utf8'));
const apiBase = 'https://jzk7fbck01.execute-api.us-east-1.amazonaws.com';
test('only the fixed public sample is proxied, with the canonical trailing slash', () => {
  assert.deepEqual(vercel.rewrites, [{source: '/guest-sample/', destination: apiBase + '/public/sample'}]);
  assert.equal(vercel.trailingSlash, true);
});
test('guest sample posts only to the fixed public endpoint without credentials and renders its verified report', async () => {
  const ids = new Map();
  const element = () => ({hidden: false, disabled: false, textContent: '', listeners: {},
    addEventListener(name, callback) { this.listeners[name] = callback; },
    pause() {}, load() {}, removeAttribute(key) { delete this[key]; }, scrollIntoView() {}});
  const document = {getElementById(id) { if (!ids.has(id)) ids.set(id, element()); return ids.get(id); }, dispatchEvent() {}};
  const storage = new Map();
  const window = {STROKESENSE_AWS_CONFIG: {apiBaseUrl: apiBase, cpuAnalysisEnabled: true}, addEventListener() {},
    crypto: webcrypto, sessionStorage: {getItem: k => storage.get(k), setItem: (k, v) => storage.set(k, v), removeItem: k => storage.delete(k)}};
  const calls = [];
  const job = 'a'.repeat(32);
  const signed = 'https://sample.s3.us-east-1.amazonaws.com/report.json?test=1';
  const video = 'https://sample.s3.us-east-1.amazonaws.com/annotated.mp4?test=1';
  const fetch = async (url, options) => {
    calls.push({url, options});
    const data = url === signed ? {job_id: job, schema_version: 'strokesense-free-report-v1', report_html: '<p>Sample report</p>'}
      : options.method === 'GET' ? {sample: 'rowing-20s-v1', mode: 'per-visitor-v1', status: 'ready'}
        : {sample: 'rowing-20s-v1', mode: 'per-visitor-v1', job_id: job, status: 'succeeded', report_url: signed, video_url: video};
    return {ok:true, headers:{get:()=>null}, json:async()=>data};
  };
  vm.runInNewContext(source, {window, document, fetch, URL, AbortController, Event, setTimeout, clearTimeout});
  assert.equal(window.StrokeSenseGuestDemo.available(), true);
  assert.equal(ids.get('run-free-demo').textContent, 'Try the demo video');
  await ids.get('run-free-demo').listeners.click();
  assert.equal(calls.length, 3);
  assert.equal(calls[0].url, '/guest-sample/');
  assert.equal(calls[0].options.mode, 'same-origin');
  assert.equal(calls[0].options.method, 'GET');
  assert.equal(calls[1].options.method, 'POST');
  assert.equal(calls[0].options.credentials, 'omit');
  const firstToken = calls[0].options.headers['X-StrokeSense-Demo-Token'];
  assert.match(firstToken, /^[0-9a-f]{64}$/);
  assert.equal(calls[1].options.headers['X-StrokeSense-Demo-Token'], firstToken);
  assert.equal(calls[2].options.headers, undefined);
  assert.equal(calls[0].options.body, undefined);
  assert.equal(ids.get('guest-demo-frame').srcdoc, '<p>Sample report</p>');
  assert.equal(ids.get('guest-demo-video').src, video);
  assert.equal(ids.get('guest-demo-output').hidden, false);
  assert.equal(window.StrokeSenseGuestDemo.busy(), false);
  assert.equal(storage.size, 0);
  await ids.get('run-free-demo').listeners.click();
  assert.equal(calls.length, 6);
  assert.notEqual(calls[3].options.headers['X-StrokeSense-Demo-Token'], firstToken);
});

test('network and upstream errors show actionable text and never upload personal files', async () => {
  const ids = new Map();
  const document = {getElementById(id) {
    if (!ids.has(id)) ids.set(id, {hidden: true, disabled: false, textContent: '',
      addEventListener() {}, pause() {}, load() {}, removeAttribute(key) { delete this[key]; }});
    return ids.get(id);
  }, dispatchEvent() {}};
  const storage = new Map();
  const window = {STROKESENSE_AWS_CONFIG: {apiBaseUrl: apiBase, cpuAnalysisEnabled: true}, addEventListener() {},
    crypto: webcrypto, sessionStorage: {getItem: k => storage.get(k), setItem: (k, v) => storage.set(k, v), removeItem: k => storage.delete(k)}};
  let mode = 'network';
  const calls = [];
  const fetch = async (url, options) => {
    calls.push({url, options});
    if (mode === 'network') throw new TypeError('Failed to fetch');
    return {ok: false, status: 503};
  };
  vm.runInNewContext(source, {window, document, fetch, URL, AbortController, Event, setTimeout, clearTimeout});
  await window.StrokeSenseGuestDemo.start();
  assert.match(ids.get('guest-demo-status').textContent, /Could not reach the free demo service/);
  assert.equal(ids.get('run-free-demo').disabled, false);
  mode = 'server';
  await window.StrokeSenseGuestDemo.start();
  assert.match(ids.get('guest-demo-status').textContent, /HTTP 503/);
  assert.equal(calls.length, 2);
  assert.ok(calls.every(x => x.url === '/guest-sample/' && x.options.body === undefined && x.options.credentials === 'omit'));
  assert.equal(calls[0].options.headers['X-StrokeSense-Demo-Token'], calls[1].options.headers['X-StrokeSense-Demo-Token']);
  assert.equal(storage.size, 1);
});
