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
  const blobs = new Map();
  const revoked = [];
  let sequence = 0;
  class LocalURL extends URL {
    static createObjectURL(blob) { const url = 'blob:report-' + (++sequence); blobs.set(url, blob); return url; }
    static revokeObjectURL(url) { revoked.push(url); blobs.delete(url); }
  }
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
  vm.runInNewContext(source, {window, document, fetch, URL: LocalURL, Blob, AbortController, Event, setTimeout, clearTimeout});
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
  const link = ids.get('guest-demo-download');
  const firstUrl = link.href;
  assert.match(firstUrl, /^blob:/);
  assert.equal(link.download, 'strokesense-technique-report-' + job + '.html');
  assert.equal(link.hidden, false);
  assert.equal(blobs.get(firstUrl).type, 'text/html;charset=utf-8');
  assert.equal(await blobs.get(firstUrl).text(), '<p>Sample report</p>');
  assert.equal(ids.get('guest-demo-video').src, video);
  assert.equal(ids.get('guest-demo-output').hidden, false);
  assert.equal(window.StrokeSenseGuestDemo.busy(), false);
  assert.equal(storage.get('strokesense.guest-demo.completed.v1'), firstToken);
  assert.equal(storage.has('strokesense.guest-demo.pending.v1'), false);
  await ids.get('run-free-demo').listeners.click();
  assert.equal(calls.length, 6);
  assert.notEqual(calls[3].options.headers['X-StrokeSense-Demo-Token'], firstToken);
  assert.deepEqual(revoked, [firstUrl]);
  assert.equal(blobs.size, 1);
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


test('a completed guest job with invalid report data never exposes JSON and retries the same job', async () => {
  const ids = new Map();
  const document = {getElementById(id) {
    if (!ids.has(id)) ids.set(id, {hidden: false, disabled: false, textContent: '',
      addEventListener() {}, pause() {}, load() {}, removeAttribute(key) { delete this[key]; }});
    return ids.get(id);
  }, dispatchEvent() {}};
  const storage = new Map();
  const window = {STROKESENSE_AWS_CONFIG: {apiBaseUrl: apiBase, cpuAnalysisEnabled: true}, addEventListener() {},
    crypto: webcrypto, sessionStorage: {getItem: k => storage.get(k), setItem: (k, v) => storage.set(k, v), removeItem: k => storage.delete(k)}};
  const job = 'b'.repeat(32);
  const signed = 'https://sample.s3.us-east-1.amazonaws.com/report.json?test=1';
  let submitted = false;
  let reportValid = false;
  const calls = [];
  const fetch = async (url, options) => {
    calls.push({url, options});
    let data;
    if (url === signed) {
      data = {job_id: reportValid ? job : 'c'.repeat(32), schema_version: 'strokesense-free-report-v1',
        report_html: '<html><body>Actual technique report</body></html>'};
    } else {
      if (options.method === 'POST') submitted = true;
      data = {sample: 'rowing-20s-v1', mode: 'per-visitor-v1',
        status: submitted ? 'succeeded' : 'ready', job_id: job, report_url: signed};
    }
    return {ok:true, headers:{get:()=>null}, json:async()=>data};
  };
  class LocalURL extends URL {
    static createObjectURL(blob) { assert.equal(blob.type, 'text/html;charset=utf-8'); return 'blob:verified-html'; }
    static revokeObjectURL() {}
  }
  vm.runInNewContext(source, {window, document, fetch, URL: LocalURL, Blob, AbortController, Event, setTimeout, clearTimeout});
  await window.StrokeSenseGuestDemo.start();
  assert.equal(ids.get('guest-demo-download').href, undefined);
  assert.equal(ids.get('guest-demo-download').hidden, true);
  assert.equal(ids.get('run-free-demo').textContent, 'Retry loading technique report');
  assert.equal(storage.size, 1);
  const token = calls[0].options.headers['X-StrokeSense-Demo-Token'];
  reportValid = true;
  await window.StrokeSenseGuestDemo.start();
  assert.equal(calls.filter(c => c.url === '/guest-sample/' && c.options.method === 'POST').length, 1);
  assert.ok(calls.filter(c => c.url === '/guest-sample/').every(c => c.options.headers['X-StrokeSense-Demo-Token'] === token));
  assert.equal(ids.get('guest-demo-download').href, 'blob:verified-html');
  assert.equal(ids.get('guest-demo-download').hidden, false);
  assert.equal(ids.get('run-free-demo').textContent, 'Run a new demo');
  assert.equal(storage.get('strokesense.guest-demo.completed.v1'), token);
  assert.equal(storage.has('strokesense.guest-demo.pending.v1'), false);
});

