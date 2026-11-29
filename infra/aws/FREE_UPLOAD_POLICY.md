# Free uploads: individual submission counts and 100 MB per video

The desired policy is **15 analysis submissions per signed-in account per UTC
day, 50 per UTC calendar month, and 100,000,000 bytes (100 decimal MB) per video**.
New Free uploads have no aggregate weekly or lifetime byte cap. The seven-day
feedback cooldown, report retention, private preview grants, and worker capacity
are unchanged.

This is an AWS backend migration as well as a website change. Publishing the
website or hiding a byte meter does not activate it. Until the verified AWS
update below succeeds, the website continues to honor and display the policy
returned by the existing API.

## Bounded deployment

Use the existing `aws-dev` checkout and AWS profile. The helper is restricted to
account `851226124502`, region `us-east-1`, and the two existing functions:
`strokesense-aws-dev-api` and `strokesense-aws-dev-reconcile`.

1. Verify the ZIP contains exactly this checkout's non-test `aws_app` Python
   sources (LF/CRLF differences are accepted), plus the required SDK files. The
   exact archive hash is retained and rechecked before each upload.
2. Verify the current weekly or per-video policy, the existing authenticated
   account route and Cognito binding, individual limits of 15/day and 50/month,
   the unqualified API routes, and the scheduled reconciler target.
3. Update the reconciler code, then the API code, using their current Lambda
   `RevisionId` values. Code and environment/configuration must match two
   consecutive successful readiness observations. Existing preview, worker,
   credentials, memory, timeout, and other configuration values are preserved.
4. Before first activation, wait out the reconciler timeout plus five seconds
   from observing its new ready code. This is normally about 125 seconds,
   partly overlapping the API upload. A manual retry repeats this drain when
   the policy is not yet active, including when the ZIP is already installed.
5. Change only the API environment key `FREE_ALLOWANCE_MODE` to `per_video`.
   Re-read both function identities and all route/sign-in/schedule bindings;
   verify the live public policy and both individual submission limits.

No worker image is built or pushed, Batch job is submitted, API route is edited,
IAM permission is added, or user/job record is rewritten. Failed operations do
not trigger automatic write retries or rollback. Keep the ZIP and run `Check`
before deciding whether to retry `Deploy`.

## Run from IntelliJ's PowerShell terminal

After pulling the reviewed `aws-dev` source, run this block in the existing
project. It builds a new local ZIP containing both Lambda entry points. The ZIP
used by an older weekly/Premium helper is not sufficient unless this helper
verifies it against the current checkout.

```powershell
& {
    $ErrorActionPreference = 'Stop'
    Set-Location 'C:\Users\kemal\IdeaProjects\CS4501_StartupAws'

    $branch = git branch --show-current
    if ($LASTEXITCODE -ne 0 -or $branch -ne 'aws-dev') {
        throw 'Expected the aws-dev branch. Keep your files and check the branch.'
    }
    $trackedChanges = @(git status --porcelain --untracked-files=no)
    if ($LASTEXITCODE -ne 0 -or $trackedChanges.Count -gt 0) {
        throw 'Tracked source changes need review before building the deployment package.'
    }
    git pull --ff-only origin aws-dev
    if ($LASTEXITCODE -ne 0) { throw 'Git pull failed.' }
    $localCommit = git rev-parse HEAD
    if ($LASTEXITCODE -ne 0) { throw 'Could not read the local commit.' }
    $remoteCommit = git rev-parse origin/aws-dev
    if ($LASTEXITCODE -ne 0 -or $localCommit -ne $remoteCommit) {
        throw 'The checkout has additional local commits. Review them before deploying.'
    }

    aws login --profile strokesense-admin --region us-east-1
    if ($LASTEXITCODE -ne 0) { throw 'AWS sign-in failed.' }

    & '.\infra\aws\build_lambda.ps1'
    $arguments = @{
        ExpectedAccountId = '851226124502'
        AwsProfile = 'strokesense-admin'
    }
    & '.\infra\aws\deploy-free-upload-policy.ps1' -Mode Check @arguments
    & '.\infra\aws\deploy-free-upload-policy.ps1' -Mode Deploy @arguments
    & '.\infra\aws\deploy-free-upload-policy.ps1' -Mode Verify @arguments
}
```

`Check` and `Verify` are read-only. `Deploy` performs its own fresh preflight;
it never trusts the result of a previous terminal invocation. Both successful
Deploy and Verify finish with:

```json
{
  "status": "FREE_UPLOAD_POLICY_VERIFIED",
  "free_allowance": {
    "policy_version": "per-video-v1",
    "period_seconds": null,
    "limit_bytes": null,
    "max_video_bytes": 100000000
  },
  "analysis_admission": {
    "policy_version": "account-v1",
    "scope": "account",
    "daily_limit": 15,
    "monthly_limit": 50
  },
  "aggregate_free_byte_limit": null
}
```

Refresh [the analyzer](https://strokesense-review.vercel.app/demos/) after that
result. Its primary allowance is the account's daily/monthly submission count.
Individual count resets use UTC day/month boundaries and show the user's local
time; there is no weekly upload-byte renewal for the per-video policy.

For an interrupted attempt, preserve the generated ZIP and rerun only the three
`Check`, `Deploy`, `Verify` commands with the same arguments. An already matching
Lambda package is reused. An already fully verified deployment makes no writes.
If the ZIP or checkout changed, rebuild before a new rollout.

## Existing jobs and Terraform

Each newly created Free job records `free_quota_policy=per-video-v1`. Those jobs
neither reserve nor consume the old byte ledger. Existing weekly-v1, legacy
lifetime, and paid jobs retain their original reservation/settlement logic, even
when completion or failure occurs after the migration. Existing monthly/daily
submission counters continue unchanged. The worker uses S3 and its unchanged
compute profile; it does not enforce or settle the account byte ledger.

Leave `FREE_WEEKLY_BYTES`, `FREE_LIFETIME_BYTES`, and existing user ledger rows
intact. Removing them, setting them to zero, or increasing them artificially is
not this migration. The reconciler's mode may remain at its previous value;
settlement uses the immutable policy stored on each job, not that setting.

Before a future reviewed Terraform plan, set `free_allowance_mode = "per_video"`
in the existing local variables and keep `free_max_video_bytes = 100000000`.
Retain the legacy byte settings for older jobs. Terraform may then align the
reconciler's otherwise unused mode with the API. Do not use a whole-stack apply
to perform the initial code-staging and drain sequence.

The older `deploy-weekly-allowance`, `deploy-api-update`,
`deploy-review-cooldown`, and `deploy-premium-preview` helpers reject a
`per_video` API. Do not bypass their check or rerun an old retained rollout to
re-enable weekly limits; use this helper for the new policy. Private Premium
worker activation remains a separate deployment that must retain these Lambda
changes when adapted to this policy.
