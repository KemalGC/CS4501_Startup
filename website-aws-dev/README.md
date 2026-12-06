# StrokeSense production website

This directory is the AWS-backed StrokeSense website. Verified `main` source
is the release source for the `strokesense-review` Vercel project at
[strokesense-review.vercel.app](https://strokesense-review.vercel.app/).
The directory name is retained from the original AWS development work;
`aws-dev` is a legacy branch. The analyzer uses Cognito
sign-in, private S3 multipart uploads, and the AWS CPU analysis API. Without
that configuration it allows local video previews and explains why analysis
is unavailable. When real CPU analysis completes, it displays the self-contained HTML technique report
from private S3 JSON inside a restricted sandboxed iframe, with a separate
report download link.
The analyzer offers the actual self-contained HTML technique report as a
download for both the free demo and personal videos, including embedded
photos and charts. Personal analyses also request an HTML download automatically
after successful processing. The JSON envelope remains an internal transport
format and is not offered as a download. If the HTML cannot be loaded, guests
can retry the same run without spending another admission; signed-in visitors
can reopen the completed job from My Analyses.
The browser displays a horizontally scrollable, rower-by-rower frame gallery
using owner-scoped, signed S3 artifact URLs from `/reports/{job_id}/artifacts`
when available. For older reports it can display only bounded embedded PNG,
JPEG or WebP screenshots from the already downloaded report HTML; no report
HTML is inserted into the page outside the restricted report iframe. The
annotated video player is shown only when the backend provides an actual
private, signed MP4/WebM URL; legacy reports display an unavailable message.
Annotated playback and the rower frame gallery appear above the written report.

Dark mode is the default on every page, including the CSS fallback before
JavaScript runs. The theme preference key is versioned once to reset older
light-mode preferences. Explicit light or dark choices made after this release
are remembered across pages and applied before the stylesheets load. Every account-enabled page loads the shared
account-header stylesheet so the signed-in name, blue crossed-oars badge, and sign-out
button stay compact.

The uploader includes an unchecked, optional **administrator review** consent.
The `allow_admin_review` boolean is sent with `POST /uploads/start` and defaults
to false. Videos and reports are private by default; checking the box explicitly
allows an administrator to review that upload and analysis.

## Run locally

```bash
cd website-aws-dev
npm run test
npm run build
python -m http.server 8000 --directory dist
```

Open `http://localhost:8000/demos/` to test the sample, file validation,
the analyzer layout, and the no-backend state. Browser-based
Google login requires an **HTTPS deployment** and a configured Cognito client;
it will not work using the default blank configuration.

## Prepared sample and live allowance

The prepared sample is the first **20.000 seconds** of the supplied rowing
video, exported as a 1920×1080, 30 fps H.264 MP4. Its phone orientation is baked
in and its HDR source is converted to SDR BT.709 for browser playback. The
video-only export omits source audio, location metadata, and other data tracks.
The poster is a frame from the same clip. Both are static files under
`sample-media/`; the build includes them directly, without a Render proxy.

`rowing-20s.mp4` is **7,773,815 bytes**, with SHA-256
`05f0e673576a0ceb1f37eb83ca4a31ab9a0645f3535dc8432f0b56cb4a74186b`.
Select **Try the demo video** to run a separate guest analysis of the
fixed public sample without signing in. A pending session reconnects rather
than submitting a duplicate; a later deliberate run uses a new job.
Personal uploads still require Google sign-in.

The current CPU image prepares all 200 sampled frames of this exact 20-second
clip, its measurements, annotated video, report skeleton, and hash-bound Qwen
responses for six rowers at build time. Each new guest job verifies the sample
and artifact hashes, then generates Qwen responses for the remaining two rowers
and the crew summary. The report records prepared and live-generation
provenance. Other videos run through the normal analysis pipeline; an invalid
prepared bundle cannot be accepted as a successful cached result. See
[sample worker rollout](../infra/aws/SAMPLE_WORKER.md) for the complete contract.
Publishing website files alone does not update the worker image.

The authenticated `GET /account` response supplies the primary **Daily analyses**
panel: remaining submissions, the actual daily limit, and a timezone-labeled
reset time. The deployed policy allows 15 per day; the UI uses server counts
rather than inventing a balance. Monthly submissions appear on a compact line.
The **100 MB maximum per video** appears below those counts. Once the API
advertises `per-video-v1`, there is no aggregate upload balance, second meter,
weekly renewal, or upload-details dropdown. The account contract explicitly
uses `null` for all aggregate byte and period fields; it does not invent a
large remaining balance. Until that policy is activated, a concise notice and
the verified legacy upload balance remain visible so the page describes the
limit the service still enforces.

The page refreshes the account response after sign-in, before each new upload,
and after relevant upload/analysis transitions, and offers a manual Refresh
button. Personal submission counts require `admission.scope = "account"` and
`policy_version = "account-v1"`. The per-video policy additionally requires
`max_video_bytes = 100000000`, explicit null aggregate fields, and valid
personal admission counters. A video over 100 MB or an exhausted daily/monthly
submission cap disables Start; its click handler repeats the guard. Legacy
weekly/lifetime responses also enforce their remaining byte allowance. An
unreadable or malformed current response blocks new uploads.
Only a 404 from the older, absent account route falls back to existing server
authorization. No balance is invented. Already admitted jobs can finish and
open reports at zero remaining submissions or legacy byte allowance. The
legacy seven-day period starts with a successful upload reservation, not by
viewing the page; it is absent from the per-video policy.

The **Currently analyzing** card retains the active job ID through a refresh,
then obtains the file name, size, and status from the authenticated job endpoint.
It resumes status checks without submitting a second analysis or restoring a
stale browser-only video URL. An uploaded but unsubmitted job needs an explicit
**Start uploaded analysis** action with a fresh account eligibility check;
already-reserved bytes are not counted twice. An interrupted multipart upload
can be explicitly discarded to release its reservation. Sign-out or an account
change clears the previous account's card, and late responses cannot restore it.

During a backend rollout, an older response with unscoped admission counters is
treated as a temporary service-availability gate. Its counts are never labeled
as the user's personal limits. The new `account_analysis_limit_reached` error
identifies an individual limit; legacy `analysis_limit_reached` remains neutral
service-availability guidance until the backend is updated.

Both analyzer themes and embedded reports follow the selected site theme,
including the pale inline validation panels in already stored reports.

Public Premium cards retain **Coming soon**, with a gold crown and planned
faster turnaround, without byte-budget comparisons, CPU specifications, or an
unmeasured speed/accuracy claim. Only an account
whose server response grants `capabilities.premium_cpu_preview` can choose the
private 4-vCPU preview. That request still uses `tier: "free"` and adds
`compute_mode: "premium_preview"`; it uses the same Free account limits, 100 MB
upload cap, and three-day report access. The frontend contains no email
allowlist. See [private preview deployment](../infra/aws/PREMIUM_PREVIEW.md).

The public `/feedback/` page replaces the private feedback-study invitation.
Signed-in visitors can rate website usability from **1–5** and optionally leave
a comment (up to 1,000 characters) once every seven days. The form reads the
account's authoritative eligibility before submitting and shows its next
eligible date after acceptance. It retains the draft on rejected or ambiguous
requests and never automatically repeats a submission. Until the deployed API
supports the weekly contract, the submit button stays unavailable. The
server-side cooldown is atomic across browsers/devices; it does not depend on
local storage. Old `/study/` links redirect to `/feedback/`. See the
[review API rollout](../infra/aws/REVIEW_COOLDOWN.md).

The `/library/` page is a **private My Analyses history** for the signed-in
Google account. It requests only owner-scoped history from the AWS API using
the Cognito access token from the shared browser session. Entries show file name,
submission status, clip/analysis duration, dates and report availability, with
links back to `/demos/?job=<id>` to resume or download an available report.
Completed cards also offer **Watch annotated video** while the report is
available. The owner-authenticated `/reports/{id}/artifacts` request returns
a very short-lived signed S3 URL only when the annotated MP4 was published.
The browser checks its signature and exact dev bucket, then places it in a
native video player; no raw upload is substituted when annotated media is
missing or expired.
No video is permanently archived. Original-upload retention is configured by
`raw_upload_ttl_days` (seven days in Terraform defaults); incomplete multipart
uploads are cleaned up after one day. Free reports expire after three days,
and successful-job metadata expires seven days after the report period
(ten days after success). S3 lifecycle deletion is asynchronous; API access
checks enforce expiry separately. Deployment overrides can shorten retention.
Until the backend owner-scoped history route is deployed, the page shows a
one-time rollout notice for HTTP 404 rather than retrying in a loop.
If an owner has voluntarily permitted staff video review for a particular
job, their history card offers **Revoke staff access**. This sends the
owner-authenticated `POST /analysis/jobs/{id}/review` request with
`{"allow_admin_review":false}`. Revocation prevents new staff playback
authorization; existing video links may remain valid for up to 60 seconds,
and it cannot undo a copy already obtained.

The unlinked `/admin/` page is for separately authorized StrokeSense staff.
It lists **only owner-opted-in jobs** through `GET /admin/jobs`, shows analysis
wall time and other returned timing metrics, and requests a single temporary
video URL only after a staff member clicks a review button. Playback prefers
an annotated result when available, otherwise an original upload still within
retention. The AWS backend must verify both admin allowlisting and current
owner consent on every request; the static page's URL is not an access control.
The signed S3 playback URL lasts no longer than about 60 seconds and is not
printed in messages or persisted. No public navigation advertises `/admin/`.

## Vercel deployment

- Production project: `strokesense-review`
- Public website: <https://strokesense-review.vercel.app/>
- Repository: `KemalGC/CS4501_Startup`
- Root directory: `website-aws-dev`
- Release source: verified `main`; integration branch: `dev-consolidated`
- Framework: Other / static
- Build command: `npm run build`
- Output directory: `dist`

Releases are explicit. The repository's test workflows do not publish a Vercel
deployment or update the AWS worker. Check the production deployment's source
commit and assigned domain after releasing; a merged PR alone is not evidence
that the public site has changed. See the dated
[deployment snapshot](../docs/PROJECT_STATUS.md).

Set the following environment variables on the corresponding Vercel project,
using Production scope for the live site and Preview scope for branch previews.
The build writes
public coordinates into `dist/assets/aws-config.js`.

| Variable | Example | Purpose |
| --- | --- | --- |
| `STROKESENSE_AWS_API_URL` | `https://example.execute-api.us-east-1.amazonaws.com` | AWS HTTP API base URL |
| `STROKESENSE_COGNITO_DOMAIN` | `https://example.auth.us-east-1.amazoncognito.com` | Cognito managed login domain |
| `STROKESENSE_COGNITO_CLIENT_ID` | Cognito **public** app client ID | Public SPA OAuth client |
| `STROKESENSE_ENABLE_CPU_ANALYSIS` | `false` | Frontend safety switch: turn on only after AWS Batch and account admission guards are live and verified |
| `STROKESENSE_ENABLE_DEEP_ANALYSIS` | `false` | Must remain false until payment and GPU testing are approved |

Do not put Google client secrets, AWS secret keys, AWS session credentials,
Stripe API keys, or private tokens in these variables or in `NEXT_PUBLIC_*`
variables. AWS API actions are performed with Lambda's IAM execution role.

For Google sign-in, configure the Cognito app client's **allowed callback URL**
to match the actual URL of this site ending in `/demos/`; the Google OAuth
client's authorized redirect is Cognito's `/oauth2/idpresponse`, **not** the
Vercel URL. The browser uses Authorization Code + PKCE and AWS verifies JWTs
server-side. Preview branch URLs may differ between deployments, so prefer a
stable `strokesense-review.vercel.app` production domain.

### Troubleshoot Google login

1. Test first at `https://strokesense-review.vercel.app/demos/`, not a
   temporary Vercel preview deployment. Preview deployments can require a
   separate Vercel login, and each preview hostname needs its **own** exact
   Cognito callback URL if you want to test Cognito there.
2. The Cognito app client must allow the full callback URL
   `https://strokesense-review.vercel.app/demos/`, including the trailing slash.
   The Google Cloud OAuth **Web** client must authorize Cognito's redirect URL
   `https://strokesense-dev-851226124502.auth.us-east-1.amazoncognito.com/oauth2/idpresponse`.
3. With an AWS profile authorized for read-only Cognito calls, inspect **only**
   the non-secret fields below. Do not share OAuth codes, tokens, `ProviderDetails`
   or the Google client secret:

   ```powershell
   aws cognito-idp describe-user-pool-client `
       --region us-east-1 `
       --user-pool-id us-east-1_SACxYjDH5 `
       --client-id 2tjrv7rsu77hhbk45lrg0ii83p `
       --query 'UserPoolClient.{CallbackURLs:CallbackURLs,AllowedOAuthFlows:AllowedOAuthFlows,SupportedIdentityProviders:SupportedIdentityProviders}'

   aws cognito-idp describe-identity-provider `
       --region us-east-1 `
       --user-pool-id us-east-1_SACxYjDH5 `
       --provider-name Google `
       --query 'IdentityProvider.AttributeMapping'
   ```

4. If the Google account chooser works but the return to StrokeSense fails,
   the error code and description now appear in the **Your account** panel.
   Share only that error text for troubleshooting, never a callback URL that
   contains an authorization code. Google consent-screen test-user restrictions
   can also block accounts that aren't on an approved list.

## Product limits

- Free analysis: **100 MB max per video**, **15 analyses per day and 50 per
  month per account**. Once `per-video-v1` is activated, there is no combined
  weekly upload cap. The UI reads the active policy from the API and retains
  truthful legacy limit guidance until the backend update is verified.
- Premium remains **Coming soon**, with planned faster report turnaround.
  Features and limits will be announced before launch; the old public 3 GB
  weekly comparison has been removed alongside the Free aggregate cap.
  The prepared backend profile is 4 vCPUs / 8 GiB /
  four inference threads; Free uses 2 vCPUs / 4 GiB / two threads. The browser
  still submits only Free jobs. Billing and the Premium weekly allowance are
  not implemented. See [Premium CPU notes](../infra/aws/PAID_CPU.md).
- All sizes are decimal MB (1 MB = 1,000,000 bytes).
- Free reports: 72 hours; the gated paid backend retains reports for 30 days.
- Public-beta CPU analysis: **at most 15 job submissions per UTC day and
  50 per UTC month for each account**, enforced by DynamoDB transactions.
  One account's submissions do not consume another account's limit.
  Ten maximum Batch vCPUs supports five Free jobs or two paid jobs plus one
  Free job, only if the account's Fargate quota allows it. Allocation does
  not guarantee a proportional reduction in analysis time.
- A submitted job's identifier is held in per-tab session storage so returning
  to the same tab after a refresh can resume checking its report status.
- Uploads use S3 presigned multipart PUT URLs. Videos never pass through
  Vercel or API Gateway request bodies. The 750 MB paid code path is gated;
  the public Free limit is 100 MB per video.

## Remembered sign-in and account controls

The header on every page shows **Sign in**, or the current account name and
**Sign out**. Header sign-in returns through the registered `/demos/` callback
and only then follows a fixed same-origin destination for Home, My Analyses,
Feedback, or staff review. PKCE verifier and OAuth state remain in tab storage.

`assets/session.js` remembers the authenticated Cognito session on the current
website origin and uses the OAuth refresh-token grant to renew expired access
tokens without another interactive Google sign-in. It retains or replaces
refresh tokens as Cognito requires, serializes renewal across tabs when Web
Locks are available, and preserves the session through temporary network
errors. Existing access-only tab sessions migrate, but need one interactive
sign-in after expiry to obtain a refresh token. Browser storage restrictions
fall back to the current tab and in-memory session.

Explicit sign-out clears both storage copies and tells other open tabs to
clear account details and private views. Late token or history responses cannot
restore a signed-out session. AWS remains responsible for access-token
validation and ownership checks; decoded ID-token fields are display-only.

## API contract

The client uses an AWS HTTP API. Personal routes require authentication;
the fixed public sample uses an independent opaque guest token:

| Route | Description |
| --- | --- |
| `GET /public/sample` | Public sample availability, or the token-scoped current guest job; read-only |
| `POST /public/sample` | Admit one independent fixed-sample guest job under shared guest limits |
| `GET /account` | Read the signed-in user's Free allowance/renewal, individual admission counts/reset times, and private preview capability |
| `POST /uploads/start` | Reserve quota and authorize the compute mode; return `video_id`, `part_size_bytes`, `part_count` |
| `POST /uploads/part` | Sign the PUT for an upload part |
| `POST /uploads/complete` | Complete multipart upload using part ETags |
| `POST /uploads/abort` | Abort unsubmitted upload and release its reservation |
| `POST /analysis/jobs` | Submit a CPU job using the stored, authorized tier |
| `GET /analysis/jobs/{job_id}` | Poll the owner's analysis status |
| `GET /analysis/jobs?limit=20&cursor=...` | Paginated owner-scoped private history; returns `jobs` and an opaque `next_cursor` (never enumerate other users) |
| `POST /analysis/jobs/{job_id}/review` | Owner revokes previously granted staff video review (`{"allow_admin_review":false}`) |
| `GET /admin/jobs?limit=20&cursor=...` | Privileged paginated list of opted-in analysis records, including timing, without owner identity |
| `GET /admin/videos/{job_id}` | Privileged per-click access to a temporary annotated-or-original video URL, requiring current owner consent |
| `GET /reports/{job_id}` | Return a short-lived private report download URL |
| `GET /reports/{job_id}/artifacts` | Owner-scoped, short-lived annotated-video playback URL and per-rower snapshot/sequence frames; may be empty for older reports |
| `GET /feedback` | Signed-in account's next eligible review date; no review contents |
| `POST /feedback` | Signed-in website-usability rating (1–5) with optional comment, once per seven days |

The AWS backend must authorize ownership of every video/job and charge/release
quota atomically, including concurrent uploads, failed jobs and repeated
requests. The web client does not create paid credits, authorize payments, or
decide account eligibility.

## Approval boundary

Publishing the website does not deploy its AWS API, worker image, or private
account grant. Use the scoped deployment helper for the authorized private
preview, and verify its final result before claiming access is active.
The [API-only updater](../infra/aws/API_UPDATE.md) accepts a downloaded,
source-verified Lambda ZIP to deploy allowance/admission changes independently
of the worker-image push. The sample optimization requires the updated worker.
Additional infrastructure, paid billing, GPU work, or capacity changes require
their own authorization. Preserve the active per-video Free policy and the
legacy ledgers needed to settle previously admitted uploads during updates.

### Browser profile and free demo recovery

Click the signed-in name in the shared header to edit the display name, or reset it to the Google name. A successful change starts a ten-minute cooldown on this browser, with a live countdown in the editor. Existing names are preserved, and refresh, reset and sign-out/sign-in retain the cooldown. The preference is account-scoped and stored on this browser; it never changes Google/Cognito identity or report ownership. The latest guest demo has a dedicated workspace. On refresh, a tab-scoped opaque job token retrieves the same report and renewed media links using GET only. No report HTML or signed links are persisted, and refresh never submits a new analysis. A deliberate new demo run uses an independent job. The existing report retention still applies.
