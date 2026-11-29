import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { test } from 'node:test';
import { runInNewContext } from 'node:vm';

const source = readFileSync(new URL('../assets/public-sample-report.js', import.meta.url), 'utf8');
const page = readFileSync(new URL('../demos/index.html', import.meta.url), 'utf8');

function element() {
  return {
    hidden: true, disabled: false, attrs: {}, callbacks: {},
    addEventListener(name, fn) { this.callbacks[name] = fn; },
    removeAttribute(name) { delete this.attrs[name]; },
    setAttribute(name, value) { this.attrs[name] = value; },
    scrollIntoView() {},
    set src(value) { this.attrs.src = value; },
    get src() { return this.attrs.src; }
  };
}
function harness(manifest, responseOk = true) {
  const ids = ['public-sample-ready','public-sample-analyze','public-sample-results',
    'public-sample-annotated','public-sample-report-frame'];
  const nodes = Object.fromEntries(ids.map(id => [id, element()]));
  const fetches = [];
  runInNewContext(source, {
    document: { getElementById: id => nodes[id] },
    window: {},
    fetch: async (url, options) => {
      fetches.push({url,options});
      return {ok:responseOk,status:responseOk?200:404,text:async()=>JSON.stringify(manifest)};
    }
  });
  const flush = async () => { for(let i=0;i<10;i++)await Promise.resolve(); };
  return {nodes,fetches,flush};
}
const valid = {
  version:1,
  source_sha256:'05f0e673576a0ceb1f37eb83ca4a31ab9a0645f3535dc8432f0b56cb4a74186b',
  clip_seconds:20, mode:'precomputed-full-result', fresh_tail_seconds_at_build:4,
  report_sha256:'a'.repeat(64),annotated_sha256:'b'.repeat(64)
};

test('missing artifact bundle never advertises a guest analysis',async()=>{
  const app=harness(valid,false);
  await app.flush();
  assert.equal(app.nodes['public-sample-ready'].hidden,true);
  assert.equal(app.fetches.length,1);
});

test('only valid same-clip artifacts enable a guest report',async()=>{
  const app=harness(valid);
  await app.flush();
  assert.equal(app.nodes['public-sample-ready'].hidden,false);
  await app.nodes['public-sample-analyze'].callbacks.click();
  assert.equal(app.nodes['public-sample-results'].hidden,false);
  assert.equal(app.nodes['public-sample-annotated'].src,'/sample-media/public-results/annotated.mp4');
  assert.equal(app.nodes['public-sample-report-frame'].src,'/sample-media/public-results/report.html');
  for(const request of app.fetches) {
    assert.equal(request.url,'/sample-media/public-results/manifest.json');
    assert.equal(request.options.credentials,'same-origin');
    assert.equal(request.options.redirect,'error');
    assert.equal(request.options.headers,undefined,'guest report never uses account tokens');
  }
});

test('unrelated video identity or unverified report cannot appear',async()=>{
  for(const data of [{...valid,source_sha256:'0'.repeat(64)},{...valid,mode:'not-measured'},{...valid,report_sha256:'missing'}]) {
    const app=harness(data);
    await app.flush();
    assert.equal(app.nodes['public-sample-ready'].hidden,true);
  }
});
test('guest report is isolated from personal video and retains sandbox',()=>{
  assert.match(page,/id="public-sample-analyze"/);
  assert.match(page,/id="public-sample-report-frame"[^>]*sandbox="allow-same-origin"/);
  assert.match(page,/id="local-preview"/);
  assert.match(page,/\/assets\/public-sample-report\.js/);
});
