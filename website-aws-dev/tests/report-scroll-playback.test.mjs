import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { runInNewContext } from 'node:vm';
import { test } from 'node:test';

const page = readFileSync(new URL('../demos/index.html', import.meta.url), 'utf8');
const client = readFileSync(new URL('../assets/aws-client.js', import.meta.url), 'utf8');
const recent = readFileSync(new URL('../assets/recent-analyses.js', import.meta.url), 'utf8');
const CSS = readFileSync(new URL('../assets/aws-dev.css', import.meta.url), 'utf8');
const frames = readFileSync(new URL('../assets/report-frame.js', import.meta.url), 'utf8');
const video = readFileSync(new URL('../assets/report-media.js', import.meta.url), 'utf8');

test('both embedded report views expand into the page without nested scrolling', () => {
  assert.match(page, /src="\/assets\/report-frame\.js"/);
  assert.match(page, /sandbox="allow-same-origin" scrolling="no"/);
  assert.match(client, /StrokeSenseAutoReportFrame\?\.attach\(ui\.reportFrame\)/);
  assert.match(recent, /StrokeSenseAutoReportFrame\?\.attach\(frame\)/);
  assert.match(recent, /setAttribute\('sandbox', 'allow-same-origin'\)/);
  assert.match(CSS, /\.aws-history-report-frame \{[^}]*max-height: none/);
  assert.match(CSS, /\.aws-report-preview iframe \{[^}]*max-height: none/);
  assert.doesNotMatch(page, /sandbox="[^"]*allow-scripts/);
  assert.doesNotMatch(recent, /setAttribute\('sandbox', 'allow-scripts'\)/);
});

test('report frame measures content and responds to expanding report details', () => {
  const handlers = {};
  const document = {
    documentElement: { scrollHeight: 1150, offsetHeight: 1100, style: {} },
    body: { scrollHeight: 1200, offsetHeight: 1180, style: {}, getBoundingClientRect() { return { height: this.scrollHeight }; } },
    images: [],
    addEventListener(type, callback) { handlers['doc:' + type] = callback; }
  };
  const frame = {
    attributes: {}, style: {}, contentDocument: document,
    setAttribute(name, value) { this.attributes[name] = value; },
    addEventListener(name, callback) { handlers[name] = callback; }
  };
  const win = {};
  runInNewContext(frames, {
    window: win, WeakSet, ResizeObserver: class {
      observe() {}
      disconnect() {}
    },
    requestAnimationFrame: callback => callback(), Number, Math
  });
  win.StrokeSenseAutoReportFrame.attach(frame);
  assert.equal(frame.attributes.sandbox, 'allow-same-origin');
  assert.equal(frame.attributes.scrolling, 'no');
  handlers.load();
  assert.equal(frame.style.height, '1208px');
  document.body.scrollHeight = 2400;
  handlers['doc:toggle']();
  assert.equal(frame.style.height, '2408px');
});

