(function () {
  'use strict';
  // Version the preference once so old light defaults do not carry forward.
  // Explicit choices made after this release are remembered across pages.
  const key = 'strokesense-color-theme-v2';
  let theme = 'dark';
  try {
    const saved = window.localStorage.getItem(key);
    if (saved === 'dark' || saved === 'light') theme = saved;
  } catch (_) { /* Keep dark mode when preferences cannot be read. */ }
  document.documentElement.dataset.theme = theme;

  document.addEventListener('DOMContentLoaded', () => {
    const toggle = document.querySelector('[data-theme-toggle]');
    const label = toggle && toggle.querySelector('.theme-label');
    const icon = toggle && toggle.querySelector('.theme-icon');
    function updateControl() {
      if (!toggle) return;
      toggle.setAttribute('aria-label', theme === 'dark' ? 'Switch to light mode' : 'Switch to dark mode');
      toggle.setAttribute('aria-pressed', String(theme === 'dark'));
      if (label) label.textContent = theme === 'dark' ? 'Light mode' : 'Dark mode';
      if (icon) icon.textContent = theme === 'dark' ? '☀' : '☾';
    }
    updateControl();
    if (toggle) toggle.addEventListener('click', () => {
      theme = theme === 'dark' ? 'light' : 'dark';
      document.documentElement.dataset.theme = theme;
      try { window.localStorage.setItem(key, theme); } catch (_) {}
      updateControl();
      document.dispatchEvent(new CustomEvent('strokesense:theme-changed', { detail: { theme } }));
    });

    const menu = document.querySelector('[data-menu-toggle]');
    const mobile = document.getElementById('mobile-nav');
    if (menu && mobile) {
      function closeMenu(restoreFocus = false) {
        menu.setAttribute('aria-expanded', 'false');
        mobile.classList.remove('is-open');
        if (restoreFocus) menu.focus();
      }
      menu.addEventListener('click', () => {
        const open = menu.getAttribute('aria-expanded') !== 'true';
        menu.setAttribute('aria-expanded', String(open));
        mobile.classList.toggle('is-open', open);
      });
      for (const link of mobile.querySelectorAll('a')) {
        link.addEventListener('click', () => closeMenu());
      }
      document.addEventListener('keydown', event => {
        if (event.key === 'Escape' && menu.getAttribute('aria-expanded') === 'true') {
          event.preventDefault();
          closeMenu(true);
        }
      });
      document.addEventListener('click', event => {
        if (!mobile.contains(event.target) && !menu.contains(event.target)) closeMenu();
      });
      window.matchMedia('(min-width: 1041px)').addEventListener('change', event => {
        if (event.matches) closeMenu();
      });
    }

  });
})();
