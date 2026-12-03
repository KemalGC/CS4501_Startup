/* Shared Cognito session. PKCE secrets stay in the current tab; only the
 * authenticated session is remembered on this device. AWS validates access. */
(() => {
  'use strict';
  const AUTH_KEY = 'strokesense-aws-dev-auth';
  const STORAGE_VERSION_KEY = 'strokesense-aws-session-version';
  const config = window.STROKESENSE_AWS_CONFIG || {};
  const clientId = typeof config.cognitoClientId === 'string' ? config.cognitoClientId.trim() : '';
  let domain = '';
  try { const url = new URL(config.cognitoDomain); if (url.protocol === 'https:') domain = url.origin; } catch (_) {}
  const audience = domain + '/' + clientId;
  let generation = 0;
  let refreshing = null;
  let memory = null;
  let durable = false;

  function parse(value) {
    try {
      const auth = JSON.parse(value || 'null');
      return auth && typeof auth.accessToken === 'string' && auth.accessToken &&
        Number.isFinite(auth.expiresAt) && (!auth.audience || auth.audience === audience)
        ? Object.freeze(auth) : null;
    } catch (_) { return null; }
  }
  function store(auth) {
    const value = JSON.stringify(auth);
    // A tab-local mirror supports older views and browsers that block durable
    // storage. A successful local write is the canonical cross-tab session.
    try { sessionStorage.setItem(AUTH_KEY, value); } catch (_) {}
    try {
      window.localStorage.setItem(AUTH_KEY, value);
      window.localStorage.setItem(STORAGE_VERSION_KEY, '1');
      durable = true;
    } catch (_) { durable = false; /* In-memory and session fallback remain usable. */ }
  }
  try {
    memory = parse(window.localStorage.getItem(AUTH_KEY));
    durable = Boolean(memory);
    if (!memory && !window.localStorage.getItem(STORAGE_VERSION_KEY)) {
      memory = parse(sessionStorage.getItem(AUTH_KEY));
      if (memory) store(memory);
    }
  } catch (_) {
    try { memory = parse(sessionStorage.getItem(AUTH_KEY)); } catch (_) {}
  }
  function get() { return memory && memory.expiresAt > Date.now() + 15_000 ? memory : null; }
  function claims(auth = memory) {
    try {
      const encoded = auth?.idToken?.split('.')[1]?.replace(/-/g, '+').replace(/_/g, '/');
      const raw = atob(encoded || '');
      const json = typeof TextDecoder === 'function'
        ? new TextDecoder().decode(Uint8Array.from(raw, character => character.charCodeAt(0))) : raw;
      const value = JSON.parse(json);
      return value && typeof value === 'object' ? value : {};
    } catch (_) { return {}; }
  }
  // A display preference is not an identity claim or permission. Key it
  // to the stable Cognito subject and client, never email or access token.
  const DISPLAY_NAME_COOLDOWN_MS = 10 * 60 * 1000;
  function profileKey() {
    const auth = get();
    const value = claims(auth);
    return auth && typeof value.sub === 'string' && value.sub
      ? 'strokesense.display-name.v2.' + encodeURIComponent(audience + '/' + (value.iss || domain) + '/' + value.sub) : '';
  }
  function validDisplayName(value) {
    if (typeof value !== 'string' || /[\u0000-\u001f\u007f-\u009f\u202a-\u202e\u2066-\u2069]/.test(value)) return '';
    const name = value.trim().replace(/\s+/gu, ' ');
    return name && [...name].length <= 60 ? name : '';
  }
  function legacyProfileKey(key) {
    return key.replace('strokesense.display-name.v2.', 'strokesense.display-name.v1.');
  }
  function profileRecord(key) {
    if (!key) return { name: null, changedAt: null };
    const raw = window.localStorage.getItem(key);
    if (raw !== null) {
      try {
        const entry = JSON.parse(raw);
        if (entry && (entry.name === null || (validDisplayName(entry.name) && entry.name === validDisplayName(entry.name))) &&
            Number.isSafeInteger(entry.changedAt) && entry.changedAt >= 0) {
          return { name: entry.name, changedAt: entry.changedAt };
        }
      } catch (_) {}
    }
    // Keep an existing v1 name, but don't invent a past change timestamp.
    return { name: validDisplayName(window.localStorage.getItem(legacyProfileKey(key))) || null, changedAt: null };
  }
  function remainingCooldown(record, now = Date.now()) {
    // Cap at one cooldown: if the device clock moved backwards after a change,
    // the stored timestamp is in the future and would otherwise lock editing
    // for hours or days instead of ten minutes.
    return record.changedAt === null ? 0 :
      Math.min(DISPLAY_NAME_COOLDOWN_MS, Math.max(0, record.changedAt + DISPLAY_NAME_COOLDOWN_MS - now));
  }
  function displayNameCooldownMs() {
    try { return remainingCooldown(profileRecord(profileKey())); } catch (_) { return 0; }
  }
  function storedDisplayName() {
    try { return profileRecord(profileKey()).name || ''; } catch (_) { return ''; }
  }
  function setDisplayName(value) {
    const key = profileKey();
    if (!key) throw Error('Sign in again to edit your display name.');
    const name = value === null ? null : validDisplayName(value);
    if (name === '') throw Error('Enter a display name of 1–60 visible characters.');
    let record;
    try { record = profileRecord(key); }
    catch (_) { throw Error('Your browser blocked saving the display name.'); }
    // Saving an unchanged value or resetting an already-default name does
    // not restart the cooldown. Resetting a custom name is a real change.
    if (name === record.name || (name !== null && name === user().name)) return false;
    const now = Date.now();
    const remaining = remainingCooldown(record, now);
    if (remaining > 0) {
      const error = Error('You can change your display name again in ' + Math.ceil(remaining / 1000) + ' seconds.');
      error.code = 'display_name_cooldown';
      throw error;
    }
    // Persist the name and its timestamp together. A reset uses a null name
    // rather than deleting the timestamp, so the cooldown cannot be skipped
    // through the ordinary reset, refresh or sign-out flows.
    try { window.localStorage.setItem(key, JSON.stringify({ name, changedAt: now })); }
    catch (_) { throw Error('Your browser blocked saving the display name.'); }
    window.dispatchEvent(new CustomEvent('strokesense:profile-changed'));
    return true;
  }
  function user() {
    const value = claims();
    const email = typeof value.email === 'string' ? value.email.slice(0, 254) : '';
    const fullName = typeof value.name === 'string' ? value.name :
      [value.given_name, value.family_name].filter(part => typeof part === 'string').join(' ');
    const name = (fullName.trim() || email.split('@')[0] || 'StrokeSense member').slice(0, 100);
    return { name: storedDisplayName() || name, email, sub: typeof value.sub === 'string' ? value.sub : '' };
  }
  function identity(auth = memory) {
    const value = claims(auth);
    return typeof value.sub === 'string' && value.sub ? (value.iss || domain) + '/' + value.sub : auth?.accessToken || '';
  }
  function announce(reason) {
    window.dispatchEvent(new CustomEvent('strokesense:auth-changed', {
      detail: { signedIn: Boolean(get()), reason }
    }));
  }
  function saveTokens(result, previous = null, reason = 'signin') {
    if (!result || typeof result.access_token !== 'string' || !result.access_token ||
        !Number.isFinite(Number(result.expires_in)) || Number(result.expires_in) <= 0) {
      throw Error('The sign-in service returned an incomplete session. Please try again.');
    }
    const next = Object.freeze({
      accessToken: result.access_token,
      idToken: typeof result.id_token === 'string' ? result.id_token : previous?.idToken || '',
      refreshToken: typeof result.refresh_token === 'string' && result.refresh_token
        ? result.refresh_token : previous?.refreshToken || '',
      expiresAt: Date.now() + Number(result.expires_in) * 1000,
      audience
    });
    if (previous && claims(previous).sub && claims(next).sub !== claims(previous).sub) {
      clear({ reason: 'expired', forgetJob: false });
      return null;
    }
    memory = next;
    generation += 1;
    store(next);
    announce(reason);
    return get();
  }
  function clear({ reason = 'signout', forgetJob = true } = {}) {
    memory = null;
    durable = false;
    generation += 1;
    try {
      window.localStorage.removeItem(AUTH_KEY);
      window.localStorage.setItem(STORAGE_VERSION_KEY, '1');
    } catch (_) {}
    try {
      sessionStorage.removeItem(AUTH_KEY);
      sessionStorage.removeItem('strokesense-aws-dev-pkce');
      if (forgetJob) sessionStorage.removeItem('strokesense-aws-dev-active-job');
    } catch (_) {}
    announce(reason);
  }
  // Deliberate sign-out must also clear Cognito's hosted browser cookie.
  // Never redirect for automatic token expiry or API authorization failures.
  function endHostedSession() {
    if (!domain || !clientId || !window.location?.origin || typeof window.location.replace !== 'function') return;
    const url = new URL(domain + '/logout');
    url.searchParams.set('client_id', clientId);
    // Use the app's registered, same-origin root, not a caller-provided URL.
    url.searchParams.set('logout_uri', window.location.origin + '/');
    window.location.replace(url.toString());
  }
  function signOut() {
    clear();
    endHostedSession();
  }
  function invalidate(accessToken) {
    // A late response for an earlier sign-in must not sign out a new account.
    if (memory?.accessToken === accessToken) clear({ reason: 'expired', forgetJob: false });
  }
  async function renew() {
    // Web Locks serialize rotating refresh tokens across tabs. Re-read inside
    // the lock because another tab might already have renewed or signed out.
    try {
      const latest = parse(window.localStorage.getItem(AUTH_KEY));
      if (latest && latest.accessToken !== memory?.accessToken) {
        memory = latest;
        durable = true;
      } else if (!latest && durable) {
        // Observe a sign-out even if its storage event has not arrived while
        // this tab was waiting for another tab's refresh lock.
        memory = null;
        durable = false;
        generation += 1;
        announce('storage');
      }
    } catch (_) {}
    if (get()) return get();
    const previous = memory;
    if (!previous?.refreshToken || !domain || !clientId) return null;
    const requestGeneration = generation;
    const controller = new AbortController();
    const timer = setTimeout(() => controller.abort(), 15_000);
    try {
      const response = await fetch(domain + '/oauth2/token', {
        method: 'POST', credentials: 'omit', cache: 'no-store', signal: controller.signal,
        headers: { 'Content-Type': 'application/x-www-form-urlencoded' },
        body: new URLSearchParams({ grant_type: 'refresh_token', client_id: clientId, refresh_token: previous.refreshToken })
      });
      const result = await response.json();
      if (generation !== requestGeneration || memory !== previous) return get();
      if (!response.ok) {
        if (['invalid_grant', 'invalid_token'].includes(result?.error)) {
          clear({ reason: 'expired', forgetJob: false });
        }
        return null;
      }
      return saveTokens(result, previous, 'refresh');
    } catch (_) {
      // A network outage is not a sign-out. Keep the refresh token so the next
      // request can recover without sending the visitor through Google again.
      return null;
    } finally { clearTimeout(timer); }
  }
  function ensure() {
    if (get()) return Promise.resolve(get());
    if (refreshing) return refreshing;
    const lock = window.navigator?.locks;
    refreshing = (lock?.request ? lock.request('strokesense-session-refresh', renew) : renew())
      .finally(() => { refreshing = null; });
    return refreshing;
  }
  window.addEventListener('storage', event => {
    const key = profileKey();
    if (key && (event.key === key || event.key === legacyProfileKey(key))) {
      window.dispatchEvent(new CustomEvent('strokesense:profile-changed'));
      return;
    }
    if (event.key !== AUTH_KEY && event.key !== null) return;
    generation += 1;
    memory = event.key === AUTH_KEY ? parse(event.newValue) : null;
    durable = Boolean(memory);
    try {
      if (memory) sessionStorage.setItem(AUTH_KEY, JSON.stringify(memory));
      else {
        sessionStorage.removeItem(AUTH_KEY);
        sessionStorage.removeItem('strokesense-aws-dev-active-job');
      }
    } catch (_) {}
    announce('storage');
  });
  window.addEventListener('focus', () => { void ensure(); });
  window.addEventListener('pageshow', () => { void ensure(); });
  const ready = Promise.resolve().then(ensure);
  window.StrokeSenseSession = Object.freeze({ get, ensure, saveTokens, clear, signOut, endHostedSession, invalidate, user, identity, setDisplayName, displayNameCooldownMs, ready });
})();
