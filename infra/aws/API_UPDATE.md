# Update the API while weekly allowances stay active

Use this helper for the allowance display and early analysis-limit checks. It
accepts an existing local or downloaded Lambda ZIP and verifies every
application source file against the current checkout before updating AWS.
Only Windows CRLF versus LF source line endings may differ; all other source
bytes must match. The upload hash always covers the exact original ZIP bytes.
The package must include the current account endpoint and admission checks.

The helper updates only `strokesense-aws-dev-api` code in account
`851226124502`, region `us-east-1`. If `GET /account` is missing, it adds the
route with the verified existing Cognito JWT authorizer, authorization scopes,
and API integration. It refuses to replace an existing route with different
security settings. Check mode makes only read requests.

## Prepare the package

Update the existing `aws-dev` checkout before using a downloaded ZIP. If its
application source differs from the checkout, the helper stops before cloud
changes. `-PackagePath` selects the exact file to verify and upload; keep that
file for any retry.

If you need to create a ZIP locally instead, run:

```powershell
& '.\infra\aws\build_lambda.ps1'
```

Python and the AWS CLI are required. Docker and a worker-image build are not
part of this update. Refresh the existing session when needed with
`aws login --profile strokesense-admin`.

## Check the exact ZIP

Run in the project's PowerShell terminal. Replace the path with the exact
downloaded ZIP, or use `'.\infra\aws\dist\strokesense-api-lambda.zip'` for a
local build.

```powershell
$apiPackage = 'C:\Users\kemal\Downloads\strokesense-api-lambda.zip'

& '.\infra\aws\deploy-api-update.ps1' `
    -Mode Check `
    -ExpectedAccountId '851226124502' `
    -AwsProfile 'strokesense-admin' `
    -PackagePath $apiPackage
```

Expect `READY_TO_UPDATE_API`. The result indicates whether code and account
routing need changes and confirms the active 300 MB per seven-day policy.
It prints no account subjects, credentials, or Lambda environment dictionary.

## Deploy and verify

Use the same exact package:

```powershell
& '.\infra\aws\deploy-api-update.ps1' `
    -Mode Deploy `
    -ExpectedAccountId '851226124502' `
    -AwsProfile 'strokesense-admin' `
    -PackagePath $apiPackage
```

Expect:

```json
{
  "status": "API_UPDATE_VERIFIED",
  "authenticated_account_route": "GET /account",
  "free_allowance": {
    "policy_version": "weekly-v1",
    "period_seconds": 604800,
    "limit_bytes": 300000000,
    "max_video_bytes": 100000000
  },
  "environment_changed": false,
  "private_preview_settings_changed": false,
  "worker_or_gpu_changes": false,
  "reconciler_changes": false,
  "user_data_edits": false,
  "batch_jobs_submitted": 0
}
```

Then refresh the analyzer while signed in. The Free allowance display should
show remaining, reserved, and used bytes, plus the weekly renewal time. Shared
daily/monthly availability is also returned by the account endpoint. A full
shared cap rejects a new upload before it reserves bytes or creates an S3
multipart upload. The final atomic admission check still applies if the last
slot is taken while another video uploads. Already admitted analyses continue
to completion when the account or shared limit becomes full.

The helper preserves the weekly mode, exact environment values, current
worker definition, and any existing private preview grant. It does not enable
Premium access, repair a failed worker-image push, update the reconciler,
change IAM/capacity/schedules, edit balances, or submit a test analysis.

## Interrupted updates and Terraform

If an operation fails, retain the ZIP and run Check again. A timed-out code
upload might already have succeeded; a retry verifies the package hash and
skips an identical deployed package. No automatic rollback disables weekly
allowances or restores old code. Each write is guarded by the API revision,
and the completed code hash, environment, and retained configuration must
match stable readiness reads.

The successful result includes `terraform_reconciliation.account_route_import_id`.
If this helper created the route and Terraform does not track it yet, import
that exact returned identifier into
`aws_apigatewayv2_route.authenticated["GET /account"]` before a later Terraform
apply. Do not import a route already tracked in state. This helper does not
run Terraform.
