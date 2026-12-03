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
  const dialog = document.getElementById('site-profile-dialog');
  const profileForm = document.getElementById('site-profile-form');
  const profileInput = document.getElementById('site-profile-name');
  const profileNotice = document.getElementById('site-profile-notice');
  const resetName = document.getElementById('site-profile-reset');
  const saveButton = document.getElementById('site-profile-save');
  const cooldown = document.getElementById('site-profile-cooldown');
  const cancelEdit = document.getElementById('site-profile-cancel');
  let profileOwner = '';
  let cooldownTimer = null;
  let busy = false;
  const destinations = { '/': 'home', '/library/': 'library', '/feedback/': 'feedback', '/admin/': 'admin' };
  signIn.href = '/demos/?login=' + (destinations[window.location.pathname] || 'analyzer');
  // Wait for the shared session before showing any Google sign-in affordance.
  // The same token is used on the analyzer, library, and feedback pages.
  signIn.hidden = true;
  function clearCooldownTimer() {
    if (cooldownTimer !== null) clearTimeout(cooldownTimer);
    cooldownTimer = null;
  }
  function updateCooldown() {
    clearCooldownTimer();
    if (!dialog?.open) return;
    const remaining = session.displayNameCooldownMs();
    const seconds = Math.ceil(remaining / 1000);
    const blocked = seconds > 0;
    if (cooldown) cooldown.textContent = blocked
      ? 'You can change your name again in ' + Math.floor(seconds / 60) + ':' + String(seconds % 60).padStart(2, '0') + '.'
      : 'You can change your display name now.';
    if (profileInput) profileInput.disabled = blocked;
    if (saveButton) saveButton.disabled = blocked;
    if (resetName) resetName.disabled = blocked;
    if (blocked) cooldownTimer = setTimeout(updateCooldown, Math.min(1000, remaining));
  }
  function render() {
    const auth = session.get();
    signIn.hidden = Boolean(auth);
    signedIn.hidden = !auth;
    if (status) status.hidden = !auth;
    signOut.disabled = busy;
    // Display-name changes are local preferences and need not wait for an
    // in-flight video upload or analysis.
    name.disabled = !auth;
    if (dialog?.open && (!auth || profileOwner !== session.identity())) dialog.close();
    updateCooldown();
    signIn.setAttribute('aria-disabled', String(busy));
    if (auth) {
      const account = session.user();
      name.textContent = account.name;
      name.title = 'Edit display name · ' + account.name;
      // Use whole code points: names are editable now, and part[0] would split
      // an emoji or other astral character into a broken half surrogate.
      avatar.textContent = account.name.split(/\s+/).filter(Boolean).slice(0, 2)
        .map(part => [...part][0]).join('').toUpperCase();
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
    else session.signOut();
  });
  name.addEventListener('click', () => {
    if (!session.get() || !dialog?.showModal || dialog.open || !profileInput || !profileNotice) return;
    profileOwner = session.identity();
    profileInput.value = session.user().name;
    profileNotice.textContent = '';
    dialog.showModal();
    updateCooldown();
    if (!profileInput.disabled) {
      profileInput.focus();
      profileInput.select();
    } else cancelEdit?.focus?.();
  });
  function saveName(value) {
    if (!session.get() || profileOwner !== session.identity()) {
      dialog?.close();
      return;
    }
    try { session.setDisplayName(value); dialog?.close(); }
    catch (error) {
      if (profileNotice) profileNotice.textContent = error.code === 'display_name_cooldown'
        ? 'Please wait for the cooldown to finish.' : error.message || 'Could not save the display name.';
      updateCooldown();
    }
  }
  profileForm?.addEventListener('submit', event => {
    event.preventDefault();
    saveName(profileInput.value);
  });
  resetName?.addEventListener('click', () => saveName(null));
  cancelEdit?.addEventListener('click', () => dialog?.close());
  dialog?.addEventListener('close', clearCooldownTimer);
  window.addEventListener('focus', updateCooldown);
  window.addEventListener('strokesense:auth-changed', render);
  window.addEventListener('strokesense:profile-changed', render);
  window.StrokeSenseHeader = Object.freeze({ setBusy(value) { busy = Boolean(value); render(); }, render });
  render();
  void session.ready.then(render);
})();
