/* Isolated AWS development client. Never calls the production Render service. */
(() => {
  'use strict';

  const config = window.STROKESENSE_AWS_CONFIG || {};
  const FREE_VIDEO_BYTES = 100_000_000;
  const AUTH_KEY = 'strokesense-aws-dev-auth';
  const PKCE_KEY = 'strokesense-aws-dev-pkce';
  const ACTIVE_JOB_KEY = 'strokesense-aws-dev-active-job';
  const LIBRARY_RETURN_PATH = '/library/';
  const LOGIN_RETURN_PATHS = Object.freeze({ library: LIBRARY_RETURN_PATH,
    feedback: '/feedback/', home: '/', admin: '/admin/', analyzer: '/demos/' });
  const PUBLIC_SAMPLE_ID = 'rowing-20s-v1';
  const $ = id => document.getElementById(id);
  const ui = {
    backendStatus: $('backend-status'), backendDetail: $('backend-detail'),
    login: $('google-login'), logout: $('google-logout'), account: $('account-status'),
    authFeedback: $('auth-feedback'),
    fileLimit: $('file-limit'),
    chooseVideo: $('choose-video'), samplePreview: $('sample-preview'),
    sampleTab: $('preview-sample-video'), footageHeading: $('upload-heading'),
    accountRefresh: $('refresh-account'), allowance: $('account-allowance'),
    allowanceMeter: $('allowance-meter'), allowanceDetail: $('account-allowance-detail'),
    allowanceRenewal: $('account-allowance-renewal'), allowanceChecked: $('account-allowance-checked'),
    premiumPreview: $('premium-private-preview'), premiumToggle: $('premium-preview-toggle'),
    input: $('video-upload'), dropzone: $('dropzone'), fileReview: $('file-review'),
    adminConsent: $('allow-admin-review'),
    fileName: $('selected-file-name'), fileSize: $('selected-file-size'),
    analysisName: $('analysis-name'), nameFeedback: $('analysis-name-feedback'),
    clear: $('clear-file'), video: $('local-preview'), run: $('run-analysis'),
    cancel: $('cancel-upload'), resume: $('resume-analysis'), helper: $('run-helper'), feedback: $('upload-feedback'),
    progress: $('analysis-progress'), progressBar: $('analysis-progress-bar'),
    percentage: $('analysis-percentage'), status: $('analysis-status'),
    detail: $('analysis-detail'), result: $('analysis-result'), download: $('download-report'),
    reportPreview: $('report-preview'), reportFrame: $('report-frame'),
    stages: { upload: $('analysis-stage-upload'), analysis: $('analysis-stage-analysis'),
      report: $('analysis-stage-report') }
  };

  const sanitizeUrl = value => {
    if (typeof value !== 'string' || !value.trim()) return '';
    try {
      const url = new URL(value);
      return url.protocol === 'https:' ? url.origin : '';
    } catch (_) { return ''; }
  };
  const cognitoDomain = sanitizeUrl(config.cognitoDomain);
  const apiBase = sanitizeUrl(config.apiBaseUrl);
  const clientId = typeof config.cognitoClientId === 'string' ? config.cognitoClientId.trim() : '';
  const loginReady = Boolean(cognitoDomain && clientId);
  const backendReady = Boolean(loginReady && apiBase);
  const cpuAnalysisEnabled = config.cpuAnalysisEnabled === true;
  const redirectUri = window.location.origin + '/demos/';
  let file = null;
  let localVideoUrl = '';
  let busy = false;
  let abortController = null;
  let activeVideoId = null;
  let downloadedReportUrl = '';
  let privateContentToken = '';
  let pausedJobId = '';
  let lastFileError = '';
  let lastNameError = '';
  let signInPending = false;
  let selectionRevision = 0;
  let selectedPublicSample = false;
  let restorePublicSample = false;
  let accountSnapshot = null;
  let accountToken = '';
  let accountLoading = false;
  let accountRequest = 0;
  let accountCheckedAt = null;
  let legacyAccountEndpoint = false;
  let admissionFailure = null;

  function clearReport() {
    // Invalidate a sample download that started before a new selection,
    // analysis, report resume, or sign-out.
    selectionRevision += 1;
    window.StrokeSenseMediaViewer?.clear();
    if (downloadedReportUrl) URL.revokeObjectURL(downloadedReportUrl);
    downloadedReportUrl = '';
    privateContentToken = '';
    ui.result.hidden = true;
    ui.reportPreview.hidden = true;
    ui.reportFrame.removeAttribute('srcdoc');
    ui.download.removeAttribute('href');
    ui.download.removeAttribute('download');
    ui.download.textContent = 'Download report';
  }

  function feedback(message, tone = '') {
    ui.feedback.textContent = message;
    ui.feedback.dataset.tone = tone;
  }
  function signInFeedback(message, tone = '') {
    ui.authFeedback.textContent = message;
    ui.authFeedback.dataset.tone = tone;
  }
  function oauthFailure(code) {
    // Provider descriptions can contain infrastructure details or arbitrary
    // query text. Keep the denial visible with guidance and a known reference.
    const messages = {
      access_denied: 'Sign-in was cancelled or permission was not granted. Select Continue with Google to try again.',
      invalid_grant: 'This sign-in attempt expired or could not be verified. Select Continue with Google to try again.',
      invalid_request: 'Sign-in could not be completed. Try again, or report the problem through Feedback.',
      invalid_client: 'Sign-in is temporarily unavailable. Please report the problem through Feedback.',
      unauthorized_client: 'Sign-in is temporarily unavailable. Please report the problem through Feedback.',
      unsupported_response_type: 'Sign-in is temporarily unavailable. Please report the problem through Feedback.',
      server_error: 'The sign-in service is temporarily unavailable. Please try again shortly.',
      temporarily_unavailable: 'The sign-in service is temporarily unavailable. Please try again shortly.'
    };
    return typeof code === 'string' && Object.hasOwn(messages, code)
      ? messages[code] + ' Reference: ' + code + '.'
      : 'Sign-in could not be completed. Select Continue with Google to try again, or report the problem through Feedback.';
  }
  function limit() { return FREE_VIDEO_BYTES; }
  function formatMB(bytes) { return (bytes / 1_000_000).toFixed(1).replace(/\.0$/, '') + ' MB'; }

  function selectedAnalysisName() {
    return String(ui.analysisName?.value ?? file?.name ?? '').normalize('NFKC').trim();
  }
  function analysisNameError() {
    if (!file) return '';
    const value = selectedAnalysisName();
    if (!value || value === '.' || value === '..') return 'Enter a name for this analysis.';
    if (Array.from(value).length > 128) return 'Use 128 characters or fewer for the analysis name.';
    if (/[\\/\p{C}]/u.test(value)) return 'Use a visible analysis name without slashes or control characters.';
    return lastNameError;
  }
  function renderAnalysisName() {
    const message = analysisNameError();
    if (ui.analysisName) {
      ui.analysisName.disabled = busy || Boolean(pausedJobId) || !file;
      ui.analysisName.setAttribute?.('aria-invalid', String(Boolean(message)));
    }
    if (ui.nameFeedback) {
      ui.nameFeedback.textContent = message;
      ui.nameFeedback.hidden = !message;
    }
    return message;
  }
  function nameKey(value) {
    return typeof value === 'string' ? value.normalize('NFKC').trim().toLowerCase() : '';
  }
  async function checkAnalysisName(name, signal) {
    // Names are display metadata; storage and processing use unique job IDs.
    // This owner-only UX check avoids confusing duplicate titles before any
    // upload allowance is reserved. History availability is advisory: only
    // the account and upload endpoints authorize uploads or enforce allowance.
    const token = readAuth()?.accessToken;
    const lookup = new AbortController();
    let interrupt;
    const interrupted = new Promise(resolve => { interrupt = resolve; });
    const stopLookup = () => { lookup.abort(); interrupt(null); };
    const timer = setTimeout(stopLookup, 4000);
    signal.addEventListener('abort', stopLookup, { once: true });
    const requireSameSession = () => {
      if (signal.aborted) throw Error('Upload cancelled.');
      if (!token || readAuth()?.accessToken !== token) {
        throw Error('Your sign-in changed. Sign in again before starting this analysis.');
      }
    };
    try {
      let cursor = '';
      const seen = new Set();
      for (let page = 0; page < 100; page += 1) {
        requireSameSession();
        let result;
        try {
          // The owner-history API accepts at most 30 entries per page.
          result = await Promise.race([
            api('/analysis/jobs?limit=30' + (cursor ? '&cursor=' + encodeURIComponent(cursor) : ''), { signal: lookup.signal }),
            interrupted
          ]);
        } catch (error) {
          requireSameSession();
          if (error?.status === 401 || error?.status === 403) throw error;
          return false;
        }
        requireSameSession();
        if (!Array.isArray(result?.jobs)) return false;
        if (result.jobs.some(job => job && /^[a-f0-9]{32}$/.test(job.job_id) &&
            !['aborted', 'deleting'].includes(String(job.status).toLowerCase()) && nameKey(job.filename) === nameKey(name))) {
          const error = Error('An analysis with this name already exists. Change the analysis name above, then select Start analysis.');
          error.code = 'duplicate_analysis_name';
          throw error;
        }
        if (result.next_cursor == null || result.next_cursor === '') return true;
        if (typeof result.next_cursor !== 'string' || result.next_cursor.length > 8192 || seen.has(result.next_cursor)) return false;
        cursor = result.next_cursor;
        seen.add(cursor);
      }
      return false;
    } finally {
      clearTimeout(timer);
      signal.removeEventListener('abort', stopLookup);
      lookup.abort();
    }
  }

  function readAuth() {
    if (window.StrokeSenseSession) return window.StrokeSenseSession.get();
    try {
      const result = JSON.parse(sessionStorage.getItem(AUTH_KEY) || 'null');
      return result && result.accessToken && result.expiresAt > Date.now() + 15_000 ? result : null;
    } catch (_) { return null; }
  }
  function premiumPreviewAvailable() {
    return Boolean(accountSnapshot?.capabilities?.premium_cpu_preview === true &&
      accountToken && accountToken === readAuth()?.accessToken);
  }
  function allowanceSnapshot() {
    if (!accountToken || accountToken !== readAuth()?.accessToken) return null;
    const value = accountSnapshot?.allowance;
    if (!value || !['weekly-v1', 'lifetime-v1'].includes(value.policy_version) ||
        !['limit_bytes', 'remaining_bytes', 'reserved_bytes', 'used_bytes'].every(key =>
          Number.isSafeInteger(value[key]) && value[key] >= 0) || value.limit_bytes <= 0 ||
        value.remaining_bytes + value.reserved_bytes + value.used_bytes !== value.limit_bytes) return null;
    if (value.policy_version === 'weekly-v1') {
      if (value.period_seconds !== 604800 ||
          !((value.period_start === null && value.period_end === null) ||
            (Number.isSafeInteger(value.period_start) && value.period_start > 0 &&
              Number.isSafeInteger(value.period_end) && value.period_end - value.period_start === 604800))) return null;
    } else if (value.period_seconds !== null || value.period_start !== null || value.period_end !== null) return null;
    return value;
  }
  function admissionSnapshot() {
    if (!accountToken || accountToken !== readAuth()?.accessToken) return null;
    const value = accountSnapshot?.admission;
    if (!value || typeof value.allowed !== 'boolean') return null;
    const personal = value.scope === 'account' && value.policy_version === 'account-v1';
    // Older APIs returned service-wide counters without a policy or scope.
    // Keep their safety gate, but never display those counts as this user's.
    if (!personal && (Object.hasOwn(value, 'scope') || Object.hasOwn(value, 'policy_version'))) return null;
    for (const period of [value.daily, value.monthly]) {
      if (!period || !['limit', 'used', 'remaining', 'resets_at'].every(key =>
        Number.isSafeInteger(period[key]) && period[key] >= 0) || period.limit <= 0 ||
        period.resets_at <= 0 || period.remaining !== Math.max(0, period.limit - period.used)) return null;
    }
    return value.allowed === (value.daily.remaining > 0 && value.monthly.remaining > 0) ? value : null;
  }
  function accountAdmission(admission) {
    return admission?.scope === 'account' && admission.policy_version === 'account-v1';
  }
  function submissionReset(timestamp) {
    return new Date(timestamp * 1000).toLocaleString(undefined,
      { month: 'short', day: 'numeric', hour: 'numeric', minute: '2-digit', timeZoneName: 'short' });
  }
  function renewalCountdown(timestamp) {
    const remaining = timestamp * 1000 - Date.now();
    if (remaining <= 0) return '';
    const days = Math.floor(remaining / 86_400_000);
    const hours = Math.floor(remaining % 86_400_000 / 3_600_000);
    const minutes = Math.floor(remaining % 3_600_000 / 60_000);
    const units = [];
    if (days) units.push(days + (days === 1 ? ' day' : ' days'));
    if (hours) units.push(hours + (hours === 1 ? ' hour' : ' hours'));
    if (!days && minutes) units.push(minutes + (minutes === 1 ? ' minute' : ' minutes'));
    return units.length ? units.join(' ') + ' remaining' : 'Less than a minute remaining';
  }
  function submissionLimitMessage(admission) {
    if (!accountAdmission(admission)) {
      return 'The analysis service is temporarily limiting new submissions. Please try again later. Your upload allowance is shown separately, and existing analyses can still finish.';
    }
    const period = admission.monthly.remaining === 0 ? 'monthly' : 'daily';
    return 'Your account has reached its ' + period + ' limit of ' + admission[period].limit +
      ' analysis submissions. It resets ' + submissionReset(admission[period].resets_at) +
      '. You can still view previous reports and check analyses already in progress.';
  }
  function analysisBlock() {
    const token = readAuth()?.accessToken;
    if (!token) return null;
    if (accountLoading) return { label: 'Checking allowance…', message: 'Checking your allowance and analysis availability before upload.' };
    const balance = allowanceSnapshot();
    const admission = admissionSnapshot();
    if (balance && (balance.remaining_bytes === 0 || (file && file.size > balance.remaining_bytes))) {
      return { label: balance.remaining_bytes === 0 ? 'Allowance used up' : 'Not enough allowance',
        message: balance.remaining_bytes === 0
          ? 'Your Free allowance is fully used or reserved. Check your allowance renewal date, or refresh after an upload is cancelled. Existing analyses can still finish.'
          : 'This video is ' + formatMB(file.size) + ', but only ' + formatRemaining(balance.remaining_bytes) +
            ' remains. Choose a smaller video or wait for your allowance to renew.' };
    }
    if (admission && !admission.allowed) return { label: accountAdmission(admission) ? 'Your analysis limit reached' : 'Analysis temporarily paused',
      message: submissionLimitMessage(admission) };
    if (admissionFailure?.token === token) return { label: admissionFailure.code === 'account_analysis_limit_reached'
      ? 'Your analysis limit reached' : admissionFailure.code === 'analysis_limit_reached'
        ? 'Analysis temporarily paused' : admissionFailure.code === 'free_quota_exhausted' ? 'Not enough allowance' : 'Refresh allowance',
      message: admissionFailure.message };
    // Only an absent route on the older API may use its existing atomic upload
    // authorization. Unreadable or malformed current account data fails closed.
    if (accountToken !== token || (!legacyAccountEndpoint && (!balance ||
        (Object.hasOwn(accountSnapshot || {}, 'admission') && !admission)))) {
      return { label: 'Refresh allowance', message: 'We could not confirm your remaining allowance or analysis availability. Select Refresh before starting a new analysis.' };
    }
    return null;
  }
  function formatRemaining(bytes) {
    // Do not round an available balance up beyond what the server permits.
    if (bytes > 0 && bytes < 100_000) return 'Less than 0.1 MB';
    return formatMB(Math.floor(bytes / 100_000) * 100_000);
  }
  function renderAccount() {
    const auth = readAuth();
    const preview = premiumPreviewAvailable();
    if (ui.premiumPreview) ui.premiumPreview.hidden = !preview;
    if (ui.premiumToggle) {
      ui.premiumToggle.disabled = !preview || busy || accountLoading;
      if (!preview) ui.premiumToggle.checked = false;
    }
    if (ui.accountRefresh) {
      ui.accountRefresh.hidden = !auth;
      ui.accountRefresh.disabled = accountLoading || !backendReady || busy;
      ui.accountRefresh.textContent = accountLoading ? 'Checking…' : 'Refresh';
    }
    if (!ui.allowance || !ui.allowanceMeter || !ui.allowanceDetail || !ui.allowanceRenewal) return;
    const balance = allowanceSnapshot();
    if (ui.allowanceChecked) ui.allowanceChecked.textContent = balance && !accountLoading && accountCheckedAt
      ? 'Last checked at ' + new Date(accountCheckedAt).toLocaleTimeString(undefined, { hour: 'numeric', minute: '2-digit' }) + '.' : '';
    ui.allowanceMeter.hidden = !balance || accountLoading;
    if (!auth) {
      ui.allowance.textContent = 'Sign in to see your remaining allowance.';
      ui.allowanceDetail.textContent = 'Your allowance is checked securely for your account.';
      ui.allowanceRenewal.textContent = '';
    } else if (accountLoading) {
      ui.allowance.textContent = 'Checking your free allowance…';
      ui.allowanceDetail.textContent = 'Loading your current account balance.';
      ui.allowanceRenewal.textContent = '';
    } else if (!balance) {
      ui.allowance.textContent = 'Allowance temporarily unavailable';
      ui.allowanceDetail.textContent = legacyAccountEndpoint
        ? 'The account display is being updated. Your remaining allowance is still checked securely before upload.'
        : 'Select Refresh to check again before starting a new analysis.';
      ui.allowanceRenewal.textContent = '';
    } else {
      ui.allowance.textContent = formatRemaining(balance.remaining_bytes) + ' left of ' + formatMB(balance.limit_bytes);
      ui.allowanceMeter.max = balance.limit_bytes;
      ui.allowanceMeter.value = balance.remaining_bytes;
      ui.allowanceMeter.setAttribute?.('aria-valuetext', ui.allowance.textContent);
      ui.allowanceDetail.textContent = formatMB(balance.used_bytes) + ' used · ' +
        formatMB(balance.reserved_bytes) + ' reserved for uploads or analyses in progress. Reserved bytes are already excluded from what is left.';
      if (balance.policy_version === 'weekly-v1' && balance.period_end) {
        const countdown = renewalCountdown(balance.period_end);
        ui.allowanceRenewal.textContent = countdown
          ? 'Weekly upload allowance renews ' + submissionReset(balance.period_end) +
            ' (' + countdown + '). This is separate from your daily and monthly submission counts.'
          : 'Your weekly upload renewal time has arrived. Select Refresh to check the new balance; the amount above is from the last check.';
      } else {
        ui.allowanceRenewal.textContent = balance.policy_version === 'weekly-v1'
          ? 'Your first upload starts your seven-day allowance period.'
          : 'This account currently has a one-time free allowance.';
      }
    }
  }
  async function refreshAccount() {
    if (window.StrokeSenseSession) await window.StrokeSenseSession.ensure();
    const request = ++accountRequest;
    const token = readAuth()?.accessToken;
    if ((privateContentToken && privateContentToken !== token) || (accountToken && accountToken !== token)) {
      clearReport();
      // Expiry may preserve a job ID for owner-authorized recovery after
      // sign-in. A different valid session must not inherit the prior job.
      if (token) {
        forgetActiveJob();
        pausedJobId = '';
      }
      admissionFailure = null;
      window.StrokeSenseRecentAnalyses?.signedOut();
    }
    if (!token || !backendReady) {
      accountSnapshot = null;
      accountToken = '';
      accountCheckedAt = null;
      accountLoading = false;
      legacyAccountEndpoint = false;
      render();
      return;
    }
    accountLoading = true;
    render();
    try {
      const response = await api('/account');
      if (request !== accountRequest || readAuth()?.accessToken !== token) return;
      accountSnapshot = response;
      accountToken = token;
      accountCheckedAt = Date.now();
      legacyAccountEndpoint = false;
      if (admissionFailure?.token === token) {
        const balance = allowanceSnapshot();
        const admission = admissionSnapshot();
        if ((admissionFailure.code === 'free_quota_exhausted' && balance) ||
            (admissionFailure.code === 'analysis_limit_reached' && admission?.allowed) ||
            (admissionFailure.code === 'account_analysis_limit_reached' && accountAdmission(admission) && admission.allowed) ||
            (admissionFailure.code === 'analysis_limit_unavailable' && admission)) admissionFailure = null;
      }
    } catch (error) {
      if (request !== accountRequest || readAuth()?.accessToken !== token) return;
      accountSnapshot = null;
      accountToken = token;
      accountCheckedAt = null;
      legacyAccountEndpoint = error?.status === 404;
    } finally {
      if (request === accountRequest) {
        accountLoading = false;
        render();
      }
    }
  }
  function readActiveJobId() {
    try {
      const jobId = sessionStorage.getItem(ACTIVE_JOB_KEY) || '';
      return /^[0-9a-f]{32}$/.test(jobId) ? jobId : '';
    } catch (_) { return ''; }
  }
  function rememberActiveJob(jobId) {
    if (!/^[0-9a-f]{32}$/.test(String(jobId || ''))) return;
    try { sessionStorage.setItem(ACTIVE_JOB_KEY, jobId); } catch (_) {}
  }
  function acceptLinkedJob() {
    // My Analyses links use a job ID only. Preserve pending Cognito code/state
    // parameters until finishSignIn() validates and consumes the OAuth callback.
    const query = new URLSearchParams(window.location.search);
    if (!query.has('job')) return;
    const jobId = query.get('job');
    if (/^[0-9a-f]{32}$/.test(jobId || '')) rememberActiveJob(jobId);
    query.delete('job');
    const remaining = query.toString();
    history.replaceState(null, '', redirectUri + (remaining ? '?' + remaining : '') + window.location.hash);
  }
  function acceptLibraryLoginRequest() {
    // Every page returns through the one registered /demos/ OAuth callback.
    // Only these fixed same-origin destinations can follow a valid callback.
    // Remove the one-shot flag before leaving for Google, avoiding loops.
    const query = new URLSearchParams(window.location.search);
    const loginTarget = query.get('login');
    const returnPath = Object.hasOwn(LOGIN_RETURN_PATHS, loginTarget) ? LOGIN_RETURN_PATHS[loginTarget] : '';
    if (!returnPath || query.has('code') || query.has('error')) return '';
    query.delete('login');
    const rest = query.toString();
    history.replaceState(null, '', redirectUri + (rest ? '?' + rest : '') + window.location.hash);
    return returnPath;
  }
  function forgetActiveJob(jobId) {
    if (jobId && readActiveJobId() !== jobId) return;
    try { sessionStorage.removeItem(ACTIVE_JOB_KEY); } catch (_) {}
  }
  function clearAuth() {
    window.StrokeSenseSession?.clear();
    try { sessionStorage.removeItem(AUTH_KEY); } catch (_) {}
    forgetActiveJob();
    clearReport();
    selectedPublicSample = false;
    restorePublicSample = false;
    accountRequest += 1;
    accountSnapshot = null;
    accountToken = '';
    accountCheckedAt = null;
    accountLoading = false;
    legacyAccountEndpoint = false;
    admissionFailure = null;
    window.StrokeSenseRecentAnalyses?.signedOut();
  }
  function userLabel(auth) {
    if (!auth || !auth.idToken) return 'Signed in with Google.';
    try {
      const payload = auth.idToken.split('.')[1].replace(/-/g, '+').replace(/_/g, '/');
      const user = JSON.parse(atob(payload));
      return typeof user.email === 'string' ? 'Signed in as ' + user.email : 'Signed in with Google.';
    } catch (_) { return 'Signed in with Google.'; }
  }

  function render() {
    const auth = readAuth();
    window.StrokeSenseHeader?.setBusy(busy || signInPending);
    renderAccount();
    const nameIssue = renderAnalysisName();
    const block = analysisBlock();
    const admission = admissionSnapshot();
    ui.fileLimit.textContent = 'Up to ' + formatMB(limit());
    ui.login.hidden = Boolean(auth);
    ui.login.disabled = !loginReady || signInPending || busy;
    ui.login.textContent = signInPending ? 'Opening Google…' : 'Continue with Google';
    ui.logout.hidden = !auth;
    ui.logout.disabled = busy;
    ui.adminConsent.disabled = busy;
    ui.account.textContent = auth ? userLabel(auth) :
      loginReady ? 'Sign in with Google to analyze this clip and keep your reports private to your account.' :
        'Sign-in is temporarily unavailable. Please try again later.';
    if (!backendReady) {
      ui.backendStatus.textContent = 'Analysis is temporarily unavailable';
      ui.backendDetail.textContent = 'You can preview a video on this device. Nothing is uploaded until you start an analysis.';
    } else if (!cpuAnalysisEnabled) {
      ui.backendStatus.textContent = 'Analysis is temporarily paused';
      ui.backendDetail.textContent = 'You can still preview your video and view previous reports. Please check back later to start a new analysis.';
    } else {
      ui.backendStatus.textContent = admission && !admission.allowed
        ? accountAdmission(admission) ? 'Your analysis limit reached' : 'Analysis temporarily paused'
        : 'Video analysis · limited beta';
      ui.backendDetail.textContent = admission && !admission.allowed
        ? submissionLimitMessage(admission)
        : accountAdmission(admission)
          ? 'Your account: ' + admission.daily.remaining + ' of ' + admission.daily.limit + ' submissions left today · ' +
            admission.monthly.remaining + ' of ' + admission.monthly.limit + ' left this month. Daily submission count resets ' +
            submissionReset(admission.daily.resets_at) + '; monthly count resets ' + submissionReset(admission.monthly.resets_at) + '.'
          : auth
            ? 'Your upload allowance is shown below. Submission availability is checked before each analysis.'
            : 'Sign in to see your own remaining upload allowance and analysis limits.';
    }
    const tooLarge = file && file.size > limit();
    const ready = Boolean(backendReady && auth && file && !tooLarge && !nameIssue && !busy && !pausedJobId && cpuAnalysisEnabled && !block);
    ui.input.disabled = busy;
    ui.clear.disabled = busy;
    if (ui.chooseVideo) ui.chooseVideo.disabled = busy || Boolean(pausedJobId);
    if (ui.sampleTab) {
      ui.sampleTab.disabled = busy || Boolean(pausedJobId);
      ui.sampleTab.setAttribute?.('aria-pressed', String(!file || selectedPublicSample));
    }
    if (ui.samplePreview) ui.samplePreview.hidden = Boolean(file);
    if (ui.footageHeading) ui.footageHeading.textContent = file && !selectedPublicSample ? 'Your rowing footage' : 'Prepared rowing clip';
    ui.dropzone.setAttribute?.('aria-disabled', String(busy));
    ui.dropzone.tabIndex = busy ? -1 : 0;
    ui.run.disabled = !ready;
    ui.run.textContent = busy ? 'Analysis in progress…' : block?.label || 'Start analysis';
    if (ui.resume) {
      ui.resume.hidden = !pausedJobId || busy;
      ui.resume.disabled = !auth || !backendReady;
    }
    if (busy) {
      ui.helper.textContent = 'Keep this tab open while your video uploads. Once processing starts, you can return to My Analyses to check progress.';
    } else if (pausedJobId) {
      ui.helper.textContent = auth
        ? 'Your analysis may still be running. Check its status below; you do not need to upload the video again.'
        : 'Sign in again to check your existing analysis. You do not need to upload the video again.';
    } else if (lastFileError) {
      ui.helper.textContent = lastFileError;
    } else if (nameIssue) {
      ui.helper.textContent = nameIssue;
    } else if (!backendReady) {
      ui.helper.textContent = 'Analysis is temporarily unavailable. Your video has not been uploaded.';
    } else if (!cpuAnalysisEnabled) {
      ui.helper.textContent = 'New analyses are temporarily paused. Your video stays on this device until you start.';
    } else if (!auth) {
      ui.helper.textContent = file
        ? selectedPublicSample
          ? 'Sign in with Google to continue. This public sample will be selected again after sign-in; analysis starts only when you choose Start analysis.'
          : 'Sign in with Google to continue. You will need to choose this video again after signing in.'
        : 'Start by signing in with Google, then choose a video up to 100 MB.';
    } else if (block) {
      ui.helper.textContent = block.message;
    } else if (!file) {
      ui.helper.textContent = 'Choose a rowing video up to 100 MB to enable analysis.';
    } else if (tooLarge) {
      ui.helper.textContent = 'Choose a shorter or smaller video. The per-video limit is ' + formatMB(limit()) + '.';
    } else {
      ui.helper.textContent = 'Ready at the catch. Select Start analysis to upload your video privately and create your report.';
    }
  }

  function setFile(nextFile) {
    // Do not replace the file halfway through a multipart upload.
    if (busy) return;
    ui.video.pause?.();
    if (localVideoUrl) URL.revokeObjectURL(localVideoUrl);
    localVideoUrl = '';
    file = null;
    selectedPublicSample = false;
    lastFileError = '';
    lastNameError = '';
    if (ui.analysisName) ui.analysisName.value = nextFile?.name || '';
    clearReport();
    if (!pausedJobId) ui.progress.hidden = true;
    ui.video.hidden = true;
    ui.video.removeAttribute('src');
    ui.video.load?.();
    ui.fileReview.hidden = !nextFile;
    if (!nextFile) {
      ui.input.value = '';
      feedback('');
      render();
      return;
    }
    ui.fileName.textContent = nextFile.name;
    ui.fileSize.textContent = formatMB(nextFile.size);
    if (!/\.(mp4|mov|webm)$/i.test(nextFile.name) || nextFile.size <= 0) {
      lastFileError = 'Choose a nonempty MP4, MOV, or WebM video.';
    } else if (nextFile.size > limit()) {
      lastFileError = 'This video is ' + formatMB(nextFile.size) + '. Trim or compress it to ' + formatMB(limit()) + ' or less.';
    }
    if (lastFileError) {
      ui.input.value = '';
      feedback(lastFileError, 'error');
    } else {
      file = nextFile;
      localVideoUrl = URL.createObjectURL(file);
      ui.video.src = localVideoUrl;
      ui.video.hidden = false;
      feedback('Video selected. Nothing has been uploaded yet.', 'success');
    }
    render();
  }

  // Public samples use the same local selection and authenticated upload path
  // as a visitor's file. This interface cannot submit jobs or bypass quotas.
  window.StrokeSenseSampleSelection = Object.freeze({
    revision: () => selectionRevision,
    canSelect: () => !busy && !pausedJobId,
    select(nextFile, expectedRevision) {
      if (busy || pausedJobId || expectedRevision !== selectionRevision) return false;
      setFile(nextFile);
      if (file !== nextFile) return false;
      selectedPublicSample = true;
      render();
      return true;
    },
    preview() {
      if (busy || pausedJobId) return false;
      setFile(null);
      return true;
    },
    restoreAfterSignIn: () => startup.then(() => {
      const restore = restorePublicSample && Boolean(readAuth()) &&
        selectionRevision === 0 && !file && !busy && !pausedJobId;
      restorePublicSample = false;
      return restore;
    })
  });

  const base64url = bytes => btoa(String.fromCharCode(...bytes))
    .replace(/\+/g, '-').replace(/\//g, '_').replace(/=+$/, '');

  async function signIn(returnTo = '') {
    if (!loginReady || signInPending || busy) return;
    signInPending = true;
    render();
    try {
      const verifier = base64url(crypto.getRandomValues(new Uint8Array(32)));
      const challenge = base64url(new Uint8Array(await crypto.subtle.digest('SHA-256', new TextEncoder().encode(verifier))));
      const state = base64url(crypto.getRandomValues(new Uint8Array(16)));
      try {
        sessionStorage.setItem(PKCE_KEY, JSON.stringify({
          verifier, state, createdAt: Date.now(),
          returnTo: Object.values(LOGIN_RETURN_PATHS).includes(returnTo) ? returnTo : '',
          // Only the fixed public clip survives a redirect. Never persist
          // private video bytes, filenames, or a caller-supplied media URL.
          publicSample: selectedPublicSample ? PUBLIC_SAMPLE_ID : ''
        }));
      }
      catch (_) { throw Error('Allow browser storage for this site, then try signing in again.'); }
      const url = new URL(cognitoDomain + '/oauth2/authorize');
      url.searchParams.set('client_id', clientId);
      url.searchParams.set('response_type', 'code');
      url.searchParams.set('scope', 'openid email profile');
      url.searchParams.set('redirect_uri', redirectUri);
      url.searchParams.set('identity_provider', 'Google');
      url.searchParams.set('code_challenge_method', 'S256');
      url.searchParams.set('code_challenge', challenge);
      url.searchParams.set('state', state);
      window.location.assign(url.toString());
    } catch (error) {
      signInPending = false;
      signInFeedback('Unable to open Google sign-in. ' + (error?.message || 'Please try again.'), 'error');
      render();
    }
  }

  async function finishSignIn() {
    const params = new URLSearchParams(window.location.search);
    const code = params.get('code');
    const error = params.get('error');
    if (!code && !error) return;
    history.replaceState(null, '', redirectUri + window.location.hash);
    if (error) {
      try { sessionStorage.removeItem(PKCE_KEY); } catch (_) {}
      signInFeedback('Google sign-in was rejected: ' + oauthFailure(error), 'error');
      return;
    }
    let pending;
    try { pending = JSON.parse(sessionStorage.getItem(PKCE_KEY) || 'null'); sessionStorage.removeItem(PKCE_KEY); }
    catch (_) { pending = null; }
    if (!pending || !pending.verifier || params.get('state') !== pending.state || Date.now() - pending.createdAt > 600_000) {
      signInFeedback('This sign-in attempt expired or could not be verified. Select Continue with Google to try again.', 'error');
      return;
    }
    try {
      const body = new URLSearchParams({
        grant_type: 'authorization_code', client_id: clientId, code,
        redirect_uri: redirectUri, code_verifier: pending.verifier
      });
      const response = await fetch(cognitoDomain + '/oauth2/token', {
        method: 'POST', headers: { 'Content-Type': 'application/x-www-form-urlencoded' },
        body, credentials: 'omit'
      });
      const result = await response.json();
      if (!response.ok || !result.access_token) {
        const denied = Error('Sign-in could not be completed.');
        denied.oauthCode = result.error;
        throw denied;
      }
      if (window.StrokeSenseSession) window.StrokeSenseSession.saveTokens(result);
      else sessionStorage.setItem(AUTH_KEY, JSON.stringify({
          accessToken: result.access_token, idToken: result.id_token || '',
          expiresAt: Date.now() + Math.max(0, Number(result.expires_in || 3600) - 60) * 1000
        }));
      signInFeedback('Google sign-in successful.', 'success');
      restorePublicSample = pending.publicSample === PUBLIC_SAMPLE_ID && !pending.returnTo;
      // Return only to this fixed same-origin path, never an arbitrary URL
      // supplied in a query string. The stored intent is used only after
      // OAuth state and PKCE verification have succeeded.
      if (Object.values(LOGIN_RETURN_PATHS).includes(pending.returnTo)) {
        window.location.replace(pending.returnTo);
        return;
      }
    } catch (error) {
      signInFeedback('Unable to complete Google sign-in: ' +
        oauthFailure(error?.oauthCode), 'error');
    }
    render();
  }

  async function api(path, { method = 'GET', body, signal } = {}) {
    if (window.StrokeSenseSession) await window.StrokeSenseSession.ensure();
    const auth = readAuth();
    if (!auth) throw Error('Your sign-in expired. Sign in with Google again.');
    if (!apiBase) throw Error('Analysis is temporarily unavailable. Please try again later.');
    const response = await fetch(apiBase + path, {
      method, signal, credentials: 'omit',
      headers: { Authorization: 'Bearer ' + auth.accessToken, ...(body ? { 'Content-Type': 'application/json' } : {}) },
      body: body ? JSON.stringify(body) : undefined
    });
    let payload;
    try { payload = await response.json(); } catch (_) { payload = {}; }
    if (!response.ok) {
      const code = payload.error?.code || '';
      const messages = {
        unauthorized: 'Your sign-in expired. Sign in with Google again.',
        backend_not_configured: 'Analysis is temporarily unavailable. Please try again later.',
        compute_not_configured: 'Analysis is temporarily unavailable. Please try again later.',
        premium_preview_unavailable: 'The private Premium preview is temporarily unavailable. Turn off the preview to use standard analysis.',
        premium_preview_forbidden: 'Premium preview access is not enabled for this account. Turn off the preview to use standard analysis.',
        free_quota_exhausted: window.StrokeSenseAllowance?.isWeekly
          ? 'This video exceeds your remaining 300 MB weekly allowance. Try a smaller video or wait for your next seven-day period.'
          : 'This video exceeds your remaining 300 MB free allowance. Try a smaller video if you have allowance left.',
        account_analysis_limit_reached: 'Your account has reached its daily or monthly analysis limit. Refresh to see when you can submit again.',
        analysis_limit_reached: 'The analysis service is temporarily limiting new submissions. Please try again later. Your personal upload allowance is shown separately.',
        analysis_limit_unavailable: 'Analysis availability could not be checked. Please refresh before starting a new analysis.',
        video_too_large: 'This video exceeds the 100 MB limit. Trim or compress it before trying again.',
        unsupported_media_type: 'Choose an MP4, MOV, or WebM video.',
        invalid_filename: 'Edit the analysis name above using 128 visible characters or fewer, then try again.',
        upload_expired: 'This upload expired. Please select the video and try again.',
        submission_uncertain: 'We could not confirm the submission. Check this analysis status before uploading the video again.',
        report_expired: 'This online report has expired. Use your downloaded copy or analyze the video again.',
        report_unavailable: 'This report is not available yet. Check the analysis status again shortly.',
        not_found: 'This analysis is unavailable. Open My Analyses to find your existing videos.'
      };
      const fallback = response.status === 401 ? messages.unauthorized :
        response.status === 403 ? 'This account cannot access the requested analysis. Open My Analyses for your own videos.' :
        response.status === 429 ? 'Too many requests. Wait a moment, then try again.' :
        'We could not complete this request. Please try again, or report the problem through Feedback.';
      const error = Error(messages[code] || fallback);
      error.code = code;
      error.status = response.status;
      if (response.status === 401 && readAuth()?.accessToken === auth.accessToken) {
        // Let the owner sign in again without losing the existing job ID.
        // clearAuth() is reserved for explicit sign-out because it forgets jobs.
        try { sessionStorage.removeItem(AUTH_KEY); } catch (_) {}
        window.StrokeSenseSession?.invalidate(auth.accessToken);
        window.StrokeSenseRecentAnalyses?.signedOut();
      }
      throw error;
    }
    return payload;
  }

  const stageOrder = ['upload', 'analysis', 'report'];

  function progress(label, percentage, detail = '', stage = 'analysis') {
    ui.progress.hidden = false;
    ui.progressBar.hidden = false;
    ui.status.textContent = label;
    // Percentages apply to transferred upload bytes or a finished report.
    // Batch currently reports states, not frame-level processing progress.
    if (typeof percentage === 'number' && Number.isFinite(percentage)) {
      const value = Math.max(0, Math.min(100, Math.round(percentage)));
      ui.percentage.textContent = value + '%';
      ui.progressBar.value = value;
      ui.progressBar.setAttribute('aria-label', stage === 'upload' ? 'Video upload progress' : 'Report readiness');
    } else {
      ui.percentage.textContent = 'Working…';
      ui.progressBar.removeAttribute('value');
      ui.progressBar.setAttribute('aria-label', 'Analysis is in progress; exact progress is unavailable');
    }
    ui.detail.textContent = detail;
    const stageIndex = stage === 'complete' ? stageOrder.length : stageOrder.indexOf(stage);
    stageOrder.forEach((name, index) => {
      const marker = ui.stages[name];
      marker.classList.toggle('is-complete', index < stageIndex);
      marker.classList.toggle('is-current', index === stageIndex);
      if (index === stageIndex) marker.setAttribute('aria-current', 'step');
      else marker.removeAttribute('aria-current');
    });
  }

  function stopProgress(label, detail, stage = 'analysis') {
    progress(label, null, detail, stage);
    ui.progressBar.hidden = true;
    ui.percentage.textContent = 'Stopped';
  }

  async function uploadMultipart(upload, signal, sourceFile) {
    const partSize = Number(upload.part_size_bytes);
    const partCount = Number(upload.part_count);
    if (!Number.isSafeInteger(partSize) || partSize < 5 * 1024 * 1024 ||
        !Number.isSafeInteger(partCount) || partCount < 1 || partCount > 10000 ||
        partCount !== Math.ceil(sourceFile.size / partSize)) {
      throw Error('The upload could not be prepared. Please try again.');
    }
    const parts = [];
    let nextPart = 1;
    let uploadedBytes = 0;
    progress('Uploading to private storage', 0, '0 of ' + partCount + ' parts uploaded.', 'upload');
    async function worker() {
      while (nextPart <= partCount) {
        const partNumber = nextPart++;
        const signed = await api('/uploads/part', {
          method: 'POST', body: { video_id: upload.video_id, part_number: partNumber }, signal
        });
        const target = new URL(signed.url);
        if (target.protocol !== 'https:') throw Error('The upload URL is not secure.');
        const start = (partNumber - 1) * partSize;
        const end = Math.min(partNumber * partSize, sourceFile.size);
        let response;
        try {
          response = await fetch(target.toString(), {
            method: 'PUT', body: sourceFile.slice(start, end), signal
          });
        } catch (error) {
          if (signal.aborted) throw error;
          throw Error('The connection to private video storage was interrupted. Your video is still selected. Check your connection and try again; if it continues, report it through Feedback.');
        }
        if (!response.ok) throw Error('Part of the video could not be uploaded. Check your connection and try again.');
        const etag = response.headers.get('ETag');
        if (!etag) throw Error('The upload could not be verified. Please try again or report the problem through Feedback.');
        parts.push({ part_number: partNumber, etag });
        uploadedBytes += end - start;
        progress('Uploading to private storage', uploadedBytes / sourceFile.size * 100,
          parts.length + ' of ' + partCount + ' parts uploaded.', 'upload');
      }
    }
    await Promise.all(Array.from({ length: Math.min(3, partCount) }, worker));
    return parts.sort((a, b) => a.part_number - b.part_number);
  }

  async function waitForAnalysis(jobId, signal, { autoDownload = true } = {}) {
    // A Fargate job can run for an hour; queueing and cold start add time.
    // Keep the most recent successful job ID as well, so the owner can reopen
    // the report after a refresh while it remains within its retention window.
    const deadline = Date.now() + 90 * 60 * 1000;
    while (Date.now() < deadline) {
      if (signal.aborted) throw Error('Upload cancelled.');
      const job = await api('/analysis/jobs/' + encodeURIComponent(jobId), { signal });
      const state = String(job.status || '').toLowerCase();
      if (['completed', 'succeeded', 'finished'].includes(state)) {
        pausedJobId = '';
        const reportAccessToken = readAuth()?.accessToken;
        const requireReportOwner = () => {
          if (signal.aborted || !reportAccessToken || readAuth()?.accessToken !== reportAccessToken) {
            clearReport();
            throw Error(signal.aborted ? 'Report loading stopped. Check analysis status to reopen it.'
              : 'Your sign-in expired. Sign in again to reopen your private report.');
          }
        };
        progress('Preparing your report', null, 'Your analysis is complete. Opening your private report.', 'report');
        const report = await api('/reports/' + encodeURIComponent(jobId), { signal });
        requireReportOwner();
        if (!report.download_url || new URL(report.download_url).protocol !== 'https:') {
          throw Error('The report is complete but a secure download URL is unavailable.');
        }
        ui.download.href = report.download_url;
        ui.download.textContent = 'Download report data (JSON)';
        privateContentToken = reportAccessToken;
        ui.result.hidden = false;
        // The report and media are independent: a failed optional HTML preview
        // must not prevent an owner from opening the annotated video.
        let reportDocument = { job_id: jobId };
        try {
          const response = await fetch(report.download_url, {
            method: 'GET', credentials: 'omit', cache: 'no-store', signal
          });
          const declaredLength = Number(response.headers.get('Content-Length') || 0);
          if (!response.ok || declaredLength > 32 * 1024 * 1024) throw Error('preview_unavailable');
          const document = await response.json();
          const reportTier = document.tier ?? 'free';
          if (!['free', 'paid'].includes(reportTier) ||
              document.schema_version !== 'strokesense-' + reportTier + '-report-v1' ||
              (job.tier && job.tier !== reportTier) ||
              document.job_id !== jobId || typeof document.report_html !== 'string' ||
              document.report_html.length > 24 * 1024 * 1024) throw Error('preview_unavailable');
          requireReportOwner();
          reportDocument = document;
          window.StrokeSenseAutoReportFrame?.attach(ui.reportFrame);
          ui.reportFrame.srcdoc = document.report_html;
          ui.reportPreview.hidden = false;
          downloadedReportUrl = URL.createObjectURL(new Blob([document.report_html], {
            type: 'text/html;charset=utf-8'
          }));
          ui.download.href = downloadedReportUrl;
          ui.download.download = 'strokesense-report-' + jobId + '.html';
          ui.download.textContent = 'Download HTML report';
          // Browser download policies differ; the visible link always remains.
          if (autoDownload) ui.download.click();
        } catch (_) {
          ui.reportPreview.hidden = true;
          ui.reportFrame.removeAttribute('srcdoc');
        }
        requireReportOwner();
        // Null means access was not checked successfully; it does not mean
        // the completed analysis has no video. Keep its job ID for retry.
        let artifacts = null;
        try {
          artifacts = await api('/reports/' + encodeURIComponent(jobId) + '/artifacts', { signal });
        } catch (_) { /* The media viewer offers an owner-authorized retry. */ }
        requireReportOwner();
        try {
          window.StrokeSenseMediaViewer?.render(reportDocument, artifacts, report.download_url);
        } catch (_) { /* A gallery issue must never invalidate a finished report. */ }
        feedback('Your report is ready. Download a copy to keep it; online copies are temporary.', 'success');
        progress('Report ready', 100, 'Your analysis is complete. You can view or download your report below.', 'complete');
        window.StrokeSenseRecentAnalyses?.notifyCompleted(jobId);
        return;
      }
      if (['failed', 'cancelled', 'error'].includes(state)) {
        forgetActiveJob(jobId);
        pausedJobId = '';
        throw Error('Analysis ' + state + '. Your reserved upload allowance will be returned automatically.');
      }
      // The status endpoint does not expose measured frame/processing progress.
      // Show the actual Batch lifecycle, with an indeterminate progress bar.
      const stages = {
        submitted: ['Analysis submitted', 'Your video is uploaded and waiting to enter the processing queue.'],
        pending: ['Waiting to start', 'Your video is uploaded. We are scheduling your analysis.'],
        runnable: ['Queued for processing', 'Your video is waiting for an available analysis slot. No action is needed.'],
        starting: ['Preparing your analysis', 'We are preparing to analyze your video. No action is needed.'],
        running: ['Analyzing your video', 'This may take several minutes. You can return to My Analyses to check progress.']
      };
      const [label, detail] = stages[state] || ['Checking analysis status', 'Waiting for the latest update on your video.'];
      progress(label, null, detail + ' Updates automatically.', 'analysis');
      await new Promise((resolve, reject) => {
        let timer;
        const onAbort = () => { clearTimeout(timer); reject(Error('Status check stopped.')); };
        signal.addEventListener('abort', onAbort, { once: true });
        timer = setTimeout(() => {
          signal.removeEventListener('abort', onAbort);
          resolve();
        }, 5000);
      });
    }
    throw Error('Your analysis is taking longer than expected. Select Check analysis status to continue checking the same video.');
  }

  async function startAnalysis() {
    if (window.StrokeSenseSession) await window.StrokeSenseSession.ensure();
    if (busy || pausedJobId || !backendReady || !readAuth() || !file || file.size > limit()) { render(); return; }
    if (!cpuAnalysisEnabled) return;
    if (analysisBlock()) { render(); return; }
    if (analysisNameError()) { render(); ui.analysisName?.focus?.(); return; }
    const token = readAuth().accessToken;
    const analysisName = selectedAnalysisName();
    busy = true;
    render();
    // Refresh before reserving bytes: another tab or device on this account
    // may have used allowance or submitted an analysis since page load.
    await refreshAccount();
    if (readAuth()?.accessToken !== token || analysisBlock()) {
      busy = false;
      render();
      return;
    }
    const usePremiumPreview = premiumPreviewAvailable() && ui.premiumToggle?.checked === true;
    activeVideoId = null;
    let jobSubmitted = false;
    let submissionAttempted = false;
    abortController = new AbortController();
    clearReport();
    feedback('');
    ui.cancel.hidden = false;
    render();
    try {
      progress('Checking analysis name', null, 'Checking your private history before uploading this video.', 'upload');
      const namesChecked = await checkAnalysisName(analysisName, abortController.signal);
      if (abortController.signal.aborted) throw Error('Upload cancelled.');
      if (readAuth()?.accessToken !== token) throw Error('Your sign-in changed. Sign in again before starting this analysis.');
      if (!namesChecked) feedback('Your existing analysis names could not be checked. Continuing with your chosen name.');
      progress('Preparing secure upload', null, 'Checking your remaining allowance and preparing a private upload.', 'upload');
      const sourceFile = file;
      const upload = await api('/uploads/start', {
        method: 'POST', body: {
          filename: analysisName, content_type: sourceFile.type || 'application/octet-stream',
          size_bytes: sourceFile.size, tier: 'free',
          ...(usePremiumPreview ? { compute_mode: 'premium_preview' } : {}),
          allow_admin_review: ui.adminConsent.checked === true
        }, signal: abortController.signal
      });
      activeVideoId = upload.video_id;
      void refreshAccount();
      window.StrokeSenseRecentAnalyses?.notifySubmitted(upload.video_id, analysisName, 'uploading');
      const parts = await uploadMultipart(upload, abortController.signal, sourceFile);
      progress('Verifying uploaded video', null, 'All parts transferred. Verifying your video before analysis.', 'upload');
      await api('/uploads/complete', {
        method: 'POST', body: { video_id: upload.video_id, parts }, signal: abortController.signal
      });
      feedback('Video uploaded privately. Starting your analysis…', 'success');
      progress('Submitting analysis', null, 'Your video is uploaded. Placing it in the analysis queue.', 'analysis');
      // Persist before the request: closing the tab or losing its response
      // must reconnect to this upload ID, never invite a duplicate submission.
      submissionAttempted = true;
      rememberActiveJob(upload.video_id);
      const job = await api('/analysis/jobs', {
        method: 'POST', body: { video_id: upload.video_id }, signal: abortController.signal
      });
      jobSubmitted = true;
      submissionAttempted = false;
      rememberActiveJob(job.job_id);
      window.StrokeSenseRecentAnalyses?.notifySubmitted(job.job_id, analysisName);
      activeVideoId = null;
      ui.cancel.hidden = true;
      feedback('Your video is uploaded and queued. You can return to My Analyses to check progress.', 'success');
      await waitForAnalysis(job.job_id, abortController.signal);
    } catch (error) {
      if (['duplicate_analysis_name', 'invalid_filename'].includes(error?.code)) lastNameError = error.message;
      if (['free_quota_exhausted', 'account_analysis_limit_reached', 'analysis_limit_reached', 'analysis_limit_unavailable'].includes(error?.code)) {
        admissionFailure = { token, code: error.code, message: error.message + ' Select Refresh to check availability again.' };
      }
      // Losing the submit response (including cancellation) does not prove
      // that processing never started. Preserve the ID and check its status.
      const uncertainSubmission = submissionAttempted &&
        (!error?.status || (error.status >= 500 && error.code !== 'premium_preview_unavailable') || error.code === 'invalid_state');
      if (activeVideoId && (error?.code === 'submission_uncertain' || uncertainSubmission)) {
        rememberActiveJob(activeVideoId);
        jobSubmitted = true;
      }
      // Once a job was submitted, only its server-side lifecycle can refund it.
      if (activeVideoId && !jobSubmitted) {
        forgetActiveJob(activeVideoId);
        try { await api('/uploads/abort', { method: 'POST', body: { video_id: activeVideoId } }); }
        catch (_) { /* The backend also reclaims abandoned reservations. */ }
        window.StrokeSenseRecentAnalyses?.notifyAborted(activeVideoId);
      }
      if (jobSubmitted && readActiveJobId()) pausedJobId = readActiveJobId();
      const cancelled = !jobSubmitted && abortController.signal.aborted;
      const networkFailure = error instanceof TypeError || /^(Failed to fetch|NetworkError|Load failed)$/i.test(error?.message || '');
      feedback(cancelled ? 'Upload cancelled. Your video was not submitted for analysis.' : networkFailure
        ? 'The connection to the analysis service was interrupted. Your video and analysis name are still selected. Check your connection and try again; if it continues, report it through Feedback.'
        : error?.message || 'The upload could not be completed. Check your connection and try again.', cancelled ? '' : 'error');
      stopProgress(cancelled ? 'Upload cancelled' : lastNameError ? 'Choose another analysis name' : pausedJobId ? 'Status check paused' : 'Analysis stopped',
        pausedJobId ? 'Use Check analysis status to reconnect to the same video without uploading it again.' :
          lastNameError ? 'Edit the analysis name beside your selected video. No new analysis was submitted.' :
          'No analysis is currently being checked. You can choose a video and try again.',
        jobSubmitted ? 'analysis' : 'upload');
    } finally {
      busy = false;
      activeVideoId = null;
      abortController = null;
      ui.cancel.hidden = true;
      ui.adminConsent.checked = false; // Each upload requires its own explicit opt-in.
      render();
      if (lastNameError) ui.analysisName?.focus?.();
      void refreshAccount();
    }
  }

  async function resumeAnalysis() {
    const jobId = readActiveJobId();
    if (!jobId || !readAuth() || !backendReady || busy) return;
    busy = true;
    abortController = new AbortController();
    ui.cancel.hidden = true;
    clearReport();
    feedback('');
    render();
    progress('Checking your analysis', null, 'Reconnecting to your saved analysis. Your video will not be uploaded again.', 'analysis');
    try {
      await waitForAnalysis(jobId, abortController.signal, { autoDownload: false });
    } catch (error) {
      // An expired/deleted/forbidden report cannot be recovered by polling.
      if ([403, 404, 410].includes(error?.status)) {
        forgetActiveJob(jobId);
        pausedJobId = '';
      } else {
        pausedJobId = readActiveJobId();
      }
      feedback(error?.message || 'Could not check your analysis. Check your connection and try again.', 'error');
      stopProgress(pausedJobId ? 'Status check paused' : 'Analysis unavailable',
        pausedJobId ? 'Select Check analysis status to reconnect without uploading again.' : 'Open My Analyses to find your other videos.', 'analysis');
    } finally {
      busy = false;
      abortController = null;
      render();
      void refreshAccount();
    }
  }

  ui.login.addEventListener('click', () => signIn());
  function signOut() {
    if (busy) return;
    clearAuth();
    pausedJobId = '';
    ui.progress.hidden = true;
    signInFeedback('Signed out. Your saved analyses remain in your account.');
    render();
  }
  ui.logout.addEventListener('click', signOut);
  window.StrokeSenseAuthActions = Object.freeze({ signIn, signOut });
  ui.input.addEventListener('change', () => setFile(ui.input.files[0]));
  ui.analysisName?.addEventListener('input', () => {
    if (busy) return;
    const wasNameError = Boolean(lastNameError);
    lastNameError = '';
    if (wasNameError) {
      feedback('Analysis name updated. Select Start analysis to check it and continue.');
      if (!pausedJobId) ui.progress.hidden = true;
    }
    render();
  });
  ui.chooseVideo?.addEventListener('click', () => {
    if (!busy && !pausedJobId) ui.input.click();
  });
  ui.accountRefresh?.addEventListener('click', refreshAccount);
  ui.premiumToggle?.addEventListener('change', () => {
    if (!premiumPreviewAvailable() && ui.premiumToggle) ui.premiumToggle.checked = false;
    render();
  });
  ui.clear.addEventListener('click', () => setFile(null));
  ui.dropzone.addEventListener('keydown', event => {
    if (event.key === 'Enter' || event.key === ' ') {
      event.preventDefault();
      if (!busy) ui.input.click();
    }
  });
  ui.dropzone.addEventListener('dragover', event => { event.preventDefault(); ui.dropzone.classList.add('is-dragover'); });
  ui.dropzone.addEventListener('dragleave', () => ui.dropzone.classList.remove('is-dragover'));
  ui.dropzone.addEventListener('drop', event => {
    event.preventDefault();
    ui.dropzone.classList.remove('is-dragover');
    if (busy) return;
    if (event.dataTransfer.files.length > 1) {
      feedback('Choose one video at a time. No files were added.', 'error');
      return;
    }
    if (event.dataTransfer.files.length) setFile(event.dataTransfer.files[0]);
  });
  ui.cancel.addEventListener('click', () => abortController?.abort());
  ui.run.addEventListener('click', startAnalysis);
  ui.resume?.addEventListener('click', resumeAnalysis);
  ui.video.addEventListener('error', () => {
    if (file && !busy) feedback('This browser cannot preview the video. You can still analyze it, or choose an MP4 with H.264 video for a browser preview.');
  });
  window.addEventListener?.('pageshow', event => {
    // Returning from a cancelled sign-in via Back can restore this page from
    // the browser cache, including its disabled "Opening Google" button.
    if (signInPending) {
      signInPending = false;
      render();
    }
    if (event?.persisted) {
      if (!readAuth()) {
        clearReport();
        window.StrokeSenseRecentAnalyses?.signedOut();
      }
      void refreshAccount();
    }
  });
  acceptLinkedJob();
  const returnAfterLogin = acceptLibraryLoginRequest();
  render();
  let observedIdentity = window.StrokeSenseSession?.identity(readAuth()) || '';
  window.addEventListener?.('strokesense:auth-changed', event => {
    const auth = readAuth();
    const identity = window.StrokeSenseSession?.identity(auth) || '';
    if (auth && identity === observedIdentity) {
      // Refreshing tokens does not change the owner of the current report,
      // allowance, or in-progress analysis.
      if (accountToken) accountToken = auth.accessToken;
      if (privateContentToken) privateContentToken = auth.accessToken;
      if (admissionFailure) admissionFailure.token = auth.accessToken;
      render();
      return;
    }
    if (observedIdentity || !auth) {
      abortController?.abort();
      clearReport();
      accountRequest += 1;
      accountSnapshot = null;
      accountToken = '';
      accountCheckedAt = null;
      accountLoading = false;
      legacyAccountEndpoint = false;
      admissionFailure = null;
      window.StrokeSenseRecentAnalyses?.signedOut();
      if (auth || event?.detail?.reason !== 'expired') {
        forgetActiveJob();
        pausedJobId = '';
      }
    }
    observedIdentity = identity;
    render();
  });
  const startup = finishSignIn().then(async () => {
    if (window.StrokeSenseSession) await window.StrokeSenseSession.ensure();
    void refreshAccount();
    // The recent-history script may have loaded before Cognito finished the
    // code exchange, so refresh its owner-only view once tokens are available.
    window.StrokeSenseRecentAnalyses?.refresh();
    if (returnAfterLogin) {
      // A header sign-in either returns a remembered visitor or starts Google.
      if (readAuth()) {
        window.location.replace(returnAfterLogin);
        return;
      }
      return signIn(returnAfterLogin);
    }
    return resumeAnalysis();
  });
})();
