import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { test } from 'node:test';
import vm from 'node:vm';

const read = path => readFileSync(new URL('../' + path, import.meta.url), 'utf8');
const source = read('assets/site.js');
const key = 'strokesense-color-theme-v2';
const oldKey = 'strokesense-color-theme';

function boot(storage = new Map(), { unavailable = false, initial = 'dark' } = {}) {
  const handlers = new Map();
  const label = { textContent: '' };
  const icon = { textContent: '' };
  const attributes = new Map();
  const changes = [];
  const toggle = {
    querySelector: selector => selector === '.theme-label' ? label : icon,
    setAttribute: (k, v) => attributes.set(k, v),
    addEventListener: (name, callback) => handlers.set('toggle:' + name, callback)
  };
  const document = {
    documentElement: { dataset: { theme: initial } },
    querySelector: selector => selector === '[data-theme-toggle]' ? toggle : null,
    getElementById: () => null,
    addEventListener: (name, callback) => handlers.set(name, callback),
    dispatchEvent: event => changes.push(event.detail.theme)
  };
  const window = {
    localStorage: {
      getItem(k) { if (unavailable) throw Error('storage denied'); return storage.get(k) ?? null; },
      setItem(k, v) { if (unavailable) throw Error('storage denied'); storage.set(k, v); }
    }
  };
  class CustomEvent { constructor(type, options) { this.type = type; this.detail = options.detail; } }
  vm.runInNewContext(source, { document, window, CustomEvent });
  // The theme must be established immediately, before DOMContentLoaded.
  const initialTheme = document.documentElement.dataset.theme;
  handlers.get('DOMContentLoaded')();
  return { initialTheme, theme: () => document.documentElement.dataset.theme,
    click: () => handlers.get('toggle:click')(), label, icon, attributes, changes };
}

test('dark defaults immediately for new visits, old preferences, and unavailable storage', () => {
  for (const [storage, options] of [
    [new Map(), {}],
    [new Map([[oldKey, 'light']]), {}],
    [new Map([[key, 'invalid']]), {}],
    [new Map([[key, 'light']]), { unavailable: true }],
  ]) {
    const page = boot(storage, { initial: 'light', ...options });
    assert.equal(page.initialTheme, 'dark');
    assert.equal(page.label.textContent, 'Light mode');
    assert.equal(page.attributes.get('aria-label'), 'Switch to light mode');
  }
});

test('explicit light and dark choices survive reloads and remain switchable', () => {
  const storage = new Map([[oldKey, 'light']]);
  let page = boot(storage);
  page.click();
  assert.equal(page.theme(), 'light');
  assert.equal(storage.get(key), 'light');
  assert.deepEqual(page.changes, ['light']);
  assert.equal(page.attributes.get('aria-label'), 'Switch to dark mode');
  page = boot(storage);
  assert.equal(page.initialTheme, 'light');
  page.click();
  assert.equal(storage.get(key), 'dark');
  assert.equal(boot(storage).initialTheme, 'dark');
});

test('every AWS HTML page has dark initial markup and theme initialization before CSS', () => {
  for (const path of ['index.html', 'demos/index.html', 'feedback/index.html', 'library/index.html', 'admin/index.html', 'study/index.html']) {
    const html = read(path);
    assert.match(html, /<html[^>]*data-theme="dark"/);
    const script = html.indexOf('src="/assets/site.js"');
    const css = html.indexOf('href="/assets/site.css"');
    assert.ok(script >= 0 && css > script, path + ' must initialize theme before CSS');
  }
  assert.match(read('assets/site.css'), /html:not\(\[data-theme="light"\]\)\s*\{\s*color-scheme:\s*dark/);
});

test('light mode gives the footer, solid header, and feature card light surfaces', () => {
  const css = read('assets/site.css');
  for (const selector of ['.site-footer', '.site-header.solid', '.feature-card:nth-child(2)']) {
    const rule = 'html[data-theme="light"] ' + selector + ' {';
    const start = css.indexOf(rule);
    assert.ok(start >= 0, selector + ' must have a light-mode rule');
    const body = css.slice(start + rule.length, css.indexOf('}', start));
    assert.ok(body.includes('background: var(--surface);'));
    assert.ok(body.includes('color: var(--ink);'));
  }
});
