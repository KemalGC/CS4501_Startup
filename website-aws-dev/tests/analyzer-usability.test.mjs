import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { test } from 'node:test';
import { runInNewContext } from 'node:vm';

const source = readFileSync(new URL('../assets/aws-client.js', import.meta.url), 'utf8');
const authKey = 'strokesense-aws-dev-auth';
const jobKey = 'strokesense-aws-dev-active-job';
const jobId = 'c'.repeat(32);
const apiBase = 'https://analysis.example.test';
const response = (body = {}, status = 200) => ({
  ok: status >= 200 && status < 300, status,
  json: async () => body,
  headers: { get: name => name === 'ETag' ? '"part-etag"' : null }
});

// Compress the client's retry backoff (1, 3, 8, 20 s) so tests exercise it quickly.
const RETRY_DELAYS = new Set([1000, 3000, 8000, 20000]);
const fastTimers = (callback, delay) => setTimeout(callback, RETRY_DELAYS.has(delay) ? 0 : delay);

function page({ signedIn = true, savedJob = '', request = async () => response({}), fastRetries = false } = {}) {
  const elements = new Map();
  const handlers = new Map();
  const storage = new Map();
  const requests = [];
  const objectUrls = [];
  const mediaRenders = [];
  if (signedIn) storage.set(authKey, JSON.stringify({ accessToken: 'test-token', expiresAt: Date.now() + 600_000 }));
  if (savedJob) storage.set(jobKey, savedJob);
  const element = id => {
    if (!elements.has(id)) elements.set(id, {
      hidden: false, disabled: false, checked: false, textContent: '', value: '',
      dataset: {}, attributes: new Map(), clicks: 0,
      classList: { toggle() {}, add() {}, remove() {} },
      setAttribute(name, value) { this.attributes.set(name, String(value)); },
      removeAttribute(name) { this.attributes.delete(name); },
      addEventListener(name, callback) { handlers.set(id + ':' + name, callback); },
      click() { this.clicks += 1; }
    });
    return elements.get(id);
  };
  class TestURL extends URL {}
  TestURL.createObjectURL = object => { objectUrls.push(object); return 'blob:test-' + objectUrls.length; };
  TestURL.revokeObjectURL = () => {};
  const window = {
      STROKESENSE_AWS_CONFIG: { apiBaseUrl: apiBase, cognitoDomain: 'https://login.example.test',
        cognitoClientId: 'public-test-client', cpuAnalysisEnabled: true },
      location: { origin: 'https://strokesense.example.test', search: '', hash: '' },
      StrokeSenseMediaViewer: { clear() {}, render: (...args) => mediaRenders.push(args) }
  };
  runInNewContext(source, {
    window,
    document: { getElementById: element },
    sessionStorage: { getItem: key => storage.get(key) || null, setItem: (key, value) => storage.set(key, value),
      removeItem: key => storage.delete(key) },
    fetch: async (url, options = {}) => {
      requests.push({ url, options });
      if (url.endsWith('/account')) return response({ allowance: { policy_version: 'weekly-v1',
        limit_bytes: 300_000_000, remaining_bytes: 300_000_000, reserved_bytes: 0, used_bytes: 0,
        period_seconds: 604800, period_start: null, period_end: null } });
      if (url.startsWith(apiBase + '/analysis/jobs?')) return response({ jobs: [], next_cursor: null });
      return request(url, options);
    },
    URL: TestURL, URLSearchParams, AbortController, Blob, Date, Promise,
    setTimeout: fastRetries ? fastTimers : setTimeout, clearTimeout
  });
  return {
    element, handlers, storage, requests, objectUrls, mediaRenders, window,
    async settle() { await new Promise(resolve => setImmediate(resolve)); },
    select(file) { element('video-upload').files = [file]; handlers.get('video-upload:change')(); },
    click(id) { return handlers.get(id + ':click')(); }
  };
}

function video(name = 'rowing.mp4') {
  const file = new Blob(['small test recording'], { type: 'video/mp4' });
  Object.defineProperty(file, 'name', { value: name });
  return file;
}

