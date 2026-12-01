# Anonymous free sample analysis

The public analyzer offers the fixed 20-second sample without an account.
The first visitor each UTC day starts a standard 2-vCPU analysis; later
visitors share that result. The atomic deterministic job key permits at most
one new anonymous Batch submission per UTC day. Failed/ambiguous submissions
are not automatically retried. The sample is packaged with the API, verified
by exact length and SHA-256, then written to its own reserved service-owned
input key. No anonymous upload, file, key, owner, compute option, or job ID
is accepted. The existing worker, including its prepared-sample cache, is
unchanged. All personal routes still require JWT and the same account limits.

## Rollout from the existing AWS checkout

1. Update the aws-dev checkout; do not overwrite local edits.
2. Run infra/aws/build_lambda.ps1 to build the verified API ZIP.
3. Run python infra/aws/deploy_guest_demo.py --mode Check
4. Run python infra/aws/deploy_guest_demo.py --mode Deploy

This does not start a Batch job or change worker images, billing gates,
Cognito, user data, account limits, Lambda environment, or reconciler code.
It adds the two public routes to the existing auto-deploying API and sets
per-route throttles. The first real visitor triggers the bounded shared job.
If the worker is an older image, it still performs the real sample analysis;
prepared-cache eligibility depends on the worker version.

Check GET /public/sample without credentials (read-only), then open /demos/
in a signed-out browser and select Try the demo video. Test personal upload still
requires sign-in. Do not use live POST as an automated health check, because
it may submit a real Batch job. The printed Terraform import IDs should be
imported into aws_apigatewayv2_route.public_sample["GET /public/sample"] and
aws_apigatewayv2_route.public_sample["POST /public/sample"] if not already
tracked, before a future Terraform apply.

The Vercel site uses a single exact same-origin rewrite at /guest-sample/ to
GET/POST /public/sample on the AWS development API. This avoids browser
cross-origin request failures for guest status and submission. The trailing
slash is intentional to avoid a redirect. No private routes are proxied.
The browser still downloads signed report/media URLs under the existing
S3 CORS policy. The public GET through Vercel is a read-only smoke check;
POST can start the shared job and should be tested explicitly by a visitor.

The rollout now requires a successful live, unauthenticated GET response before
printing GUEST_DEMO_DEPLOYED. If AWS returns HTTP 404, the operator must inspect
the guest route deployment; a configured route is not proof of availability.
This smoke check never starts a Batch job and never prints signed media URLs.

The live worker must use the current sample cache boundary: first 15 seconds of
pose detections reused, final five seconds freshly detected, full-clip tracking
and report generation. See SAMPLE_WORKER.md for the separate worker rollout.
