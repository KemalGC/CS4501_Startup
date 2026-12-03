import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { test } from 'node:test';
import { runInNewContext } from 'node:vm';

const source = readFileSync(new URL('../assets/session.js', import.meta.url), 'utf8');
const headerSource = readFileSync(new URL('../assets/account-header.js', import.meta.url), 'utf8');
const AUTH_KEY = 'strokesense-aws-dev-auth';
const VERSION_KEY = 'strokesense-aws-session-version';
const domain = 'https://example.auth.us-east-1.amazoncognito.com';
const baseTime = 1_800_000_000_000;
const jwt = user => 'header.' + Buffer.from(JSON.stringify(user)).toString('base64url') + '.signature';
const idToken = jwt({ sub: 'owner-1', iss: 'https://cognito-idp.us-east-1.amazonaws.com/pool', name: 'Kemal Çortuk', email: 'owner@example.com' });
const auth = (overrides = {}) => ({ accessToken: 'access-one', idToken, refreshToken: 'refresh-one', expiresAt: baseTime + 3_600_000, ...overrides });
const response = (body, status = 200) => ({ ok: status >= 200 && status < 300, status, json: async () => body });
const storage = map => ({
  getItem: key => map.get(key) ?? null,
  setItem: (key, value) => map.set(key, String(value)),
  removeItem: key => map.delete(key)
});

function browser({ local = new Map(), tab = new Map(), fetcher = async () => { throw Error('Unexpected request'); }, blocked = false, locks } = {}) {
  let now = baseTime;
  class Clock extends Date { static now() { return now; } }
  class CustomEvent { constructor(type, init) { this.type = type; this.detail = init?.detail; } }
  const listeners = new Map();
  const events = [];
  const calls = [];
  const navigation = [];
  const localStorage = blocked ? {
    getItem() { throw Error('Blocked storage'); }, setItem() { throw Error('Blocked storage'); }, removeItem() { throw Error('Blocked storage'); }
  } : storage(local);
  const window = {
    STROKESENSE_AWS_CONFIG: { cognitoDomain: domain, cognitoClientId: 'public-client' },
    localStorage, navigator: { locks }, location: {
      pathname: '/feedback/', origin: 'https://strokesense-review.vercel.app',
      replace(value) { navigation.push(value); }
    },
    addEventListener(type, fn) {
      if (!listeners.has(type)) listeners.set(type, []);
      listeners.get(type).push(fn);
    },
    dispatchEvent(event) {
      events.push(event);
      for (const fn of listeners.get(event.type) || []) fn(event);
    }
  };
  const context = {
    window, sessionStorage: storage(tab), URL, URLSearchParams, atob, TextDecoder, Uint8Array,
    Promise, Date: Clock, AbortController, CustomEvent, setTimeout, clearTimeout,
    fetch: async (...args) => { calls.push(args); return fetcher(...args); }
  };
  runInNewContext(source, context);
  return {
    session: window.StrokeSenseSession, window, local, tab, calls, events, context, navigation,
    advance(ms) { now += ms; },
    storageEvent(newValue) { window.dispatchEvent({ type: 'storage', key: AUTH_KEY, newValue }); }
  };
}

test('explicit logout clears local state and ends the hosted session without starting OAuth again', async () => {
  const page = browser();
  await page.session.ready;
  page.session.saveTokens({ access_token: 'access-one', id_token: idToken, refresh_token: 'refresh-one', expires_in: 3600 });
  page.tab.set('strokesense-aws-dev-pkce', 'pending');
  page.session.signOut();
  assert.equal(page.session.get(), null);
  assert.equal(page.local.has(AUTH_KEY), false);
  assert.equal(page.tab.has(AUTH_KEY), false);
  assert.equal(page.tab.has('strokesense-aws-dev-pkce'), false);
  assert.equal(page.navigation.length, 1);
  const logout = new URL(page.navigation[0]);
  assert.equal(logout.origin, domain);
  assert.equal(logout.pathname, '/logout');
  assert.equal(logout.searchParams.get('client_id'), 'public-client');
  assert.equal(logout.searchParams.get('logout_uri'), 'https://strokesense-review.vercel.app/');
  assert.equal(logout.searchParams.has('redirect_uri'), false);
  const reload = browser({ local: page.local, tab: page.tab });
  await reload.session.ready;
  assert.equal(reload.session.get(), null);
  assert.equal(reload.calls.length, 0);
  assert.equal(reload.navigation.length, 0);
});

