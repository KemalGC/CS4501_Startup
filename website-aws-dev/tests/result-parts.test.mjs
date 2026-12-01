import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { test } from 'node:test';
const read = p => readFileSync(new URL('../' + p, import.meta.url), 'utf8');
const html = read('demos/index.html');
test('both demo and private result have three independent native disclosures', () => {
  for (const id of ['guest-video-part', 'guest-frames-part', 'guest-demo-preview',
    'private-video-part', 'private-frames-part', 'report-preview']) {
    const pattern = new RegExp('<details\\b[^>]*\\bid="' + id + '"[^>]*>\\s*<summary\\b');
    assert.match(html, pattern, id);
    const tag = html.match(new RegExp('<details\\b[^>]*\\bid="' + id + '"[^>]*>'))[0];
    assert.doesNotMatch(tag, /\bname=/, 'opening one section must not close another');
  }
  assert.match(html, /id="guest-video-part" open/);
  assert.match(html, /id="private-video-part" open/);
  assert.match(html, /id="guest-rower-media-tabs"/);
  assert.match(html, /id="guest-rower-media-scroll"/);
  assert.match(html, /id="guest-demo-frame"[^>]*sandbox="allow-same-origin"/);
  assert.match(html, /id="report-frame"[^>]*sandbox="allow-same-origin"/);
});
test('guest gallery extracts bounded embedded raster images without inserting report markup', () => {
  const viewer = read('assets/report-media.js');
  assert.match(viewer, /function renderGuestFrames\(reportDocument\)/);
  assert.match(viewer, /extractLegacyReportFrames\(reportDocument\?\.report_html, reportDocument\?\.metrics\?\.rowers\)/);
  assert.doesNotMatch(viewer, /innerHTML\s*=/);
  assert.match(read('assets/guest-demo.js'), /StrokeSenseGuestFrames\?\.render\(report\)/);
  assert.match(read('assets/report-frame.js'), /disclosure\?\.addEventListener\('toggle'/);
});
