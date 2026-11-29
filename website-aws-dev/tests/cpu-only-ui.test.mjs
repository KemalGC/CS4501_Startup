import test from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';

const root = new URL('../', import.meta.url);
const read = relative => readFileSync(new URL(relative, root), 'utf8');

const publicText = html => html
  .replace(/<!--[^]*?-->/g, '')
  .replace(/<(script|style)\b[^]*?<\/\1>/gi, '')
  .replace(/<[^>]+>/g, ' ');

test('analyzer presents one free analysis flow without infrastructure branding', () => {
  const html = read('demos/index.html');
  const home = read('index.html');
  assert.match(html, /100 MB/);
  assert.match(html, /300 MB/);
  assert.match(html, /3 days/);
  assert.match(html, /id="google-login"/);
  assert.match(html, /id="run-analysis"/);
  assert.match(html, /id="download-report"/);
  assert.match(html, /id="report-frame"/);
  assert.doesNotMatch(html, /id="tier-paid"|name="analysis-tier"/i);
  assert.doesNotMatch(publicText(html + home), /\b(?:CPU|AWS|GPU|Cognito|Fargate|Amazon S3)\b|Deep Analysis/i);
  assert.match(home, /Premium is coming soon<\/button>/);
  assert.match(home, /<button[^>]+disabled>Premium is coming soon/);
  assert.match(home, /3 GB/);
  assert.match(home, /10× the weekly upload allowance/);
  assert.doesNotMatch(html + home, /href="[^"]*(?:checkout|subscribe)|id="tier-paid"/i);
  for (const page of ['index.html', 'demos/index.html', 'library/index.html', 'admin/index.html', 'feedback/index.html', 'study/index.html']) {
    const source = read(page);
    const accessibleCopy = [...source.matchAll(/\b(?:aria-label|title|alt|content)="([^"]*)"/g)]
      .map(match => match[1]).filter(value => !/^https?:/i.test(value)).join(' ');
    assert.doesNotMatch(publicText(source) + accessibleCopy, /\b(?:CPU|AWS|GPU|Cognito|Fargate|Amazon S3)\b/i, page);
  }
});

test('AWS browser client can only start a free CPU job', () => {
  const client = read('assets/aws-client.js');
  assert.match(client, /const cpuAnalysisEnabled = config\.cpuAnalysisEnabled === true/);
  assert.match(client, /const ready = Boolean\(backendReady && auth && file && !tooLarge && !busy && !pausedJobId && cpuAnalysisEnabled\)/);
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