test('analyzer explains the next step and rejects unsupported or oversized files before previewing or upload', async () => {
  const app = page();
  await app.settle();
  assert.equal(app.element('run-analysis').disabled, true);
  assert.match(app.element('run-helper').textContent, /Choose a rowing video/);
  app.select(video('notes.txt'));
  assert.equal(app.element('local-preview').hidden, true);
  assert.equal(app.objectUrls.length, 0);
  assert.match(app.element('upload-feedback').textContent, /nonempty MP4, MOV, or WebM/);
  assert.equal(app.element('run-analysis').disabled, true);
  app.select({ name: 'large.mp4', size: 100_000_001 });
  assert.equal(app.objectUrls.length, 0);
  assert.equal(app.element('run-analysis').disabled, true);
  assert.match(app.element('upload-feedback').textContent, /Trim or compress/);
  app.select(video());
  assert.equal(app.element('local-preview').hidden, false);
  assert.equal(app.objectUrls.length, 1);
  assert.equal(app.element('run-analysis').disabled, false);
  assert.equal(app.element('allow-admin-review').checked, false, 'admin review remains optional');
  assert.equal(app.requests.filter(item => !item.url.endsWith('/account')).length, 0,
    'local selection must not upload or fetch history; account balance is read separately');
  app.click('clear-file');
  assert.equal(app.element('run-analysis').disabled, true);
  assert.match(app.element('run-helper').textContent, /Choose a rowing video/);
});

test('keyboard file selection works and signing-in after selection explains why the file must be reselected', async () => {
  const app = page({ signedIn: false });
  await app.settle();
  let prevented = 0;
  for (const key of ['Enter', ' ']) app.handlers.get('dropzone:keydown')({ key, preventDefault() { prevented += 1; } });
  assert.equal(prevented, 2);
  assert.equal(app.element('video-upload').clicks, 2);
  app.select(video());
  assert.equal(app.element('run-analysis').disabled, true);
  assert.match(app.element('run-helper').textContent, /choose this video again after signing in/);
  app.handlers.get('dropzone:drop')({ preventDefault() {}, dataTransfer: { files: [video(), video()] } });
  assert.match(app.element('upload-feedback').textContent, /one video at a time/);
});

test('a paused submitted analysis can be checked without reuploading or submitting a duplicate', async () => {
  // Status checks keep failing through every automatic retry, so polling pauses.
  const outage = 5;
  let checks = 0;
  const app = page({ fastRetries: true, request: async (url, options) => {
    if (url.endsWith('/uploads/start')) return response({ video_id: jobId, part_size_bytes: 5 * 1024 * 1024, part_count: 1 });
    if (url.endsWith('/uploads/part')) return response({ url: 'https://media.example.test/upload' });
    if (url.endsWith('/analysis/jobs') && options.method === 'POST') return response({ job_id: jobId });
    if (url.endsWith('/analysis/jobs/' + jobId)) {
      checks += 1;
      return checks <= outage ? response({ error: { code: 'internal_error', message: 'AWS CPU backend diagnostic' } }, 503)
        : response({ job_id: jobId, status: 'succeeded' });
    }
    if (url.endsWith('/reports/' + jobId)) return response({ download_url: 'https://media.example.test/report.json' });
    if (url.endsWith('/report.json')) return response({ schema_version: 'strokesense-free-report-v1', job_id: jobId, report_html: '<p>Report</p>' });
    return response({});
  } });
  await app.settle();
  app.select(video());
  await app.click('run-analysis');
  assert.equal(app.storage.get(jobKey), jobId);
  assert.equal(app.element('resume-analysis').hidden, false);
  assert.equal(app.element('run-analysis').disabled, true);
  assert.doesNotMatch(app.element('upload-feedback').textContent, /AWS|CPU|backend/i);
  const uploads = () => app.requests.filter(item => item.url.endsWith('/uploads/start')).length;
  const submissions = () => app.requests.filter(item => item.url.endsWith('/analysis/jobs') && item.options.method === 'POST').length;
  await app.click('run-analysis');
  assert.equal(submissions(), 1, 'the action handler itself guards against duplicate submissions');
  await app.click('resume-analysis');
  assert.equal(uploads(), 1);
  assert.equal(submissions(), 1);
  assert.equal(checks, outage + 1);
  assert.equal(app.element('analysis-result').hidden, false);
  assert.equal(app.element('resume-analysis').hidden, true);
});