test('automatic session invalidation does not redirect', async () => {
  const page = browser();
  await page.session.ready;
  page.session.saveTokens({ access_token: 'access-one', id_token: idToken, expires_in: 3600 });
  page.session.invalidate('access-one');
  assert.equal(page.session.get(), null);
  assert.equal(page.navigation.length, 0);
});

test('a remembered account survives a reload or a new tab without a Google redirect or token request', async () => {
  const first = browser();
  await first.session.ready;
  first.session.saveTokens({ access_token: 'access-one', id_token: idToken, refresh_token: 'refresh-one', expires_in: 3600 });
  const reload = browser({ local: first.local });
  await reload.session.ready;
  assert.equal(reload.session.get().accessToken, 'access-one');
  assert.equal(reload.session.user().name, 'Kemal Çortuk');
  assert.equal(reload.session.user().email, 'owner@example.com');
  assert.equal(reload.calls.length, 0);
  assert.equal(JSON.parse(first.local.get(AUTH_KEY)).refreshToken, 'refresh-one');
});

test('legacy tab sessions migrate, but a deliberate sign-out cannot be undone by an old tab mirror', async () => {
  const tab = new Map([[AUTH_KEY, JSON.stringify(auth())]]);
  const migrated = browser({ tab });
  await migrated.session.ready;
  assert.equal(migrated.session.get().accessToken, 'access-one');
  assert.ok(migrated.local.has(AUTH_KEY));
  migrated.session.clear();
  const stale = browser({ local: migrated.local, tab: new Map([[AUTH_KEY, JSON.stringify(auth())]]) });
  await stale.session.ready;
  assert.equal(stale.session.get(), null);
  assert.equal(stale.calls.length, 0);
});

test('expired access renews with the refresh grant, preserving a refresh token omitted by Cognito', async () => {
  const local = new Map([[AUTH_KEY, JSON.stringify(auth({ expiresAt: baseTime - 1 }))]]);
  const page = browser({ local, fetcher: async (url, options) => {
    assert.equal(url, domain + '/oauth2/token');
    assert.equal(options.method, 'POST');
    assert.equal(options.credentials, 'omit');
    assert.equal(options.body.get('grant_type'), 'refresh_token');
    assert.equal(options.body.get('client_id'), 'public-client');
    assert.equal(options.body.get('refresh_token'), 'refresh-one');
    assert.equal(options.body.has('client_secret'), false);
    return response({ access_token: 'access-two', id_token: idToken, expires_in: 3600 });
  } });
  await page.session.ready;
  assert.equal(page.session.get().accessToken, 'access-two');
  assert.equal(page.session.get().refreshToken, 'refresh-one');
  assert.equal(JSON.parse(page.local.get(AUTH_KEY)).accessToken, 'access-two');
  assert.equal(page.events.at(-1).detail.reason, 'refresh');
});

test('concurrent calls share one refresh and keep a rotated refresh token', async () => {
  let resolve;
  const local = new Map([[AUTH_KEY, JSON.stringify(auth({ expiresAt: baseTime - 1 }))]]);
  const page = browser({ local, fetcher: () => new Promise(done => { resolve = done; }) });
  const a = page.session.ensure();
  const b = page.session.ensure();
  await Promise.resolve();
  assert.equal(page.calls.length, 1);
  resolve(response({ access_token: 'new-access', id_token: idToken, refresh_token: 'rotated-refresh', expires_in: 3600 }));
  await Promise.all([a, b, page.session.ready]);
  assert.equal(page.session.get().refreshToken, 'rotated-refresh');
  assert.equal(JSON.parse(local.get(AUTH_KEY)).refreshToken, 'rotated-refresh');
});

test('two tabs serialize rotation and the second uses the newly persisted session', async () => {
  let tail = Promise.resolve();
  const locks = { request(_name, callback) { const result = tail.then(callback); tail = result.catch(() => {}); return result; } };
  const local = new Map([[AUTH_KEY, JSON.stringify(auth({ expiresAt: baseTime - 1 }))]]);
  let requests = 0;
  const fetcher = async () => {
    requests += 1;
    return response({ access_token: 'shared-access', id_token: idToken, refresh_token: 'shared-rotation', expires_in: 3600 });
  };
  const a = browser({ local, locks, fetcher });
  const b = browser({ local, locks, fetcher });
  await Promise.all([a.session.ready, b.session.ready]);
  assert.equal(requests, 1);
  assert.equal(a.session.get().accessToken, 'shared-access');
  assert.equal(b.session.get().accessToken, 'shared-access');
});

