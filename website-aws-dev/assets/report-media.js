import { extractLegacyReportFrames, hasPrivateMediaSignature, normalizeMediaArtifacts } from './report-media-model.mjs';

// This viewer uses only browser DOM creation and textContent. The source report
// stays inside its separately sandboxed iframe, and none of the original HTML
// is interpolated into the site DOM.
const section = document.getElementById('report-media');
const tabs = document.getElementById('rower-media-tabs');
const strip = document.getElementById('rower-media-scroll');
const rowerHeading = document.getElementById('rower-media-current');
const rowerHint = document.getElementById('rower-media-source');
const video = document.getElementById('annotated-video');
const videoNote = document.getElementById('annotated-video-note');
const videoOpenLink = document.getElementById('annotated-video-link');
const videoRetry = document.getElementById('annotated-video-refresh');
let currentMediaJob = '';
let activeLinkExpiry = 0;
let renewing = false;
let mediaGeneration = 0;
let refreshController = null;
let pendingVideoRestore = null;

function currentAccessToken() {
  if (window.StrokeSenseSession) return window.StrokeSenseSession.get()?.accessToken || '';
  try {
    const auth = JSON.parse(sessionStorage.getItem('strokesense-aws-dev-auth') || 'null');
    return auth?.expiresAt > Date.now() + 15_000 ? auth.accessToken : '';
  } catch (_) { return ''; }
}
function validSecureMediaUrl(value) {
  try {
    const url = new URL(value);
    const bucket = 'strokesense-aws-dev-851226124502-us-east-1';
    const hosts = [bucket + '.s3.us-east-1.amazonaws.com', bucket + '.s3.amazonaws.com'];
    return url.protocol === 'https:' && hosts.includes(url.hostname.toLowerCase()) &&
      !url.username && !url.password && !url.hash && hasPrivateMediaSignature(url) &&
      url.pathname.endsWith('/annotated.mp4') ? url.href : '';
  } catch (_) { return ''; }
}
function setVideoLink(url, expiresIn) {
  const safe = validSecureMediaUrl(url);
  if (!safe) return false;
  // A replacement access link must not send a viewer back to the first frame.
  // Wait for the new resource's metadata before seeking or resuming playback.
  pendingVideoRestore = {
    generation: mediaGeneration, url: safe,
    time: Number.isFinite(video.currentTime) ? video.currentTime : 0,
    playing: !video.paused && !video.ended
  };
  video.src = safe;
  video.hidden = false;
  video.load();
  if (videoOpenLink) { videoOpenLink.href = safe; videoOpenLink.hidden = false; }
  activeLinkExpiry = Date.now() + Math.max(1, Math.min(900, Number(expiresIn) || 60)) * 1000;
  videoNote.textContent = 'Loading annotated video…';
  return true;
}
function refreshIsCurrent(generation, accessToken) {
  if (generation !== mediaGeneration) return false;
  if (currentAccessToken() !== accessToken) {
    clearMedia();
    return false;
  }
  return true;
}
async function refreshAnnotatedVideo() {
  if (!currentMediaJob || renewing || !videoNote) return;
  if (window.StrokeSenseSession) await window.StrokeSenseSession.ensure();
  const accessToken = currentAccessToken();
  if (!accessToken) { videoNote.textContent = 'Sign in again to refresh your private annotated video.'; return; }
  const api = window.STROKESENSE_AWS_CONFIG?.apiBaseUrl;
  let origin;
  try { const address = new URL(api); if (address.protocol !== 'https:') throw Error(); origin = address.origin; }
  catch (_) { videoNote.textContent = 'The private video service is not configured.'; return; }
  renewing = true;
  if (videoRetry) videoRetry.disabled = true;
  const job = currentMediaJob;
  const generation = mediaGeneration;
  const controller = new AbortController();
  refreshController = controller;
  const timeout = setTimeout(() => controller.abort(), 15000);
  try {
    videoNote.textContent = 'Refreshing temporary video access…';
    const response = await fetch(origin + '/reports/' + encodeURIComponent(job) + '/artifacts', {
      method: 'GET', credentials: 'omit', cache: 'no-store',
      headers: { Authorization: 'Bearer ' + accessToken }, signal: controller.signal
    });
    if (!refreshIsCurrent(generation, accessToken)) return;
    if (response.status === 401) {
      try { sessionStorage.removeItem('strokesense-aws-dev-auth'); } catch (_) {}
      window.StrokeSenseSession?.invalidate(accessToken);
      clearMedia();
      window.StrokeSenseRecentAnalyses?.signedOut();
      const notice = document.getElementById('upload-feedback');
      if (notice) {
        notice.textContent = 'Your sign-in expired. Reload this page, then choose Continue with Google to sign in again and reopen your analysis.';
        notice.setAttribute('data-tone', 'error');
        notice.hidden = false;
      }
      return;
    }
    if (response.status === 403 || response.status === 404 || response.status === 410) {
      throw Error('This annotated video is unavailable or has expired. Open My Analyses to check the report.');
    }
    if (!response.ok) throw Error('Video access is temporarily unavailable. Select Refresh video access to try again.');
    const payload = await response.json();
    if (!refreshIsCurrent(generation, accessToken)) return;
    if (!payload || payload.job_id !== job) {
      throw Error('The video response did not match this analysis. Select Refresh video access to try again.');
    }
    if (!payload.video_url) {
      throw Error('No annotated video was saved for this analysis.');
    }
    if (!setVideoLink(payload.video_url, payload.expires_in)) {
      throw Error('The video service returned an invalid media link. Select Refresh video access to try again.');
    }
  } catch (error) {
    if (refreshIsCurrent(generation, accessToken)) videoNote.textContent = error?.name === 'AbortError'
      ? 'Video access timed out. Select Refresh video access to try again.'
      : error?.message || 'Could not refresh video access.';
  } finally {
    clearTimeout(timeout);
    if (generation === mediaGeneration) {
      refreshController = null;
      renewing = false;
      if (videoRetry) videoRetry.disabled = false;
    }
  }
}
if (videoRetry) videoRetry.addEventListener('click', () => void refreshAnnotatedVideo());
if (video) video.addEventListener('loadedmetadata', () => {
  const restore = pendingVideoRestore;
  if (!restore || restore.generation !== mediaGeneration || video.hidden ||
      (video.currentSrc || video.src) !== restore.url) return;
  pendingVideoRestore = null;
  if (restore.time > 0) {
    const duration = Number(video.duration);
    video.currentTime = Number.isFinite(duration) ? Math.min(restore.time, Math.max(0, duration - 0.01)) : restore.time;
  }
  if (restore.playing) video.play()?.catch(() => {});
  videoNote.textContent = 'Annotated video ready. Use the player controls to watch or seek through your footage.';
});
if (video) video.addEventListener('error', () => {
  if (video.hidden || !videoNote) return;
  if (activeLinkExpiry && Date.now() >= activeLinkExpiry && !renewing) {
    // Retry only an expired access link. Codec and missing-file failures must
    // not create a background retry loop or submit another analysis.
    activeLinkExpiry = 0;
    void refreshAnnotatedVideo();
    return;
  }
  videoNote.textContent = Date.now() >= activeLinkExpiry
    && activeLinkExpiry > 0 ? 'The temporary video link has expired. Select Refresh video access.'
    : video.error?.code === 3 || video.error?.code === 4
      ? 'This video could not be played in your browser. Try Open / download annotated video. If the file also fails there, a new analysis is needed to generate a playable copy.'
      : 'The video could not be loaded. Select Refresh video access to retry, or use Open / download annotated video.';
});