test('a brief connection drop is retried automatically instead of pausing or restarting the upload', async () => {
  let partAttempts = 0;
  let checks = 0;
  const app = page({ fastRetries: true, request: async (url, options) => {
    if (url.endsWith('/uploads/start')) return response({ video_id: jobId, part_size_bytes: 5 * 1024 * 1024, part_count: 1 });
    if (url.endsWith('/uploads/part')) return response({ url: 'https://media.example.test/upload' });
    if (url === 'https://media.example.test/upload') {
      partAttempts += 1;
      if (partAttempts === 1) throw new TypeError('Failed to fetch');
      return response({});
    }
    if (url.endsWith('/analysis/jobs') && options.method === 'POST') return response({ job_id: jobId });
    if (url.endsWith('/analysis/jobs/' + jobId)) {
      checks += 1;
      if (checks === 1) throw new TypeError('Failed to fetch');
      return response({ job_id: jobId, status: 'succeeded' });
    }
    if (url.endsWith('/reports/' + jobId)) return response({ download_url: 'https://media.example.test/report.json' });
    if (url.endsWith('/report.json')) return response({ schema_version: 'strokesense-free-report-v1', job_id: jobId, report_html: '<p>Report</p>' });
    return response({});
  } });
  await app.settle();
  app.select(video());
  await app.click('run-analysis');
  assert.equal(partAttempts, 2, 'the dropped part is re-sent');
  assert.equal(app.requests.filter(item => item.url.endsWith('/uploads/part')).length, 2, 'each attempt is freshly signed');
  assert.equal(app.requests.filter(item => item.url.endsWith('/uploads/abort')).length, 0, 'the upload is not discarded');
  assert.equal(app.requests.filter(item => item.url.endsWith('/analysis/jobs') && item.options.method === 'POST').length, 1);
  assert.equal(checks, 2, 'the dropped status check is retried');
  assert.equal(app.element('analysis-result').hidden, false);
  assert.equal(app.element('resume-analysis').hidden, true, 'no manual reconnect is needed');
});

test('a submission failure is never retried automatically', async () => {
  let submissions = 0;
  const app = page({ fastRetries: true, request: async (url, options) => {
    if (url.endsWith('/uploads/start')) return response({ video_id: jobId, part_size_bytes: 5 * 1024 * 1024, part_count: 1 });
    if (url.endsWith('/uploads/part')) return response({ url: 'https://media.example.test/upload' });
    if (url.endsWith('/analysis/jobs') && options.method === 'POST') {
      submissions += 1;
      return response({ error: { code: 'service_unavailable' } }, 503);
    }
    return response({});
  } });
  await app.settle();
  app.select(video());
  await app.click('run-analysis');
  assert.equal(submissions, 1);
});

test('busy uploads keep authentication and the submitted review choice stable', async () => {
  let release;
  const app = page({ request: url => url.endsWith('/uploads/start')
    ? new Promise(resolve => { release = () => resolve(response({ error: { code: 'analysis_limit_reached' } }, 429)); })
    : Promise.resolve(response({})) });
  await app.settle();
  app.select(video());
  const running = app.click('run-analysis');
  assert.equal(app.element('google-logout').disabled, true);
  assert.equal(app.element('allow-admin-review').disabled, true);
  assert.equal(app.element('video-upload').disabled, true);
  app.click('google-logout');
  assert.equal(app.storage.has(authKey), true);
  app.handlers.get('dropzone:keydown')({ key: 'Enter', preventDefault() {} });
  assert.equal(app.element('video-upload').clicks, 0);
  await app.settle(); // The fresh account preflight precedes the upload request.
  release();
  await running;
  assert.equal(app.element('google-logout').disabled, false);
  assert.match(app.element('upload-feedback').textContent, /analysis service is temporarily limiting new submissions/);
});