test('a temporary network failure retains the session for a later renewal attempt', async () => {
  let offline = true;
  const page = browser({ local: new Map([[AUTH_KEY, JSON.stringify(auth({ expiresAt: baseTime - 1 }))]]), fetcher: async () => {
    if (offline) throw Error('Network unavailable');
    return response({ access_token: 'recovered', id_token: idToken, expires_in: 3600 });
  } });
  await page.session.ready;
  assert.equal(page.session.get(), null);
  assert.equal(JSON.parse(page.local.get(AUTH_KEY)).refreshToken, 'refresh-one');
  offline = false;
  await page.session.ensure();
  assert.equal(page.session.get().accessToken, 'recovered');
});

test('an expired refresh token clears access but preserves the pending job for a new sign-in', async () => {
  const tab = new Map([['strokesense-aws-dev-active-job', 'a'.repeat(32)]]);
  const page = browser({ tab, local: new Map([[AUTH_KEY, JSON.stringify(auth({ expiresAt: baseTime - 1 }))]]),
    fetcher: async () => response({ error: 'invalid_grant' }, 400) });
  await page.session.ready;
  assert.equal(page.session.get(), null);
  assert.equal(page.local.has(AUTH_KEY), false);
  assert.equal(page.tab.has(AUTH_KEY), false);
  assert.equal(page.tab.get('strokesense-aws-dev-active-job'), 'a'.repeat(32));
  assert.equal(page.events.at(-1).detail.reason, 'expired');
});

test('sign-out during an in-flight refresh cannot restore authentication when its response arrives', async () => {
  let resolve;
  const page = browser({ local: new Map([[AUTH_KEY, JSON.stringify(auth({ expiresAt: baseTime - 1 }))]]),
    fetcher: () => new Promise(done => { resolve = done; }) });
  await Promise.resolve();
  page.session.clear();
  resolve(response({ access_token: 'late', id_token: idToken, refresh_token: 'late-refresh', expires_in: 3600 }));
  await page.session.ready;
  assert.equal(page.session.get(), null);
  assert.equal(page.local.has(AUTH_KEY), false);
  assert.equal(page.tab.has(AUTH_KEY), false);
});

test('cross-tab sign-out removes the local mirror, active job, and header identity', async () => {
  const page = browser({ local: new Map([[AUTH_KEY, JSON.stringify(auth())]]),
    tab: new Map([['strokesense-aws-dev-active-job', 'b'.repeat(32)]]) });
  await page.session.ready;
  page.local.delete(AUTH_KEY);
  page.storageEvent(null);
  assert.equal(page.session.get(), null);
  assert.equal(page.tab.has(AUTH_KEY), false);
  assert.equal(page.tab.has('strokesense-aws-dev-active-job'), false);
  assert.equal(page.events.at(-1).detail.signedIn, false);
});

test('a sign-out is observed after waiting for a cross-tab lock even before the storage event', async () => {
  let run;
  const local = new Map([[AUTH_KEY, JSON.stringify(auth({ expiresAt: baseTime - 1 }))]]);
  const locks = { request(_name, callback) { return new Promise(resolve => { run = () => resolve(callback()); }); } };
  const page = browser({ local, locks });
  await Promise.resolve();
  local.delete(AUTH_KEY);
  local.set(VERSION_KEY, '1');
  run();
  await page.session.ready;
  assert.equal(page.session.get(), null);
  assert.equal(page.calls.length, 0);
});

test('blocked persistent storage still allows sign-in and tab refresh through the session fallback', async () => {
  const tab = new Map();
  const page = browser({ blocked: true, tab });
  await page.session.ready;
  page.session.saveTokens({ access_token: 'memory-access', id_token: idToken, refresh_token: 'memory-refresh', expires_in: 3600 });
  assert.equal(page.session.get().accessToken, 'memory-access');
  const reload = browser({ blocked: true, tab });
  await reload.session.ready;
  assert.equal(reload.session.get().accessToken, 'memory-access');
  page.session.clear();
  assert.equal(page.session.get(), null);
  assert.equal(tab.has(AUTH_KEY), false);
});

