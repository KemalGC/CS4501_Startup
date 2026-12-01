import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { test } from 'node:test';
import { runInNewContext } from 'node:vm';
import { extractLegacyReportFrames, hasPrivateMediaSignature, normalizeMediaArtifacts } from '../assets/report-media-model.mjs';

const source = readFileSync(new URL('../assets/report-media.js', import.meta.url), 'utf8').replace(/^import .*;\n/, '');
const jobId = 'a'.repeat(32);
const otherJobId = 'b'.repeat(32);
const bucket = 'strokesense-aws-dev-851226124502-us-east-1';
const reportUrl = `https://${bucket}.s3.us-east-1.amazonaws.com/reports/free/owner/${jobId}/report.json?X-Amz-Signature=report`;
const signature = 'X-Amz-Algorithm=AWS4-HMAC-SHA256&X-Amz-Credential=test-key&X-Amz-Date=20261128T120000Z&X-Amz-Expires=900&X-Amz-SignedHeaders=host&X-Amz-Signature=video';
const videoUrl = `https://${bucket}.s3.us-east-1.amazonaws.com/reports/free/owner/${jobId}/annotated.mp4?${signature}`;
const report = { job_id: jobId, report_html: '<p>Report</p>', metrics: { rowers: [] } };
const payload = { job_id: jobId, video_url: videoUrl, expires_in: 900, rowers: {} };
const response = (data, status = 200) => ({ ok: status >= 200 && status < 300, status, json: async () => data });

function viewer(request = async () => response(payload)) {
  const elements = new Map();
  const requests = [];
  let now = Date.now();
  let auth = { accessToken: 'test-token', expiresAt: now + 600_000 };
  class Clock extends Date { static now() { return now; } }
  function element(id) {
    if (!elements.has(id)) elements.set(id, {
      hidden: false, disabled: false, textContent: '', children: [], handlers: new Map(), attributes: new Map(),
      src: '', currentSrc: '', currentTime: 0, duration: 20, paused: true, ended: false, plays: 0,
      classList: { toggle() {} },
      setAttribute(name, value) { this.attributes.set(name, value); },
      removeAttribute(name) { this.attributes.delete(name); if (name === 'src') { this.src = ''; this.currentSrc = ''; } },
      addEventListener(name, handler) { this.handlers.set(name, handler); },
      append(...items) { this.children.push(...items); },
      replaceChildren(...items) { this.children = items; },
      querySelectorAll() { return []; },
      pause() { this.paused = true; },
      load() { this.currentTime = 0; this.paused = true; },
      play() { this.plays += 1; this.paused = false; return Promise.resolve(); }
    });
    return elements.get(id);
  }
  const window = { STROKESENSE_AWS_CONFIG: { apiBaseUrl: 'https://analysis.example.test' } };
  runInNewContext(source, {
    window, document: { getElementById: element, createElement: tag => element('created-' + tag + '-' + elements.size) },
    sessionStorage: { getItem: () => auth ? JSON.stringify(auth) : null, removeItem() { auth = null; } },
    URL, Date: Clock, AbortController, setTimeout, clearTimeout,
    extractLegacyReportFrames, hasPrivateMediaSignature, normalizeMediaArtifacts,
    fetch: async (url, options) => { requests.push({ url, options }); return request(url, options); }
  });
  return {
    element, requests, viewer: window.StrokeSenseMediaViewer,
    trigger(id, event) { return element(id).handlers.get(event)?.(); },
    advance(milliseconds) { now += milliseconds; },
    clearAuth() { auth = null; },
    hasAuth() { return Boolean(auth); },
    async settle() { await new Promise(resolve => setImmediate(resolve)); }
  };
}

test('failed initial artifact lookup keeps a usable Refresh action and recovers the video without another analysis', async () => {
  const app = viewer();
  app.viewer.render(report, null, reportUrl);
  assert.equal(app.element('annotated-video-refresh').hidden, false);
  assert.match(app.element('annotated-video-note').textContent, /could not be checked/);
  app.trigger('annotated-video-refresh', 'click');
  await app.settle();
  assert.equal(app.element('annotated-video').src, videoUrl);
  assert.equal(app.element('annotated-video').hidden, false);
  assert.equal(app.element('annotated-video-refresh').disabled, false);
  assert.equal(app.requests.length, 1);
  assert.match(app.requests[0].url, new RegExp('/reports/' + jobId + '/artifacts$'));
  assert.equal(app.requests[0].options.method, 'GET');
  assert.equal(app.requests[0].options.headers.Authorization, 'Bearer test-token');
});

test('an existing Signature Version 2 video is shown and can be refreshed into a Version 4 link', async () => {
  const legacy = `https://${bucket}.s3.amazonaws.com/reports/free/bbbbbbbbbbbbbbbbbbbbbbbb/${jobId}/annotated.mp4?AWSAccessKeyId=test-key-not-real&Signature=lAWvGpery3bRNCreT4hSZ%2FYDnlg%3D&x-amz-security-token=test-token-not-real&Expires=1795915853`;
  const app = viewer();
  app.viewer.render(report, { ...payload, video_url: legacy }, reportUrl);
  assert.equal(app.element('annotated-video').src, legacy);
  assert.equal(app.element('annotated-video').hidden, false);
  app.trigger('annotated-video-refresh', 'click');
  await app.settle();
  assert.equal(app.element('annotated-video').src, videoUrl);
});

test('an authoritative missing artifact is explained separately from a failed media request', () => {
  const app = viewer();
  app.viewer.render(report, { ...payload, video_url: null }, reportUrl);
  assert.match(app.element('annotated-video-note').textContent, /No annotated video was saved/);
  assert.equal(app.element('annotated-video').hidden, true);
  assert.equal(app.requests.length, 0);
});

