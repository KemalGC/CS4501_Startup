# Independent anonymous demo analyses

Each visitor can start an individual analysis of the fixed 20-second public
sample. The first 15 seconds use verified prepared pose detections; the last
five seconds are freshly detected by the current CPU worker. All tracking,
stroke measurements, annotation and the full report are generated together.

A random 256-bit browser token is retained in sessionStorage while a run is
pending, so refreshes and retries reconnect instead of launching duplicate
jobs. A deliberate click after completing a report starts a new run. Tokens
are sent only in a dedicated request header and are not stored raw in AWS.
No guest can upload their own file, choose a job ID, list another guest's
reports, or access private authenticated routes.

Atomic DynamoDB transactions reserve one unique guest job and both independent
guest budgets before any S3 or Batch write. Default guest budgets are 50 new
attempts per UTC day and 250 per UTC month across all visitors, including failed
attempts. Personal 15/day and 50/month account limits stay unchanged. No new
AWS compute environment, table or worker image is required.

## Rollout

    git pull --ff-only origin aws-dev
    & .\infra\aws\build_lambda.ps1
    python .\infra\aws\deploy_guest_demo.py --mode Deploy --profile strokesense-admin

The helper revision-guards the API-only code update, preserves the active CPU
definition, and verifies both existing public routes and throttles. Tokenless
GET /public/sample must return per-visitor-v1 and ready without any job ID or
signed report links. This read-only check does not submit any Batch jobs.

The website uses the existing exact same-origin Vercel rewrite /guest-sample/.
The browser requires the new API mode before attempting POST. Until the API
upgrade completes, the button displays an upgrade message rather than silently
serving the old shared result. After deployment, test two independent browser
sessions and confirm different job IDs and separately generated reports.
Actual guest analyses incur the existing AWS usage charges. No authenticated
quota, report retention, worker binding or prior result is modified.
