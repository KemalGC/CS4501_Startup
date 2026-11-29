# Private Premium CPU preview

The public website continues to show **Premium · Coming soon**. An operator can
grant one verified Cognito account a private higher-CPU analysis option using
the existing AWS-dev queue. This is not a subscription or a paid-credit grant.

| Setting | Standard Free | Private preview |
| --- | ---: | ---: |
| Requested vCPUs | 2 | 4 |
| Requested memory | 4 GiB | 8 GiB |
| Inference/native threads | 2 | 4 |
| Quota/storage tier | Free | Free |
| Weekly allowance | 300 MB | Same shared 300 MB |
| Maximum video | 100 MB | 100 MB |
| Report access | 3 days | 3 days |

Both modes count toward the same signed-in account's submission allowance
(15/day and 50/month after the account-limit rollout). Another account's usage
cannot consume these slots. Four CPUs is an
allocation, not a promise of twice the speed or better model accuracy. The
planned public Premium 3 GB/week allowance and billing are separate work.

## What must already exist

Use the existing account `851226124502`, region `us-east-1`, AWS profile, and
`CS4501_StartupAws` checkout. The API must already have the verified `weekly-v1`
Free policy. The CPU queue must be enabled with at least four maximum vCPUs;
this helper does not increase that limit or any daily/monthly admission cap.

The intended account must have signed in to StrokeSense through Google at
least once. The helper resolves exactly one enabled Cognito user with a
verified matching email, confirms it with a second user read, and pins its
immutable `sub`. It never creates a Cognito user, marks an email verified,
changes passwords, grants an admin group, or stores an email in frontend code.

Deployment requires Python, the AWS CLI, and Docker Desktop in **Linux
container mode**, with enough local resources for a 4-CPU/8-GiB container.
The current source must be committed and tracked files clean. Ordinary
untracked IDE settings and the Terraform lockfile can remain in place.

## Read-only check

Run from IntelliJ's PowerShell terminal. Replace the example address with the
specific account you intend to authorize; do not commit it to the repository.

```powershell
& '.\infra\aws\deploy-premium-preview.ps1' `
    -Mode Check `
    -ExpectedAccountId '851226124502' `
    -AwsProfile 'strokesense-admin' `
    -PreviewEmail 'verified-account@example.com'
```

`Check` makes read-only cloud requests and prints `READY_TO_DEPLOY_PREVIEW` if
the account, active weekly policy, Lambda bindings, worker definition, existing
ECR repository, queue capacity, IAM policy, and JWT route template agree. It
prints no email, subject, environment dictionary, password, or access token.
It does not build an image, upload a file, modify a balance, or submit a job.

The `local_artifacts` object also checks the exact commit-tagged local Docker
image and the existing Lambda ZIP. `docker_image.status: verified` means the
image's Linux/amd64 metadata and revision label match the current source;
`lambda_zip.status: verified` means its application files match this checkout.
Missing or unverified artifacts are reported without rebuilding them. Docker
being unavailable is reported separately and does not hide the cloud preflight
result. `Check` does not run the local benchmarks or perform a registry login.

## Deploy

After updating the existing `aws-dev` checkout and refreshing the existing AWS
profile if needed, use the same arguments with `-Mode Deploy`:

```powershell
& '.\infra\aws\deploy-premium-preview.ps1' `
    -Mode Deploy `
    -ExpectedAccountId '851226124502' `
    -AwsProfile 'strokesense-admin' `
    -PreviewEmail 'verified-account@example.com'
```

The helper performs these operations in order:

1. Validate the existing account, identity, configuration, and weekly policy.
2. Build or verify a uniquely tagged Linux/amd64 CPU image from the clean Git
   commit. Benchmark the prepared 20-second clip locally at standard and
   private-preview allocations. Both must produce usable strokes and a valid
   real worker report before cloud changes begin.
3. Build the current API/reconciler ZIP, or reuse it only if its application
   files exactly match this checkout. The older weekly-only ZIP is insufficient
   for the new account endpoint and preview authorization logic.
4. Push only to the existing CPU ECR repository, compare the remote manifest
   with the exact locally benchmarked image, and use a digest-pinned reference.
   Register or reuse an otherwise unchanged CPU job definition revision.
5. Add a dedicated narrow `strokesense-aws-dev-preview-submit` inline policy
   for the existing queue and exact new definition, preserving the original
   API policy. Create or verify `GET /account` with the existing JWT authorizer
   and API integration.
6. Update reconciler and API code with revision guards and stable readiness
   checks. Preserve each function's existing environment and the API's active
   weekly policy; the reconciler may legitimately retain its older mode while
   settling both kinds of ledger records.
7. Switch the API to the verified worker definition and enable only the private
   preview gate for the verified subject. Read back the dependencies, functions,
   and public weekly health policy before reporting success.

The helper uses the existing resources. It does not submit a Batch analysis,
edit user balances, change queue/capacity/schedules, enable paid billing or
public paid CPU, or enable GPU processing. ECR stores the uploaded worker
image; actual analyses later use the existing metered AWS services.

The final JSON must include:

```json
{
  "status": "PRIVATE_PREVIEW_VERIFIED",
  "preview_account_verified": true,
  "private_profile": {
    "vcpus": 4,
    "memory_mib": 8192,
    "threads": 4,
    "quota_tier": "free"
  },
  "paid_billing_enabled": false,
  "paid_cpu_enabled": false,
  "gpu_enabled": false,
  "batch_jobs_submitted": 0
}
```