test('artifacts from another job are never attached to the current report', () => {
  const app = viewer();
  app.viewer.render(report, { ...payload, job_id: otherJobId }, reportUrl);
  assert.equal(app.element('annotated-video').src, '');
  assert.equal(app.element('annotated-video').hidden, true);
  assert.match(app.element('annotated-video-note').textContent, /could not be checked/);
});

test('clearing a report aborts refresh and ignores a late successful response', async () => {
  let release;
  const app = viewer(() => new Promise(resolve => { release = () => resolve(response(payload)); }));
  app.viewer.render(report, null, reportUrl);
  app.trigger('annotated-video-refresh', 'click');
  app.viewer.clear();
  assert.equal(app.requests[0].options.signal.aborted, true);
  release();
  await app.settle();
  assert.equal(app.element('report-media').hidden, true);
  assert.equal(app.element('annotated-video').src, '');
  assert.equal(app.element('annotated-video-link').hidden, true);
});

test('a refresh cannot attach private media after another component removes the session', async () => {
  let release;
  const app = viewer(() => new Promise(resolve => { release = () => resolve(response(payload)); }));
  app.viewer.render(report, payload, reportUrl);
  app.trigger('annotated-video-refresh', 'click');
  app.clearAuth();
  release();
  await app.settle();
  assert.equal(app.element('annotated-video').src, '');
  assert.equal(app.element('annotated-video-link').hidden, true);
  assert.equal(app.element('report-media').hidden, true);
});

test('session identity is rechecked after a delayed response body and 401 clears stale access', async () => {
  let release;
  const app = viewer(async () => ({ ok: true, status: 200,
    json: () => new Promise(resolve => { release = () => resolve(payload); }) }));
  app.viewer.render(report, payload, reportUrl);
  app.trigger('annotated-video-refresh', 'click');
  await app.settle();
  app.clearAuth();
  release();
  await app.settle();
  assert.equal(app.element('annotated-video').src, '');
  const rejected = viewer(async () => response({}, 401));
  rejected.viewer.render(report, payload, reportUrl);
  rejected.trigger('annotated-video-refresh', 'click');
  await rejected.settle();
  assert.equal(rejected.hasAuth(), false);
  assert.equal(rejected.element('annotated-video').src, '');
  assert.equal(rejected.element('annotated-video-link').hidden, true);
  assert.equal(rejected.element('upload-feedback').hidden, false);
  assert.equal(rejected.element('upload-feedback').attributes.get('data-tone'), 'error');
  assert.match(rejected.element('upload-feedback').textContent, /Reload this page, then choose Continue with Google/);
});

test('a previous refresh cannot replace or change a newly selected report', async () => {
  let release;
  const app = viewer(() => new Promise(resolve => { release = () => resolve(response(payload)); }));
  app.viewer.render(report, null, reportUrl);
  app.trigger('annotated-video-refresh', 'click');
  const secondVideo = videoUrl.replace(jobId, otherJobId);
  app.viewer.render({ ...report, job_id: otherJobId }, { ...payload, job_id: otherJobId, video_url: secondVideo }, reportUrl);
  release();
  await app.settle();
  assert.equal(app.element('annotated-video').src, secondVideo);
  assert.equal(app.element('annotated-video-refresh').disabled, false);
});

test('refreshing a playing video restores its position only after new metadata is loaded', async () => {
  const replacement = videoUrl + '&renewed=1';
  const app = viewer(async () => response({ ...payload, video_url: replacement }));
  app.viewer.render(report, payload, reportUrl);
  const video = app.element('annotated-video');
  video.currentSrc = videoUrl;
  app.trigger('annotated-video', 'loadedmetadata');
  video.currentTime = 8.5;
  video.paused = false;
  app.trigger('annotated-video-refresh', 'click');
  await app.settle();
  assert.equal(video.currentTime, 0);
  assert.equal(video.plays, 0);
  video.currentSrc = replacement;
  app.trigger('annotated-video', 'loadedmetadata');
  assert.equal(video.currentTime, 8.5);
  assert.equal(video.plays, 1);
  assert.match(app.element('annotated-video-note').textContent, /Annotated video ready/);
});

test('expired media errors refresh access, while codec failures do not create retry loops', async () => {
  const app = viewer();
  app.viewer.render(report, { ...payload, expires_in: 1 }, reportUrl);
  app.advance(2000);
  app.trigger('annotated-video', 'error');
  await app.settle();
  assert.equal(app.requests.length, 1);
  app.element('annotated-video').error = { code: 4 };
  app.trigger('annotated-video', 'error');
  app.trigger('annotated-video', 'error');
  await app.settle();
  assert.equal(app.requests.length, 1);
  assert.match(app.element('annotated-video-note').textContent, /could not be played in your browser/);
});

test('failed refresh remains retryable and never mistakes a service outage for a missing video', async () => {
  let count = 0;
  const app = viewer(async () => ++count === 1 ? response({}, 503) : response(payload));
  app.viewer.render(report, null, reportUrl);
  app.trigger('annotated-video-refresh', 'click');
  await app.settle();
  assert.match(app.element('annotated-video-note').textContent, /temporarily unavailable/);
  assert.equal(app.element('annotated-video-refresh').disabled, false);
  app.trigger('annotated-video-refresh', 'click');
  await app.settle();
  assert.equal(app.element('annotated-video').src, videoUrl);
  assert.equal(app.requests.length, 2);
});