test('refresh restores a completed guest report using GET only and a new deliberate run remains independent', async () => {
  const saved = 'd'.repeat(64);
  const storage = new Map([['strokesense.guest-demo.completed.v1', saved]]);
  const job = 'a'.repeat(32);
  const signed = 'https://sample.s3.us-east-1.amazonaws.com/report.json?test=1';
  const calls = [];
  const ids = new Map();
  const document = {getElementById(id) {
    if (!ids.has(id)) ids.set(id, {hidden: true, textContent: '', addEventListener() {},
      pause() {}, load() {}, removeAttribute(key) { delete this[key]; }});
    return ids.get(id);
  }, dispatchEvent() {}};
  const window = {STROKESENSE_AWS_CONFIG: {apiBaseUrl: apiBase, cpuAnalysisEnabled: true}, addEventListener() {},
    crypto: webcrypto, sessionStorage: {getItem: k => storage.get(k), setItem: (k, v) => storage.set(k, v), removeItem: k => storage.delete(k)}};
  let stale = false;
  const fetch = async (url, options) => {
    calls.push({url, options});
    const token = options.headers?.['X-StrokeSense-Demo-Token'];
    const data = url === signed ? {job_id:job, schema_version:'strokesense-free-report-v1', report_html:'<html>Saved report</html>'}
      : {sample:'rowing-20s-v1', mode:'per-visitor-v1', job_id:job,
          status:token===saved ? (stale ? 'expired' : 'succeeded') : options.method==='POST' ? 'succeeded' : 'ready', report_url:signed};
    return {ok:true, headers:{get:()=>null}, json:async()=>data};
  };
  class LocalURL extends URL {
    static createObjectURL() { return 'blob:saved'; }
    static revokeObjectURL() {}
  }
  vm.runInNewContext(source, {window, document, fetch, URL:LocalURL, Blob, AbortController, Event, setTimeout, clearTimeout});
  await window.StrokeSenseGuestDemo.restore();
  assert.equal(calls.length, 2);
  assert.ok(calls.every(c=>c.options.method !== 'POST'));
  assert.equal(calls[0].options.headers['X-StrokeSense-Demo-Token'],saved);
  assert.equal(ids.get('guest-demo-download').href,'blob:saved');
  assert.equal(ids.get('guest-demo-output').hidden,false);
  await window.StrokeSenseGuestDemo.start();
  const post = calls.filter(c=>c.options.method==='POST');
  assert.equal(post.length,1);
  assert.notEqual(post[0].options.headers['X-StrokeSense-Demo-Token'],saved);
  assert.equal(storage.get('strokesense.guest-demo.completed.v1'),post[0].options.headers['X-StrokeSense-Demo-Token']);
});

test('refresh cannot submit an unfinished or missing job', async () => {
  for (const state of ['ready', 'uploaded', 'expired']) {
    const token = 'e'.repeat(64);
    const storage = new Map([['strokesense.guest-demo.pending.v1', token]]);
    const ids = new Map();
    const document = {getElementById(id) {
      if (!ids.has(id)) ids.set(id, {hidden:true,textContent:'',addEventListener(){},pause(){},load(){},removeAttribute(k){delete this[k];}});
      return ids.get(id);
    }, dispatchEvent(){}};
    const window = {STROKESENSE_AWS_CONFIG:{apiBaseUrl:apiBase,cpuAnalysisEnabled:true},addEventListener(){},crypto:webcrypto,
      sessionStorage:{getItem:k=>storage.get(k),setItem:(k,v)=>storage.set(k,v),removeItem:k=>storage.delete(k)}};
    let calls=0;
    const fetch=async (url,options)=>{calls++;assert.equal(options.method,'GET');return {ok:true,json:async()=>({sample:'rowing-20s-v1',mode:'per-visitor-v1',job_id:'b'.repeat(32),status:state})};};
    vm.runInNewContext(source,{window,document,fetch,URL,Blob,AbortController,Event,setTimeout,clearTimeout});
    await window.StrokeSenseGuestDemo.restore();
    assert.equal(calls,1);
    assert.equal(ids.get('guest-demo-download').hidden,true);
    assert.equal(storage.has('strokesense.guest-demo.pending.v1'),state!=='expired');
  }
});

