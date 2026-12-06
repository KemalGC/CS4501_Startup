// Keep the analytics queue in a same-origin file so the site's strict CSP can
// run it before Vercel's deferred insights script without allowing inline code.
window.va = window.va || function () {
  (window.vaq = window.vaq || []).push(arguments);
};