test('report sizing ignores the viewport floor, stabilizes, and shrinks after collapse', () => {
  const handlers = {};
  let observed = 0;
  let resize;
  let intrinsicHeight = 500;
  let writes = 0;
  let height = '';
  const doc = {
    URL: 'about:blank',
    documentElement: { style: {} },
    body: {
      style: {}, childElementCount: 0, textContent: '',
      getBoundingClientRect() { return { height: intrinsicHeight }; }
    },
    images: [],
    addEventListener(name, callback) { handlers['doc:' + name] = callback; }
  };
  const frame = {
    style: { get height() { return height; }, set height(value) { height = value; writes += 1; } },
    contentDocument: doc, setAttribute() {},
    addEventListener(name, callback) { handlers[name] = callback; }
  };
  Object.defineProperty(doc.documentElement, 'scrollHeight', {
    get: () => Math.max(Number.parseFloat(height) || 0, intrinsicHeight)
  });
  Object.defineProperty(doc.documentElement, 'offsetHeight', {
    get: () => Math.max(Number.parseFloat(height) || 0, intrinsicHeight)
  });
  Object.defineProperty(doc.body, 'scrollHeight', {
    get: () => Math.max(Number.parseFloat(height) || 0, intrinsicHeight)
  });
  const window = {};
  runInNewContext(frames, {
    window, WeakSet, Map, Number, Math,
    ResizeObserver: class {
      constructor(callback) { resize = callback; }
      observe() { observed += 1; }
      disconnect() {}
    },
    requestAnimationFrame: callback => callback()
  });
  window.StrokeSenseAutoReportFrame.attach(frame);
  assert.equal(frame.style.height, '720px', 'an empty pre-srcdoc document retains the fallback');
  assert.equal(observed, 0, 'do not observe the empty about:blank viewport');
  doc.URL = 'about:srcdoc';
  doc.body.childElementCount = 3;
  handlers.load();
  assert.equal(frame.style.height, '508px');
  assert.equal(observed, 1, 'only intrinsic body content needs observing');
  const stableWrites = writes;
  for (let i = 0; i < 10; i += 1) resize();
  assert.equal(frame.style.height, '508px');
  assert.equal(writes, stableWrites, 'unchanged observer notifications must not grow or rewrite the height');
  intrinsicHeight = 1800;
  handlers['doc:toggle']();
  assert.equal(frame.style.height, '1808px');
  intrinsicHeight = 500;
  handlers['doc:toggle']();
  assert.equal(frame.style.height, '508px', 'collapsed content must shrink despite the old tall viewport');
  for (let i = 0; i < 10; i += 1) resize();
  assert.equal(frame.style.height, '508px');
});

