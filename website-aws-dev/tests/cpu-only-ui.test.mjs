import test from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';

const root = new URL('../', import.meta.url);
const read = relative => readFileSync(new URL(relative, root), 'utf8');

test('AWS analyzer exposes only the free CPU plan', () => {
  const html = read('demos/index.html');
  const home = read('index.html');
  assert.match(html, /FREE CPU ANALYSIS/);
  assert.match(html, /AWS Batch · Fargate CPU/);
  assert.match(html, /100 MB maximum per video/);
  assert.match(html, /Reports available for 3 days/);
  assert.match(html, /id="google-login"/);
  assert.match(html, /id="run-analysis"/);
  assert.match(html, /id="download-report"/);
  assert.match(html, /id="report-frame"/);
  assert.doesNotMatch(html, /id="tier-paid"|name="analysis-tier"|GPU|Deep Analysis|Premium/i);
  assert.doesNotMatch(home, /GPU|Deep Analysis|paid reports/i);
});

test('AWS browser client can only start a free CPU job', () => {
  const client = read('assets/aws-client.js');
  assert.match(client, /const cpuAnalysisEnabled = config\.cpuAnalysisEnabled === true/);
  assert.match(client, /const ready = Boolean\(backendReady && auth && file && !tooLarge && !busy && cpuAnalysisEnabled\)/);
  assert.match(client, /if \(!cpuAnalysisEnabled\) return;/);
  assert.match(client, /size_bytes: sourceFile\.size, tier: 'free'/);
  assert.match(client, /api\('\/uploads\/start'/);
  assert.match(client, /api\('\/uploads\/complete'/);
  assert.match(client, /api\('\/analysis\/jobs'/);
  assert.match(client, /waitForAnalysis\(job\.job_id/);
  assert.doesNotMatch(client, /tierPaid|tierFree|deepAnalysisEnabled|premiumAnalysisEnabled|PAID_VIDEO_BYTES|tier: tier\(\)/);
});

test('public build config does not expose GPU mode or secrets', () => {
  const build = read('build.mjs');
  assert.match(build, /STROKESENSE_ENABLE_CPU_ANALYSIS/);
  assert.doesNotMatch(build, /STROKESENSE_ENABLE_DEEP_ANALYSIS|STROKESENSE_ENABLE_PREMIUM_ANALYSIS|deepAnalysisEnabled|premiumAnalysisEnabled/);
  assert.doesNotMatch(build, /GOOGLE_OAUTH_CLIENT_SECRET|AWS_SECRET_ACCESS_KEY/);
});
