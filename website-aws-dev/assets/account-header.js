/* One account control shared by every StrokeSense page. */
(() => {
  'use strict';
  const session = window.StrokeSenseSession;
  const panel = document.getElementById('site-account');
  if (!session || !panel) return;
  const signIn = document.getElementById('site-sign-in');
  const signedIn = document.getElementById('site-signed-in');
  const name = document.getElementById('site-account-name');
  const status = document.getElementById('site-account-status');
  const avatar = document.getElementById('site-account-avatar');
  const signOut = document.getElementById('site-sign-out');
  let busy = false;
  const destinations = { '/': 'home', '/library/': 'library', '/feedback/': 'feedback', '/admin/': 'admin' };
  signIn.href = '/demos/?login=' + (destinations[window.location.pathname] || 'analyzer');
  // Wait for the shared session before showing any Google sign-in affordance.
  // The same token is used on the analyzer, library, and feedback pages.
  signIn.hidden = true;
  function render() {
    const auth = session.get();
    signIn.hidden = Boolean(auth);
    signedIn.hidden = !auth;
    if (status) status.hidden = !auth;
    signOut.disabled = busy;
    signIn.setAttribute('aria-disabled', String(busy));
    if (auth) {
      const account = session.user();
      name.textContent = account.name;
      name.title = account.email ? account.name + ' · ' + account.email : account.name;
      avatar.textContent = account.name.split(/\s+/).slice(0, 2).map(part => part[0]).join('').toUpperCase();
      signedIn.setAttribute('aria-label', 'Signed in as ' + (account.email || account.name));
    } else {
      name.textContent = '';
      name.removeAttribute('title');
      avatar.textContent = '';
      signedIn.removeAttribute('aria-label');
    }
  }
  signIn.addEventListener('click', event => {
    if (busy) { event.preventDefault(); return; }
    if (window.StrokeSenseAuthActions) {
      event.preventDefault();
      window.StrokeSenseAuthActions.signIn();
    }
  });
  signOut.addEventListener('click', () => {
    if (busy) return;
    if (window.StrokeSenseAuthActions) window.StrokeSenseAuthActions.signOut();
    else session.clear();
  });
  window.addEventListener('strokesense:auth-changed', render);
  window.StrokeSenseHeader = Object.freeze({ setBusy(value) { busy = Boolean(value); render(); }, render });
  render();
  void session.ready.then(render);
})();