function clearMedia() {
  if (!section) return;
  mediaGeneration += 1;
  refreshController?.abort();
  refreshController = null;
  renewing = false;
  pendingVideoRestore = null;
  section.hidden = true;
  if (tabs) tabs.replaceChildren();
  if (strip) {
    for (const img of strip.querySelectorAll('img')) img.removeAttribute('src');
    strip.replaceChildren();
  }
  if (rowerHeading) rowerHeading.textContent = '';
  if (rowerHint) rowerHint.textContent = '';
  if (video) {
    video.pause();
    video.removeAttribute('src');
    video.hidden = true;
    video.load(); // Release any earlier private video request.
  }
  if (videoNote) videoNote.textContent = '';
  currentMediaJob = '';
  activeLinkExpiry = 0;
  if (videoOpenLink) { videoOpenLink.hidden = true; videoOpenLink.removeAttribute('href'); }
  if (videoRetry) { videoRetry.hidden = true; videoRetry.disabled = false; }
}

function renderFrames(rower, strip = document.getElementById('rower-media-scroll'), rowerHeading = document.getElementById('rower-media-current')) {
  strip.replaceChildren();
  rowerHeading.textContent = rower.track + ' · model track';
  if (!rower.frames.length) {
    const empty = document.createElement('p');
    empty.className = 'aws-media-empty';
    empty.textContent = 'No usable still frames were provided for this model track. The full report may contain other measurements.';
    strip.append(empty);
    return;
  }

  for (const frame of rower.frames) {
    const figure = document.createElement('figure');
    figure.className = 'aws-rower-frame';
    const img = document.createElement('img');
    img.loading = 'lazy';
    img.decoding = 'async';
    img.referrerPolicy = 'no-referrer';
    img.alt = frame.label;
    img.src = frame.url;
    const caption = document.createElement('figcaption');
    caption.textContent = frame.label + (frame.timeSeconds !== null
      ? ' · ' + frame.timeSeconds.toFixed(2) + ' s' : '');
    figure.append(img, caption);
    strip.append(figure);
  }
  strip.scrollLeft = 0;
}

