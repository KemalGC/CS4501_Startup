import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { test } from 'node:test';
import { runInNewContext } from 'node:vm';

const source = readFileSync(new URL('../assets/allowance.js', import.meta.url), 'utf8');
const weekly = { status: 'ok', free_allowance: {
  policy_version: 'weekly-v1', period_seconds: 604800,
  limit_bytes: 300_000_000, max_video_bytes: 100_000_000
} };

async function app(payload, { failure = false, api = 'https://analysis.example.test/path' } = {}) {
  const period = { textContent: 'Free upload allowance' };
  const detail = { textContent: 'Your allowance is checked when you start an analysis.' };
  const requests = [];
  const window = { STROKESENSE_AWS_CONFIG: { apiBaseUrl: api } };
  runInNewContext(source, {
    window, URL, AbortController, setTimeout, clearTimeout,
    document: { querySelectorAll: selector => selector.includes('period') ? [period] : [detail] },
    fetch: async (url, options) => {
      requests.push({ url, options });
      if (failure) throw TypeError('Network unavailable');
      return { ok: true, json: async () => payload };
    }
  });
  await new Promise(resolve => setImmediate(resolve));
  return { period, detail, requests, window };
}

test('weekly renewal wording appears only after the active policy is confirmed', async () => {
  const page = await app(weekly);
  assert.equal(page.period.textContent, 'Every 7 days');
  assert.match(page.detail.textContent, /300 MB per week/);
  assert.match(page.detail.textContent, /unused allowance does not roll over/);
  assert.equal(page.window.StrokeSenseAllowance.isWeekly, true);
  assert.equal(page.requests.length, 1);
  assert.equal(page.requests[0].url, 'https://analysis.example.test/health');
  assert.equal(page.requests[0].options.credentials, 'omit');
  assert.equal(page.requests[0].options.headers, undefined, 'public policy check sends no identity token');
});

test('the existing service never advertises weekly renewals before activation', async () => {
  for (const payload of [{ status: 'ok' }, { status: 'ok', free_allowance: { policy_version: 'lifetime-v1' } }]) {
    const page = await app(payload);
    assert.equal(page.window.StrokeSenseAllowance.isWeekly, false);
    assert.equal(page.period.textContent, 'Per account');
    assert.match(page.detail.textContent, /Weekly renewals are coming soon/);
  }
});

test('an unavailable or incompatible policy leaves neutral allowance guidance', async () => {
  const incompatible = { ...weekly, free_allowance: { ...weekly.free_allowance, period_seconds: 86400 } };
  for (const [payload, options] of [[{}, {}], [incompatible, {}], [weekly, { failure: true }], [weekly, { api: 'http://untrusted.test' }]]) {
    const page = await app(payload, options);
    assert.equal(page.window.StrokeSenseAllowance.isWeekly, false);
    assert.equal(page.period.textContent, 'Free upload allowance');
    assert.doesNotMatch(page.detail.textContent, /per week|Every 7 days/);
  }
});

test('public Premium remains a future plan with no checkout and private preview hidden initially', () => {
  const home = readFileSync(new URL('../index.html', import.meta.url), 'utf8');
  const analyzer = readFileSync(new URL('../demos/index.html', import.meta.url), 'utf8');
  assert.match(home, /<h3 id="premium-plan-heading">Premium<\/h3>/);
  assert.match(home, /3 GB <span>Per week · planned<\/span>/);
  assert.match(home, /10× the weekly upload allowance/);
  assert.match(home, /disabled>Premium is coming soon<\/button>/);
  assert.match(analyzer, /Premium · Coming soon/);
  assert.match(analyzer, /id="premium-private-preview"[^>]*hidden/);
  assert.doesNotMatch(home + analyzer, /name="analysis-tier"|href="[^"]*(?:checkout|subscribe)/i);
});