test('an inaccessible saved report clears polling state without exposing provider diagnostics', async () => {
  const app = page({ savedJob: jobId, request: async () => response({ message: 'AWS access denied for CPU role' }, 403) });
  await app.settle();
  assert.equal(app.storage.has(jobKey), false);
  assert.equal(app.element('resume-analysis').hidden, true);
  assert.match(app.element('upload-feedback').textContent, /This account cannot access/);
  assert.doesNotMatch(app.element('upload-feedback').textContent, /AWS|CPU|role/i);
});

for (const failure of ['network', 'server', 'cancelled']) {
  test(`an ambiguous ${failure} submit response preserves the job and prevents duplicate uploads`, async () => {
    const app = page({ request: async (url, options) => {
      if (url.endsWith('/uploads/start')) return response({ video_id: jobId, part_size_bytes: 5 * 1024 * 1024, part_count: 1 });
      if (url.endsWith('/uploads/part')) return response({ url: 'https://media.example.test/upload' });
      if (url.endsWith('/analysis/jobs') && options.method === 'POST') {
        if (failure === 'server') return response({ error: { code: 'internal_error' } }, 503);
        if (failure === 'cancelled') {
          app.click('cancel-upload');
          const error = Error('Request aborted.');
          error.name = 'AbortError';
          throw error;
        }
        throw TypeError('Failed to fetch');
      }
      if (url.endsWith('/analysis/jobs/' + jobId)) return response({ job_id: jobId, status: 'failed' });
      return response({});
    } });
    await app.settle();
    app.select(video());
    await app.click('run-analysis');
    assert.equal(app.storage.get(jobKey), jobId);
    assert.equal(app.element('resume-analysis').hidden, false);
    assert.equal(app.element('run-analysis').disabled, true);
    assert.equal(app.requests.filter(item => item.url.endsWith('/uploads/abort')).length, 0,
      'a dropped submit response must not be treated as an abandoned upload');
    await app.click('run-analysis');
    assert.equal(app.requests.filter(item => item.url.endsWith('/analysis/jobs') && item.options.method === 'POST').length, 1);
    await app.click('resume-analysis');
    assert.equal(app.requests.filter(item => item.url.endsWith('/uploads/start')).length, 1);
    assert.equal(app.storage.has(jobKey), false, 'an authoritative terminal result clears the paused job');
  });
}

test('an API 401 exposes sign-in again while retaining the saved analysis for recovery', async () => {
  const app = page({ savedJob: jobId, request: async () => response({ error: { code: 'unauthorized' } }, 401) });
  await app.settle();
  assert.equal(app.storage.has(authKey), false);
  assert.equal(app.storage.get(jobKey), jobId);
  assert.equal(app.element('google-login').hidden, false);
  assert.equal(app.element('google-login').disabled, false);
  assert.equal(app.element('resume-analysis').hidden, false);
  assert.equal(app.element('resume-analysis').disabled, true);
  assert.match(app.element('run-helper').textContent, /Sign in again to check your existing analysis/);
});

test('the deployed free allowance denial explains the limit and stops before submitting an analysis', async () => {
  const app = page({ request: async () => response({
    error: { code: 'free_quota_exhausted', message: 'Insufficient remaining upload allowance' }
  }, 409) });
  await app.settle();
  app.select(video());
  await app.click('run-analysis');
  assert.match(app.element('upload-feedback').textContent, /still applying an upload allowance/);
  assert.match(app.element('upload-feedback').textContent, /Select Refresh to check your current limits/);
  const uploads = app.requests.filter(item => item.options.method === 'POST');
  assert.equal(uploads.length, 1);
  assert.equal(uploads[0].url, apiBase + '/uploads/start');
  assert.equal(app.storage.has(jobKey), false);
});