It also returns the exact source commit, image digest, job definition, measured
local benchmark times, active weekly policy, and Terraform reconciliation IDs.
This confirms the deployment configuration. It does not claim that an
authenticated browser analysis has been run.

## Verify in the website

Open the registered stable URL, `https://strokesense-aws-dev.vercel.app/demos/`,
and sign in to the intended Google account. The allowance card should show
remaining, used, and reserved bytes, and the actual renewal time. A new account
has no renewal date until its first upload reservation starts a period.

The private preview checkbox appears only when the API grants the capability.
Select it and choose the prepared sample, then click **Start analysis** when
you want to run a real job. The 7,773,815-byte clip follows the same private
multipart upload, reservation, submission, polling, and report process as an
uploaded video. A successful analysis consumes those bytes from the shared
Free allowance; failed analyses release their reservation. Other users still
see public Premium as Coming soon and cannot authorize the preview through
request fields or the static page.

## Stops and retries

Keep the prepared Docker image and ZIP. A rerun verifies them and reuses exact
matches from the same source commit; it still runs both local benchmarks before
cloud writes. The log explicitly says when the image and ZIP are reused. A new
source commit requires its own verified image; do not retag an older image as
the new commit. Start with `-Mode Check` after an interrupted or failed deployment.
No automatic rollback restores old code or disables weekly allowances.
No command in the helper submits an analysis merely to test the deployment.

### When Docker push stops

A stop at `CPU image push` occurs before this attempt changes the worker
definition, IAM policy, API route, Lambda code, or private-preview grant. Keep
the successfully prepared image and ZIP. The helper reads only the last 16,384
characters of each captured Docker stream for a known failure signature. It
prints a fixed diagnostic category and action, plus an allowlisted ECR action
name when available. Raw lines, signed URLs, credentials, local paths, account
attributes, and environment values are never echoed. Login still passes the
ECR password only through standard input.

| Diagnostic | Next check |
| --- | --- |
| `authentication_expired` / `authentication_required` | Refresh the existing AWS profile and inspect Docker's credential store. A later Deploy obtains a new registry login. |
| `credential_store` | Check Docker Desktop's credential helper without sharing its auth configuration. |
| `registry_access_denied` | Check the current principal's push permissions on the existing repository; the message may name an action such as `ecr:PutImage`. |
| `network_timeout` / `transfer_interrupted` / `dns_resolution` / `proxy_connection` | Check Docker Desktop's network, DNS, VPN, and proxy configuration. |
| `tls_certificate` | Check trusted certificates and any inspecting proxy; keep TLS verification enabled. |
| `local_storage_full` / `docker_unavailable` | Check local Docker disk space or start Docker Desktop in Linux-container mode. |
| `registry_rate_limit` / `registry_unavailable` | Check registry/service status before a later manual retry. |
| `immutable_tag` / `manifest_rejected` | Preserve the image and inspect the existing tag or manifest; do not overwrite it. |
| `unrecognized` | The bounded output did not match a known signature. Keep the artifacts and the safe failure message for further diagnosis. |

A successful registry login does not prove the principal can push an image.
AWS documents the relevant [Docker/ECR authentication errors](https://docs.aws.amazon.com/AmazonECR/latest/userguide/common-errors-docker.html)
and [repository push permissions](https://docs.aws.amazon.com/AmazonECR/latest/userguide/image-push-iam.html).
The helper does not grant these permissions, disable TLS, delete Docker data,
or retry automatically as part of diagnosis.

The helper is bounded to initial private activation and compatible retries.
If an already active API relies on the dedicated preview policy for its
current definition, the helper must not replace that permission with a new
definition before the API has moved. Such a later image upgrade stops for a
separately reviewed transition. Do not work around that stop by deleting the
policy, clearing the grant, or disabling weekly admissions.

## Reconcile Terraform before a later apply

This helper does not run Terraform or alter its state. Before any later
Terraform apply, preserve the live settings in your ignored local variables:

- `free_allowance_mode = "weekly"` and the existing byte limits.
- Existing CPU enablement, maximum vCPUs, and daily/monthly limits.
- `worker_image_digest` set to the verified `sha256:...` portion of the image
  returned by this deployment. It takes precedence over `worker_image_tag`.
- `enable_premium_cpu_preview = true` and `premium_cpu_preview_subs` containing
  the exact verified subject from the current API environment. Retrieve only
  that field privately; do not print the whole environment or commit it.
- Public paid/billing/GPU gates remain disabled.

The helper's final `terraform_reconciliation` object provides the import IDs
for `aws_apigatewayv2_route.authenticated["GET /account"]` and
`aws_iam_role_policy.premium_preview_submit[0]`. Import those only if they are
not already represented in the correct existing state. The CPU definition is
already managed at `aws_batch_job_definition.cpu`; inspect its tracked revision
and the proposed image-only update before applying. A normal plan may propose
another equivalent revision rather than adopting the helper's revision.
Do not remove or overwrite existing state automatically to force an import.

Review the complete plan for accidental worker rollback, preview revocation,
weekly-policy changes, capacity changes, or resource replacement. Apply only
the intended reconciled update. Do not copy the example tfvars wholesale over
the environment's existing values.
