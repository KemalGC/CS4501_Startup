import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { test } from 'node:test';
import { runInNewContext } from 'node:vm';

const source = readFileSync(new URL('../assets/allowance.js', import.meta.url), 'utf8');
const weekly = { status: 'ok', free_allowance: {
  policy_version: 'weekly-v1', period_seconds: 604800,
  limit_bytes: 300_000_000, max_video_bytes: 100_000_000
} };
const perVideo = { status: 'ok', free_allowance: {
  policy_version: 'per-video-v1', period_seconds: null,
  limit_bytes: null, max_video_bytes: 100_000_000
} };

async function app(payload, { failure = false, api = 'https://analysis.example.test/path' } = {}) {
  const detail = { textContent: '100 MB maximum per video. Check the analyzer for your account’s current limits.' };
  const requests = [];
  const window = { STROKESENSE_AWS_CONFIG: { apiBaseUrl: api } };
  runInNewContext(source, {
    window, URL, AbortController, setTimeout, clearTimeout,
    document: { querySelectorAll: () => [detail] },
    fetch: async (url, options) => {
      requests.push({ url, options });
      if (failure) throw TypeError('Network unavailable');
      return { ok: true, json: async () => payload };
    }
  });
  await new Promise(resolve => setImmediate(resolve));
  return { detail, requests, window };
}

test('an active legacy weekly policy retains truthful rollout guidance', async () => {
  const page = await app(weekly);
  assert.match(page.detail.textContent, /still applies a weekly upload limit until the update is activated/);
  assert.doesNotMatch(page.detail.textContent, /no combined weekly upload limit/);
  assert.equal(page.window.StrokeSenseAllowance.isWeekly, true);
  assert.equal(page.window.StrokeSenseAllowance.isPerVideo, false);
  assert.equal(page.requests.length, 1);
  assert.equal(page.requests[0].url, 'https://analysis.example.test/health');
  assert.equal(page.requests[0].options.credentials, 'omit');
  assert.equal(page.requests[0].options.headers, undefined, 'public policy check sends no identity token');
});

test('an active legacy account-wide policy never claims the aggregate limit is removed', async () => {
  for (const payload of [{ status: 'ok' }, { status: 'ok', free_allowance: { policy_version: 'lifetime-v1' } }]) {
    const page = await app(payload);
    assert.equal(page.window.StrokeSenseAllowance.isWeekly, false);
    assert.equal(page.window.StrokeSenseAllowance.isPerVideo, false);
    assert.match(page.detail.textContent, /still applies an account-wide upload limit/);
    assert.doesNotMatch(page.detail.textContent, /no combined weekly upload limit/);
  }
});

test('only the verified per-video contract confirms removal of the aggregate cap', async () => {
  const page = await app(perVideo);
  assert.equal(page.window.StrokeSenseAllowance.isPerVideo, true);
  assert.equal(page.window.StrokeSenseAllowance.isWeekly, false);
  assert.match(page.detail.textContent, /100 MB maximum per video/);
  assert.match(page.detail.textContent, /Daily and monthly analysis limits apply/);
  assert.match(page.detail.textContent, /no combined weekly upload limit/);
});

test('an unavailable or incompatible policy leaves neutral limit guidance', async () => {
  const incompatible = { ...weekly, free_allowance: { ...weekly.free_allowance, period_seconds: 86400 } };
  const malformed = ['limit_bytes', 'period_seconds', 'max_video_bytes'].map(key =>
    ({ ...perVideo, free_allowance: { ...perVideo.free_allowance, [key]: undefined } }));
  for (const [payload, options] of [[{}, {}], [incompatible, {}], ...malformed.map(value => [value, {}]),
    [weekly, { failure: true }], [weekly, { api: 'http://untrusted.test' }]]) {
    const page = await app(payload, options);
    assert.equal(page.window.StrokeSenseAllowance.isWeekly, false);
    assert.equal(page.window.StrokeSenseAllowance.isPerVideo, false);
    assert.match(page.detail.textContent, /Check the analyzer for your account’s current limits/);
    assert.doesNotMatch(page.detail.textContent, /no combined weekly upload limit/);
  }
});

test('public Premium remains a future plan with no checkout and private preview hidden initially', () => {
  const home = readFileSync(new URL('../index.html', import.meta.url), 'utf8');
  const analyzer = readFileSync(new URL('../demos/index.html', import.meta.url), 'utf8');
  assert.match(home, /<h3 id="premium-plan-heading">Premium<\/h3>/);
  assert.match(home, /Faster reports <span>Planned Premium benefit<\/span>/);
  assert.match(home, /Final Premium features and limits will be announced before launch/);
  assert.match(home, /15 analyses <span>Per day · per account<\/span>/);
  assert.doesNotMatch(home + analyzer, /300 MB|3 GB|10× the weekly upload allowance/);
  assert.match(home, /disabled>Premium is coming soon<\/button>/);
  assert.match(analyzer, /Premium · Coming soon/);
  assert.match(analyzer, /id="premium-private-preview"[^>]*hidden/);
  assert.doesNotMatch(home + analyzer, /name="analysis-tier"|href="[^"]*(?:checkout|subscribe)/i);
});