function showRowers(rowers, tabs = document.getElementById('rower-media-tabs'), strip = document.getElementById('rower-media-scroll'), rowerHeading = document.getElementById('rower-media-current')) {
  tabs.replaceChildren();
  const initial = rowers.findIndex(rower => rower.frames.length > 0);
  let selected = initial >= 0 ? initial : 0;
  const buttons = [];
  const choose = (index) => {
    selected = index;
    for (let i = 0; i < buttons.length; i++) {
      const active = i === selected;
      buttons[i].setAttribute('aria-pressed', String(active));
      buttons[i].classList.toggle('is-selected', active);
    }
    renderFrames(rowers[selected], strip, rowerHeading);
  };
  rowers.forEach((rower, index) => {
    const button = document.createElement('button');
    button.type = 'button';
    button.className = 'aws-rower-tab';
    button.textContent = rower.track;
    button.title = rower.frames.length
      ? rower.frames.length + ' still frames' : 'No still frames available';
    button.setAttribute('aria-label', rower.track + ', ' + rower.frames.length + ' still frames');
    button.addEventListener('click', () => choose(index));
    tabs.append(button);
    buttons.push(button);
  });
  if (rowers.length) choose(selected);
  else {
    rowerHeading.textContent = 'No rower frames available';
    const empty = document.createElement('p');
    empty.className = 'aws-media-empty';
    empty.textContent = 'This report does not contain separate photos yet. You can still read and download the complete report below.';
    strip.append(empty);
  }
}

function renderMedia(reportDocument, artifacts, reportDownloadUrl) {
  if (!section || !tabs || !strip || !rowerHeading || !rowerHint || !video || !videoNote) return;
  clearMedia();
  currentMediaJob = /^[a-f0-9]{32}$/.test(reportDocument?.job_id) ? reportDocument.job_id : '';
  const matchingArtifacts = currentMediaJob && artifacts?.job_id === currentMediaJob;
  const structured = normalizeMediaArtifacts(matchingArtifacts ? artifacts : null, reportDownloadUrl);
  const containsStructuredFrames = structured.rowers.some(rower => rower.frames.length);
  const rowers = containsStructuredFrames ? structured.rowers :
    extractLegacyReportFrames(reportDocument?.report_html, reportDocument?.metrics?.rowers);
  const present = new Set(rowers.map(rower => rower.track));
  for (const metric of Array.isArray(reportDocument?.metrics?.rowers) ? reportDocument.metrics.rowers : []) {
    const track = metric?.seat;
    if (typeof track === 'string' && /^R(?:[1-9]|1[0-6])$/.test(track) &&
        !present.has(track) && rowers.length < 16) {
      rowers.push({ track, frames: [] });
      present.add(track);
    }
  }
  rowers.sort((a, b) => Number(a.track.slice(1)) - Number(b.track.slice(1)));
  rowerHint.textContent = !rowers.some(rower => rower.frames.length)
    ? 'Separate frame images are not available for this report yet. The complete report remains below.'
    : containsStructuredFrames
      ? 'Browse private images generated for your report. Each tab is a model track, not a verified boat seat.'
      : 'Browse still frames embedded in this report. Track labels are model IDs, not verified seat numbers.';
  showRowers(rowers);

  if (structured.videoUrl && setVideoLink(structured.videoUrl, artifacts?.expires_in)) {
    if (videoRetry) videoRetry.hidden = false;
  } else {
    videoNote.textContent = !matchingArtifacts
      ? 'Video access could not be checked. Select Refresh video access to try again.'
      : artifacts?.video_url
        ? 'The video service returned an invalid media link. Select Refresh video access to try again.'
        : 'No annotated video was saved for this analysis. You can still explore the report frames.';
    if (videoRetry && currentMediaJob) videoRetry.hidden = false;
  }
  section.hidden = false;
}

// The analysis client loads the report only after checking owner-scoped API
// state and validating report schema and matching job ID.
window.StrokeSenseMediaViewer = { render: renderMedia, clear: clearMedia };

// The guest endpoint already returns a full, validated self-contained report.
// Use the same bounded embedded-raster parser; no guest token or personal
// authorization is forwarded, and no raw report markup is inserted here.
function clearGuestFrames() {
  const guestTabs = document.getElementById('guest-rower-media-tabs');
  const guestStrip = document.getElementById('guest-rower-media-scroll');
  const heading = document.getElementById('guest-rower-media-current');
  const hint = document.getElementById('guest-rower-media-source');
  guestTabs?.replaceChildren();
  guestStrip?.replaceChildren();
  if (heading) heading.textContent = 'Selected rower';
  if (hint) hint.textContent = 'Frames from your sample report appear here.';
}
function renderGuestFrames(reportDocument) {
  clearGuestFrames();
  const guestTabs = document.getElementById('guest-rower-media-tabs');
  const guestStrip = document.getElementById('guest-rower-media-scroll');
  const heading = document.getElementById('guest-rower-media-current');
  const hint = document.getElementById('guest-rower-media-source');
  if (!guestTabs || !guestStrip || !heading || !hint) return;
  const rows = extractLegacyReportFrames(reportDocument?.report_html, reportDocument?.metrics?.rowers);
  hint.textContent = rows.some(rower => rower.frames.length)
    ? 'Browse the analyzed still frames from your sample report. Rower IDs are model tracks.'
    : 'Separate still frames are unavailable. Open the technique report for the complete analysis.';
  showRowers(rows, guestTabs, guestStrip, heading);
}
window.StrokeSenseGuestFrames = { render: renderGuestFrames, clear: clearGuestFrames };