test('a stalled server-side sample copy is resumed by POST instead of polled read-only for an hour', async () => {
  const ids = new Map();
  const document = {getElementById(id) {
    if (!ids.has(id)) ids.set(id, {hidden: true, disabled: false, textContent: '',
      addEventListener() {}, pause() {}, load() {}, removeAttribute(key) { delete this[key]; }});
    return ids.get(id);
  }, dispatchEvent() {}};
  const storage = new Map();
  const window = {STROKESENSE_AWS_CONFIG: {apiBaseUrl: apiBase, cpuAnalysisEnabled: true}, addEventListener() {},
    crypto: webcrypto, sessionStorage: {getItem: k => storage.get(k), setItem: (k, v) => storage.set(k, v), removeItem: k => storage.delete(k)}};
  const job = 'a'.repeat(32);
  const calls = [];
  let state = 'uploading';
  const fetch = async (url, options) => {
    calls.push(options.method);
    if (options.method === 'POST') state = 'failed';
    return {ok: true, headers: {get: () => null},
      json: async () => ({sample: 'rowing-20s-v1', mode: 'per-visitor-v1', job_id: job, status: state})};
  };
  vm.runInNewContext(source, {window, document, fetch, URL, AbortController, Event, setTimeout, clearTimeout});
  await window.StrokeSenseGuestDemo.start();
  assert.deepEqual(calls, ['GET', 'POST']);
  assert.match(ids.get('guest-demo-status').textContent, /no longer available/);
});

test('a dropped connection while the demo is processing reconnects automatically', async () => {
  const ids = new Map();
  const document = {getElementById(id) {
    if (!ids.has(id)) ids.set(id, {hidden: true, disabled: false, textContent: '',
      addEventListener() {}, pause() {}, load() {}, removeAttribute(key) { delete this[key]; }});
    return ids.get(id);
  }, dispatchEvent() {}};
  const storage = new Map();
  const window = {STROKESENSE_AWS_CONFIG: {apiBaseUrl: apiBase, cpuAnalysisEnabled: true}, addEventListener() {},
    crypto: webcrypto, sessionStorage: {getItem: k => storage.get(k), setItem: (k, v) => storage.set(k, v), removeItem: k => storage.delete(k)}};
  const job = 'a'.repeat(32);
  const calls = [];
  let gets = 0;
  const fetch = async (url, options) => {
    calls.push(options.method);
    if (options.method === 'GET') {
      gets += 1;
      if (gets === 2) throw new TypeError('Failed to fetch');
      if (gets === 3) return {ok: false, status: 503, headers: {get: () => null}, json: async () => ({})};
      if (gets >= 4) return {ok: true, headers: {get: () => null},
        json: async () => ({sample: 'rowing-20s-v1', mode: 'per-visitor-v1', job_id: job, status: 'failed'})};
    }
    return {ok: true, headers: {get: () => null},
      json: async () => ({sample: 'rowing-20s-v1', mode: 'per-visitor-v1', job_id: job, status: gets === 1 && options.method === 'GET' ? 'ready' : 'running'})};
  };
  const immediate = callback => setTimeout(callback, 0);
  vm.runInNewContext(source, {window, document, fetch, URL, AbortController, Event, setTimeout: immediate, clearTimeout});
  await window.StrokeSenseGuestDemo.start();
  assert.equal(gets, 4, 'both transient failures were retried');
  assert.match(ids.get('guest-demo-status').textContent, /no longer available/, 'the run reached its real final state');
});
