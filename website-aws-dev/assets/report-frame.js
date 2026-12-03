/* Resize sandboxed HTML reports to avoid a nested scroll bar.
   The report stays in an iframe with scripts, forms and navigation disabled.
   allow-same-origin permits the parent page to measure its content height,
   but DOES NOT permit the report to execute scripts. */
(() => {
  'use strict';
  const attached = new WeakSet();
  const themeUpdates = new Map();
  const themeTokens = { '--ink': '--ink', '--muted': '--muted', '--card': '--surface', '--bg': '--soft', '--line': '--line' };
  const reportStyles = `
    html, body { background: transparent !important; color: var(--ink); }
    body { font-size: 16px; line-height: 1.65; }
    .top { background: var(--bg); color: var(--ink); border-bottom: 1px solid var(--line); }
    .top h1, .top b, .cue, .lede { color: var(--ink); }
    .top p, .kpis div span { color: var(--muted); }
    .kpis div span, .m span, .pct, figcaption, footer { font-size: 14px; }
    /* Older reports inject the crew-validation section with inline pale colors. */
    body > section[style] { background: var(--card) !important; color: var(--ink); border-color: var(--line) !important; }
    .llm-coaching { background: var(--bg); color: var(--ink); }
    .llm-provenance { color: var(--muted); }
    @media (max-width: 600px) {
      body { font-size: 15px; line-height: 1.5; }
      .kpis div span, .m span, .pct, figcaption, footer { font-size: 12px; }
    }
  `;

  if (typeof document !== 'undefined') document.addEventListener('strokesense:theme-changed', () => {
    for (const [frame, update] of themeUpdates) {
      if (frame.isConnected === false) { themeUpdates.delete(frame); continue; }
      update();
    }
  });

  function attach(frame) {
    if (!frame || attached.has(frame)) return;
    attached.add(frame);
    frame.setAttribute('sandbox', 'allow-same-origin');
    frame.setAttribute('scrolling', 'no');
    frame.style.overflow = 'hidden';
    frame.style.background = 'transparent';
    let observer = null;
    let observedDocument = null;
    let themeStyle = null;
    const hasReportContent = doc => doc?.body && doc.documentElement &&
      (doc.URL !== 'about:blank' || doc.body.childElementCount > 0 || Boolean(doc.body.textContent?.trim()));
    const applyTheme = (doc) => {
      try {
        if (!doc?.documentElement || !doc.body || typeof getComputedStyle !== 'function') return;
        const root = document.documentElement;
        const siteStyle = getComputedStyle(root);
        for (const [reportToken, siteToken] of Object.entries(themeTokens)) {
          const color = siteStyle.getPropertyValue(siteToken).trim();
          if (color) doc.documentElement.style.setProperty(reportToken, color);
        }
        doc.documentElement.style.colorScheme = root.dataset.theme === 'dark' ? 'dark' : 'light';
        const family = getComputedStyle(document.body).fontFamily;
        if (family) doc.body.style.fontFamily = family;
        if (!themeStyle || themeStyle.ownerDocument !== doc) {
          themeStyle = doc.createElement('style');
          themeStyle.setAttribute('data-strokesense-report-theme', '');
          themeStyle.textContent = reportStyles;
          (doc.head || doc.documentElement).appendChild(themeStyle);
        }
      } catch (_) {
        // An inaccessible document keeps its original report presentation.
      }
    };
    const measure = () => {
      try {
        const doc = frame.contentDocument;
        if (!hasReportContent(doc)) return;
        if (doc !== observedDocument) {
          observer?.disconnect();
          observedDocument = doc;
          applyTheme(doc);
          doc.body.style.overflow = 'hidden';
          doc.documentElement.style.overflow = 'hidden';
          if (typeof ResizeObserver !== 'undefined') {
            observer = new ResizeObserver(() => requestAnimationFrame(measure));
            observer.observe(doc.body);
          }
          doc.addEventListener('toggle', () => requestAnimationFrame(measure), true);
          for (const img of doc.images) img.addEventListener('load', measure, { once: true });
        }
        // The root scroll height is at least the iframe viewport. Measuring it
        // and adding padding makes every observer callback grow the iframe and
        // prevents collapsed reports from shrinking. The body's rendered box
        // measures its actual normal-flow content independently of that floor.
        const bodyHeight = doc.body.getBoundingClientRect?.().height ?? doc.body.offsetHeight;
        const bodyStyle = typeof getComputedStyle === 'function' ? getComputedStyle(doc.body) : null;
        const margins = (Number.parseFloat(bodyStyle?.marginTop) || 0) + (Number.parseFloat(bodyStyle?.marginBottom) || 0);
        const height = Math.max(bodyHeight + margins, 320);
        if (Number.isFinite(height) && height < 120000) {
          const pixels = Math.ceil(height + 8) + 'px';
          if (frame.style.height !== pixels) frame.style.height = pixels;
        }
      } catch (_) {
        // The parent cannot measure an inaccessible document; keep fallback.
      }
    };
    themeUpdates.set(frame, () => {
      if (!hasReportContent(frame.contentDocument)) return;
      applyTheme(frame.contentDocument);
      requestAnimationFrame(measure);
    });
    frame.addEventListener('load', () => {
      observedDocument = null;
      requestAnimationFrame(measure);
    });
    // A previously collapsed outer report must be measured at its actual
    // expanded width, not while its ancestors have zero layout size.
    const disclosure = frame.closest?.('details');
    disclosure?.addEventListener('toggle', () => {
      if (disclosure.open) requestAnimationFrame(measure);
    });
    frame.style.height = '720px'; // Fallback if a browser blocks measurement.
    requestAnimationFrame(measure);
  }
  // Use the worker's report-specific generation status, not a static label.
  // A failed generation or older report must never be presented as Qwen output.
  function setCoachingAttribution(element, report) {
    if (!element) return;
    let message = '';
    if (report) {
      const coaching = report.coaching;
      if (coaching?.state === 'generated' && coaching.model === 'Qwen2.5-1.5B-Instruct-Q4_K_M') {
        message = 'Coaching feedback generated by Qwen2.5-1.5B-Instruct.';
      } else if (coaching?.state === 'unavailable' || coaching?.state === 'disabled') {
        message = 'Rule-based coaching cues — Qwen feedback unavailable for this report.';
      } else {
        message = 'Coaching model not recorded for this report.';
      }
    }
    element.textContent = message;
    element.hidden = !message;
  }
  // Export/display copies of older reports with the current caption wording.
  // Stored S3 artifacts, measured findings and Qwen provenance remain untouched.
  function presentationHtml(html) {
    return typeof html === 'string' ? html.replaceAll(
      'Flagged-stroke context frame; candidate finding, not coach-verified. Motion faults require the surrounding video.</figcaption>',
      'Flagged-stroke context frame.</figcaption>'
    ).replaceAll(
      'Five usable strokes suffice for a short assessment, not coach validation.',
      'Five usable strokes suffice for a short assessment.'
    ).replaceAll(
      'Experimental analysis, not coach-validated measurement',
      'Experimental analysis'
    ).replaceAll(
      'Model feedback requires coaching review.',
      ''
    ) : html;
  }
  window.StrokeSenseAutoReportFrame = { attach, setCoachingAttribution, presentationHtml };
})();