test('header presents the account name as text, returns sign-in to the current page, and signs out', async () => {
  const page = browser();
  await page.session.ready;
  const elements = new Map();
  class Element {
    constructor() { this.handlers = new Map(); this.attributes = new Map(); this.textContent = ''; this.hidden = false; }
    addEventListener(type, fn) { this.handlers.set(type, fn); }
    setAttribute(key, value) { this.attributes.set(key, value); }
    removeAttribute(key) { this.attributes.delete(key); }
  }
  page.context.document = { getElementById(id) {
    if (!elements.has(id)) elements.set(id, new Element());
    return elements.get(id);
  } };
  runInNewContext(headerSource, page.context);
  assert.equal(elements.get('site-sign-in').href, '/demos/?login=feedback');
  assert.equal(elements.get('site-signed-in').hidden, true);
  assert.equal(elements.get('site-account-status').hidden, true);
  page.session.saveTokens({ access_token: 'user-access', id_token: jwt({ sub: 'owner-2', name: '<img onerror=alert(1)>', email: 'member@example.com' }), expires_in: 3600 });
  assert.equal(elements.get('site-account-name').textContent, '<img onerror=alert(1)>');
  assert.equal(elements.get('site-sign-in').hidden, true);
  assert.equal(elements.get('site-signed-in').hidden, false);
  assert.equal(elements.get('site-account-status').hidden, false);
  elements.get('site-sign-out').handlers.get('click')();
  assert.equal(page.session.get(), null);
  assert.equal(elements.get('site-account-name').textContent, '');
  assert.equal(elements.get('site-signed-in').hidden, true);
  assert.equal(elements.get('site-account-status').hidden, true);
});


test('display name survives reload, is scoped to stable account identity, and can reset', async () => {
  const first = browser();
  await first.session.ready;
  first.session.saveTokens({access_token:'one',id_token:idToken,expires_in:3600});
  const owner = first.session.identity();
  first.session.setDisplayName('  New   display name  ');
  assert.equal(first.session.user().name,'New display name');
  assert.equal(first.session.identity(),owner);
  assert.equal(first.session.user().email,'owner@example.com');
  assert.equal(first.session.displayNameCooldownMs(),600000);
  assert.equal(first.session.setDisplayName('New display name'),false,'unchanged save is not a new change');
  assert.throws(()=>first.session.setDisplayName('Too soon'),/600 seconds/);
  assert.throws(()=>first.session.setDisplayName(null),/600 seconds/);
  assert.throws(()=>first.session.setDisplayName('  '),/1–60/);
  assert.throws(()=>first.session.setDisplayName('a'.repeat(61)),/1–60/);
  assert.throws(()=>first.session.setDisplayName('bad\nname'),/1–60/);
  const second = browser({local:first.local});
  await second.session.ready;
  assert.equal(second.session.user().name,'New display name');
  second.session.saveTokens({access_token:'two',id_token:jwt({sub:'owner-2',name:'Other account'}),expires_in:3600});
  assert.equal(second.session.user().name,'Other account');
  second.session.saveTokens({access_token:'three',id_token:idToken,expires_in:3600});
  assert.equal(second.session.user().name,'New display name');
  assert.equal(second.session.displayNameCooldownMs(),600000);
  second.advance(599999);
  assert.equal(second.session.displayNameCooldownMs(),1);
  assert.throws(()=>second.session.setDisplayName(null),/1 seconds/);
  second.advance(1);
  assert.equal(second.session.displayNameCooldownMs(),0);
  assert.equal(second.session.setDisplayName(null),true);
  assert.equal(second.session.user().name,'Kemal Çortuk');
  assert.equal(second.session.displayNameCooldownMs(),600000);
  assert.throws(()=>second.session.setDisplayName('Too soon after reset'),/600 seconds/);
  second.advance(600000);
  assert.equal(second.session.setDisplayName('Third name'),true);
  assert.equal(second.session.user().name,'Third name');
  second.session.clear();
  assert.throws(()=>second.session.setDisplayName('No account'),/Sign in again/);
});


test('legacy display names are preserved and the first new change starts a browser/account-scoped cooldown', async () => {
  const page = browser();
  await page.session.ready;
  page.session.saveTokens({access_token:'one',id_token:idToken,expires_in:3600});
  const identity = page.session.identity();
  const key = 'strokesense.display-name.v1.' + encodeURIComponent(domain + '/public-client/' + identity);
  page.local.set(key,'Previously saved name');
  assert.equal(page.session.user().name,'Previously saved name');
  assert.equal(page.session.displayNameCooldownMs(),0);
  assert.equal(page.session.setDisplayName('Next name'),true);
  page.session.clear();
  page.session.saveTokens({access_token:'again',id_token:idToken,expires_in:3600});
  assert.equal(page.session.displayNameCooldownMs(),600000);
  assert.throws(()=>page.session.setDisplayName('No bypass'),/600 seconds/);
});