test('annotated media remains available when the optional report HTML cannot load', async () => {
  const artifacts = { job_id: jobId, video_url: 'https://media.example.test/annotated.mp4' };
  const app = page({ savedJob: jobId, request: async url => {
    if (url.endsWith('/analysis/jobs/' + jobId)) return response({ job_id: jobId, status: 'succeeded' });
    if (url.endsWith('/reports/' + jobId)) return response({ download_url: 'https://media.example.test/report.json' });
    if (url.endsWith('/report.json')) throw TypeError('Report download temporarily unavailable');
    if (url.endsWith('/artifacts')) return response(artifacts);
    return response({});
  } });
  await app.settle();
  assert.equal(app.element('analysis-result').hidden, false);
  assert.equal(app.element('report-preview').hidden, true);
  assert.equal(app.mediaRenders.length, 1);
  assert.equal(app.mediaRenders[0][0].job_id, jobId);
  assert.equal(app.mediaRenders[0][1], artifacts);
  assert.equal(app.requests.filter(item => item.url.endsWith('/artifacts')).length, 1);
});

test('an artifact outage preserves the report and the authorized job ID for video retry', async () => {
  const app = page({ savedJob: jobId, request: async url => {
    if (url.endsWith('/analysis/jobs/' + jobId)) return response({ job_id: jobId, status: 'succeeded' });
    if (url.endsWith('/reports/' + jobId)) return response({ download_url: 'https://media.example.test/report.json' });
    if (url.endsWith('/report.json')) return response({ schema_version: 'strokesense-free-report-v1', job_id: jobId, report_html: '<p>Real report</p>' });
    if (url.endsWith('/artifacts')) return response({}, 503);
    return response({});
  } });
  await app.settle();
  assert.equal(app.element('report-preview').hidden, false);
  assert.equal(app.mediaRenders.length, 1);
  assert.equal(app.mediaRenders[0][0].job_id, jobId);
  assert.equal(app.mediaRenders[0][1], null, 'an outage must not be described as a missing video');
  assert.match(app.element('upload-feedback').textContent, /Your report is ready/);
});

test('sample selection cannot overwrite a newer local choice or submit an analysis', async () => {
  const app = page();
  await app.settle();
  const picker = app.window.StrokeSenseSampleSelection;
  const revision = picker.revision();
  app.select(video('my-new-clip.mp4'));
  assert.equal(picker.select(video('sample.mp4'), revision), false);
  assert.equal(app.element('selected-file-name').textContent, 'my-new-clip.mp4');
  const sample = video('sample.mp4');
  assert.equal(picker.select(sample, picker.revision()), true);
  assert.equal(app.element('selected-file-name').textContent, 'sample.mp4');
  assert.equal(app.requests.filter(item => !item.url.endsWith('/account')).length, 0);
  assert.equal(app.storage.has(jobKey), false);
});

test('expired authentication while loading media clears the private report and offers sign-in recovery', async () => {
  const app = page({ savedJob: jobId, request: async url => {
    if (url.endsWith('/analysis/jobs/' + jobId)) return response({ job_id: jobId, status: 'succeeded' });
    if (url.endsWith('/reports/' + jobId)) return response({ download_url: 'https://media.example.test/report.json' });
    if (url.endsWith('/report.json')) return response({ schema_version: 'strokesense-free-report-v1', job_id: jobId, report_html: '<p>Private report</p>' });
    if (url.endsWith('/artifacts')) return response({ error: { code: 'unauthorized' } }, 401);
    return response({});
  } });
  await app.settle();
  assert.equal(app.storage.has(authKey), false);
  assert.equal(app.storage.get(jobKey), jobId, 'the owner can reconnect after signing in');
  assert.equal(app.element('analysis-result').hidden, true);
  assert.equal(app.element('report-preview').hidden, true);
  assert.equal(app.mediaRenders.length, 0);
  assert.equal(app.element('resume-analysis').hidden, false);
  assert.match(app.element('upload-feedback').textContent, /sign-in expired/i);
});