test('embedded reports inherit the current site theme and update without replacing report content', () => {
  const handlers = new Map();
  const palettes = {
    dark: { '--ink': '#f2f7ff', '--muted': '#b2c6dd', '--surface': '#132e52', '--soft': '#0e2748', '--line': '#2e4c71' },
    light: { '--ink': '#07234a', '--muted': '#536780', '--surface': '#ffffff', '--soft': '#edf4fb', '--line': '#dce6f0' }
  };
  const site = {
    documentElement: { dataset: { theme: 'dark' } }, body: {},
    addEventListener(name, callback) { handlers.set('site:' + name, callback); }
  };
  function reportDocument() {
    const properties = new Map();
    const doc = {
      documentElement: { scrollHeight: 1100, offsetHeight: 1100, style: {
        setProperty(name, value) { properties.set(name, value); }
      } },
      body: { scrollHeight: 1200, offsetHeight: 1200, style: {}, reportText: 'Stroke rate 28 spm',
        getBoundingClientRect() { return { height: this.scrollHeight }; } },
      head: { children: [], appendChild(child) { this.children.push(child); } },
      images: [{ src: 'data:image/png;base64,unchanged-chart', addEventListener() {} }],
      createElement(tag) { return { tagName: tag, ownerDocument: doc, setAttribute() {}, textContent: '' }; },
      addEventListener(name, callback) { handlers.set('report:' + name, callback); }
    };
    return { doc, properties };
  }
  const first = reportDocument();
  const frame = {
    isConnected: true, style: {}, attributes: {}, contentDocument: first.doc,
    setAttribute(name, value) { this.attributes[name] = value; },
    addEventListener(name, callback) { handlers.set('frame:' + name, callback); }
  };
  const window = {};
  runInNewContext(frames, {
    window, document: site, WeakSet, Map, Number, Math,
    getComputedStyle(element) {
      return element === site.documentElement
        ? { getPropertyValue: name => palettes[site.documentElement.dataset.theme][name] }
        : { fontFamily: '"Plus Jakarta Sans", sans-serif' };
    },
    requestAnimationFrame: callback => callback()
  });
  window.StrokeSenseAutoReportFrame.attach(frame);
  assert.equal(first.properties.get('--ink'), palettes.dark['--ink']);
  assert.equal(first.properties.get('--card'), palettes.dark['--surface']);
  assert.equal(first.properties.get('--bg'), palettes.dark['--soft']);
  assert.equal(first.doc.documentElement.style.colorScheme, 'dark');
  assert.equal(first.doc.body.style.fontFamily, '"Plus Jakarta Sans", sans-serif');
  assert.equal(frame.style.background, 'transparent');
  assert.equal(frame.style.height, '1208px');
  assert.equal(first.doc.head.children.length, 1);
  const themeCss = first.doc.head.children[0].textContent;
  assert.match(themeCss, /html, body \{ background: transparent !important/);
  assert.match(themeCss, /\.top h1, \.top b, \.cue, \.lede \{ color: var\(--ink\)/);
  assert.match(themeCss, /\.kpis div span, \.m span, \.pct, figcaption, footer \{ font-size: 14px/);
  assert.match(themeCss, /body > section\[style\] \{ background: var\(--card\) !important; color: var\(--ink\); border-color: var\(--line\) !important;/,
    'legacy validation cards must override their inline pale surface as well as inheriting theme text');
  assert.match(themeCss, /\.llm-coaching \{ background: var\(--bg\); color: var\(--ink\);/,
    'coaching notes must use paired theme surface and text colors');
  assert.match(themeCss, /\.llm-provenance \{ color: var\(--muted\);/);
  assert.doesNotMatch(themeCss, /(?:filter|opacity|img|display:\s*none)/);
  assert.doesNotMatch(themeCss, /\.score|\.charts|\.sync|\.shots|\.fault-photo/,
    'the theme adapter must not recolor measured scores, plots, or source imagery');

  site.documentElement.dataset.theme = 'light';
  first.doc.body.scrollHeight = 1400;
  handlers.get('site:strokesense:theme-changed')();
  assert.equal(first.properties.get('--ink'), palettes.light['--ink']);
  assert.equal(first.properties.get('--muted'), palettes.light['--muted']);
  assert.equal(first.properties.get('--card'), palettes.light['--surface']);
  assert.equal(first.properties.get('--bg'), palettes.light['--soft']);
  assert.equal(first.properties.get('--line'), palettes.light['--line']);
  assert.equal(first.doc.documentElement.style.colorScheme, 'light');
  assert.equal(frame.style.height, '1408px');
  assert.equal(first.doc.head.children.length, 1, 'theme changes reuse the existing presentation style');
  assert.equal(first.doc.body.reportText, 'Stroke rate 28 spm');
  assert.equal(first.doc.images[0].src, 'data:image/png;base64,unchanged-chart');

  const next = reportDocument();
  frame.contentDocument = next.doc;
  handlers.get('frame:load')();
  assert.equal(next.properties.get('--card'), palettes.light['--surface']);
  assert.equal(next.doc.head.children.length, 1);
  site.documentElement.dataset.theme = 'dark';
  handlers.get('site:strokesense:theme-changed')();
  assert.equal(next.properties.get('--card'), palettes.dark['--surface']);
  assert.equal(next.doc.documentElement.style.colorScheme, 'dark');
  assert.equal(frame.attributes.sandbox, 'allow-same-origin');
  assert.equal(frame.attributes.scrolling, 'no');
});

test('video player provides explicit refresh and a signed S3 download fallback', () => {
  assert.match(page, /id="annotated-video-refresh"/);
  assert.match(page, /id="annotated-video-link"/);
  assert.match(video, /refreshAnnotatedVideo/);
  assert.match(video, /addEventListener\('error'/);
  assert.match(video, /hasPrivateMediaSignature\(url\)/);
  assert.match(video, /setVideoLink\(payload\.video_url, payload\.expires_in\)/);
  assert.match(video, /No annotated video was saved/);
  assert.doesNotMatch(video, /innerHTML\s*=/);
});
