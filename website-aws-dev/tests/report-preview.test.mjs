import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import test from 'node:test';

const configuration = JSON.parse(readFileSync(new URL('../vercel.json', import.meta.url), 'utf8'));
const policy = configuration.headers.find(item => item.source === '/(.*)')
  .headers.find(item => item.key === 'Content-Security-Policy').value;
const dashboard = readFileSync(new URL('../demos/index.html', import.meta.url), 'utf8');
const client = readFileSync(new URL('../assets/aws-client.js', import.meta.url), 'utf8');

test('staging CSP permits the sandboxed report frame and inline report styles', () => {
  assert.match(policy, /(?:^|;\s*)frame-src 'self'(?:;|$)/);
  assert.match(policy, /(?:^|;\s*)style-src [^;]*'unsafe-inline'/);
  assert.match(policy, /(?:^|;\s*)script-src 'self'(?: https:\/\/va\.vercel-scripts\.com)?(?:;|$)/);
  assert.match(policy, /(?:^|;\s*)frame-ancestors 'none'(?:;|$)/);
  assert.match(dashboard, /<iframe[^>]*\bsandbox="allow-same-origin"/);
  assert.doesNotMatch(dashboard, /sandbox="[^"]*allow-scripts/);
});

test('report preview requires matching schema/job, keeps its frame sandboxed', () => {
  assert.match(client, /document\.schema_version !== 'strokesense-' \+ reportTier \+ '-report-v1'/);
  assert.match(client, /document\.job_id !== jobId/);
  assert.match(client, /ui\.reportFrame\.srcdoc = document\.report_html/);
  assert.match(client, /new Blob\(\[document\.report_html\]/);
  assert.match(client, /ui\.download\.click\(\)/);
  assert.doesNotMatch(dashboard, /sandbox="[^"]*allow-scripts/);
});

test('the real annotated player and frame gallery precede the written technique report', () => {
  const media = dashboard.indexOf('id="report-media"');
  const player = dashboard.indexOf('id="annotated-video"');
  const frames = dashboard.indexOf('id="rower-media-tabs"');
  const report = dashboard.indexOf('id="report-preview"');
  assert.ok(media > 0 && player > media && frames > player && report > frames);
  assert.equal((dashboard.match(/id="annotated-video"/g) || []).length, 1,
    'use the owner-authorized player rather than duplicating a stale video URL');
  assert.ok(dashboard.indexOf('id="download-report"') < player, 'the report download stays available above both views');
});


test('the analyzer offers HTML technique-report downloads only, never raw data links', () => {
  assert.doesNotMatch(dashboard, /Download (?:sample )?report data/i);
  assert.match(dashboard, /id="guest-demo-download"[^>]*hidden>Download technique report \(HTML\)/);
  assert.match(dashboard, /id="download-report"[^>]*hidden>Download technique report \(HTML\)/);
  assert.doesNotMatch(client, /ui\.download\.href\s*=\s*report\.download_url/);
});