test('a clock moved backwards after a name change never locks editing for longer than one cooldown', async () => {
  const page = browser();
  await page.session.ready;
  page.session.saveTokens({access_token:'one',id_token:idToken,expires_in:3600});
  assert.equal(page.session.setDisplayName('Named on a fast clock'),true);
  page.advance(-3 * 24 * 60 * 60 * 1000);
  assert.equal(page.session.displayNameCooldownMs(),600000);
  assert.throws(()=>page.session.setDisplayName('Too soon'),/600 seconds/);
});

test('header initials keep whole emoji and astral characters from editable names', async () => {
  const page = browser();
  await page.session.ready;
  const elements = new Map();
  class Element {
    constructor() { this.handlers = new Map(); this.attributes = new Map(); this.textContent = ''; this.hidden = false; }
    addEventListener(type, fn) { this.handlers.set(type, fn); }
    setAttribute(key, value) { this.attributes.set(key, value); }
    removeAttribute(key) { this.attributes.delete(key); }
  }
  page.context.document = { getElementById(id) {
    if (!elements.has(id)) elements.set(id, new Element());
    return elements.get(id);
  } };
  runInNewContext(headerSource, page.context);
  page.session.saveTokens({access_token:'one',id_token:idToken,expires_in:3600});
  page.session.setDisplayName('🚣 𝒩ate');
  const initials = elements.get('site-account-avatar').textContent;
  assert.equal(initials, '🚣𝒩');
  assert.ok(!/[\uD800-\uDFFF]/u.test(initials.replace(/\p{Extended_Pictographic}|𝒩/gu, '')), 'no lone surrogate halves');
});

test('the profile dialog reopens, shows a countdown, unlocks, and can save repeatedly', async () => {
  const page = browser();
  await page.session.ready;
  page.session.saveTokens({access_token:'one',id_token:idToken,expires_in:3600});
  const elements = new Map();
  class Element {
    constructor() { this.handlers=new Map(); this.attributes=new Map(); this.textContent=''; this.hidden=false; this.open=false; }
    addEventListener(type, fn) { this.handlers.set(type,fn); }
    setAttribute(key,value) { this.attributes.set(key,value); }
    removeAttribute(key) { this.attributes.delete(key); }
    showModal() { assert.equal(this.open,false); this.open=true; }
    close() { this.open=false; this.handlers.get('close')?.(); }
    focus() {}
    select() {}
  }
  const el = id => {
    if (!elements.has(id)) elements.set(id,new Element());
    return elements.get(id);
  };
  let timer = null;
  page.context.document = { getElementById: el };
  page.context.setTimeout = fn => { timer=fn; return 1; };
  page.context.clearTimeout = () => { timer=null; };
  runInNewContext(headerSource,page.context);
  const name=el('site-account-name'), dialog=el('site-profile-dialog'), input=el('site-profile-name'),
    submit=el('site-profile-form').handlers.get('submit'), save=el('site-profile-save'), reset=el('site-profile-reset'),
    notice=el('site-profile-cooldown');
  // The display name is not coupled to analysis activity.
  page.window.StrokeSenseHeader.setBusy(true);
  assert.equal(name.disabled,false);
  name.handlers.get('click')();
  assert.equal(dialog.open,true);
  input.value='First new name';
  submit({preventDefault(){}});
  assert.equal(dialog.open,false);
  assert.equal(name.textContent,'First new name');
  name.handlers.get('click')();
  assert.equal(dialog.open,true);
  assert.equal(save.disabled,true);
  assert.equal(reset.disabled,true);
  assert.equal(input.disabled,true);
  assert.match(notice.textContent,/10:00/);
  page.advance(599000);
  timer();
  assert.match(notice.textContent,/0:01/);
  page.advance(1000);
  timer();
  assert.equal(save.disabled,false);
  assert.equal(reset.disabled,false);
  assert.equal(input.disabled,false);
  assert.match(notice.textContent,/now/);
  input.value='Second new name';
  submit({preventDefault(){}});
  assert.equal(name.textContent,'Second new name');
  assert.equal(dialog.open,false);
  name.handlers.get('click')();
  assert.match(notice.textContent,/10:00/);
  dialog.close();
  assert.equal(timer,null);
});
