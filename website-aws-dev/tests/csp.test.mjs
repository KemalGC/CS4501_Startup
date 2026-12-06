import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { test } from 'node:test';
import vm from 'node:vm';

const root = new URL('../', import.meta.url);
const pages = ['index.html', 'demos/index.html', 'library/index.html', 'feedback/index.html', 'admin/index.html', 'study/index.html'];
const config = JSON.parse(readFileSync(new URL('vercel.json', root), 'utf8'));
const csp = config.headers.flatMap(rule => rule.headers).find(header => header.key === 'Content-Security-Policy').value;
const scriptPolicy = csp.split(';').find(directive => directive.trim().startsWith('script-src '));
const bootstrap = readFileSync(new URL('assets/analytics.js', root), 'utf8');

test('every page uses scripts compatible with the strict deployed content security policy', () => {
  assert.match(scriptPolicy, /'self'/);
  assert.doesNotMatch(scriptPolicy, /'unsafe-inline'|'unsafe-eval'/);
  for (const page of pages) {
    const html = readFileSync(new URL(page, root), 'utf8');
    for (const [, attributes, code] of html.matchAll(/<script\b([^>]*)>([\s\S]*?)<\/script>/gi)) {
      // Non-executable data blocks do not require script-src permission.
      if (/\btype\s*=\s*["']application\/(?:ld\+)?json["']/i.test(attributes)) continue;
      assert.equal(code.trim(), '', `${page} includes executable inline code blocked by script-src`);
      assert.match(attributes, /\bsrc\s*=\s*["']\/(?!\/)/, `${page} must load executable scripts from this origin`);
    }
  }
});

test('analytics initializes its queue before the deferred Vercel script on every instrumented page', () => {
  for (const page of pages.filter(page => page !== 'study/index.html')) {
    const html = readFileSync(new URL(page, root), 'utf8');
    const insights = html.indexOf('<script defer src="/_vercel/insights/script.js"></script>');
    assert.ok(insights >= 0, `${page} must retain the Vercel insights script`);
    const queue = html.indexOf('<script src="/assets/analytics.js" defer></script>');
    assert.ok(queue >= 0 && queue < insights, `${page} must initialize analytics before insights`);
  }
  const window = {};
  vm.runInNewContext(bootstrap, { window });
  window.va('event', { name: 'test' });
  assert.equal(window.vaq.length, 1);
  assert.equal(window.vaq[0][0], 'event');
  assert.equal(window.vaq[0][1].name, 'test');
  const initialized = window.va;
  vm.runInNewContext(bootstrap, { window });
  assert.equal(window.va, initialized);
  assert.equal(window.vaq.length, 1);
});
