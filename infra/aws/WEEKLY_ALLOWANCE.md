# Enable the weekly free allowance

The new Free allowance is **300 MB per account in each seven-day window**, with the existing **100 MB per video** limit. Premium is a **coming-soon** plan with a proposed **3 GB weekly allowance**. This rollout does not grant Premium access, enable billing, or launch analysis jobs.

## First migration: use the ordered helper

**For the first migration, run `deploy-weekly-allowance.ps1`. Do not use `terraform apply` to activate the new policy.** The existing API and scheduled reconciler must both receive ledger-aware code before the API admits weekly jobs. An earlier invocation of the old reconciler must also finish first. A simultaneous Terraform update does not establish that sequence.

The helper changes only the code of these existing functions and the API's two allowance settings:

| Function | Handler | Deployment order |
| --- | --- | --- |
| `strokesense-aws-dev-reconcile` | `aws_app.reconcile.lambda_handler` | First |
| `strokesense-aws-dev-api` | `aws_app.handler.lambda_handler` | Second |

Both functions receive the **same verified ZIP**. After verifying their code hashes, revisions, and readiness, the helper enables `FREE_ALLOWANCE_MODE=weekly` and `FREE_WEEKLY_BYTES=300000000` on the API. The reconciler settles each job according to its stored policy, so its admission-mode setting does not need to change during this rollout.

The website displays the weekly plan as active only after `/health` advertises the matching policy. Publishing the website or merging this code alone does not activate the allowance in the running backend.

## 1. Open the updated `aws-dev` source

Use the `aws-dev` checkout containing this change. If your existing IntelliJ project is still on the old GPU branch, create a separate worktree to preserve that branch and its local files. Run this block in IntelliJ's PowerShell terminal; choose another unused destination if this folder already exists:

```powershell
& {
    $ErrorActionPreference = 'Stop'
    Set-Location 'C:\Users\kemal\IdeaProjects\CS4501_StartupAws'

    git fetch origin aws-dev
    if ($LASTEXITCODE -ne 0) { throw 'Git fetch failed.' }

    git worktree add --detach '..\CS4501_StartupAws_Weekly' origin/aws-dev
    if ($LASTEXITCODE -ne 0) { throw 'Could not create the separate checkout. Keep the existing folder and choose an unused destination.' }
}
```

This checks out the remote `aws-dev` source without resetting or deleting the GPU project. Run the remaining commands in the new directory.

## 2. Build, test, and deploy

Requirements are Python 3.10 or newer, PowerShell, and AWS CLI v2. Use the existing `strokesense-admin` profile for account `851226124502`. If the CLI says the session has expired, refresh that profile first:

```powershell
aws login --profile strokesense-admin
```

Then run this complete block:

```powershell
& {
    $ErrorActionPreference = 'Stop'
    Set-Location 'C:\Users\kemal\IdeaProjects\CS4501_StartupAws_Weekly'

    python -m pip install 'boto3==1.44.13'
    if ($LASTEXITCODE -ne 0) { throw 'Could not install the tested SDK.' }

    Push-Location '.\strokesense'
    try {
        python -m unittest discover -s aws_app -p 'test_*.py' -q
        if ($LASTEXITCODE -ne 0) { throw 'Backend tests failed.' }
    }
    finally {
        Pop-Location
    }

    python -m unittest discover -s infra/aws -p 'test_deploy_weekly_allowance.py' -q
    if ($LASTEXITCODE -ne 0) { throw 'Deployment checks failed.' }

    & '.\infra\aws\build_lambda.ps1'

    & '.\infra\aws\deploy-weekly-allowance.ps1' -Mode Deploy -ExpectedAccountId 851226124502 -AwsProfile strokesense-admin
}
```

The code-signature change for private media is included in this API package. A new worker image is not required for that fix.

The deployment deliberately waits for the reconciler's configured maximum runtime plus five seconds before enabling weekly admissions. With the current 120-second timeout, this is about **125 seconds**, plus ZIP upload and function-update time. Progress messages during that wait are expected.

To inspect the prepared ZIP and live configuration without changing anything, use the same helper with `-Mode Check`. `READY_TO_DEPLOY` means its preflight passed; it does not mean the deployment has happened. `-Mode Deploy` performs the update directly after its checks and does not ask another confirmation question.

## 3. Verify the result

A successful helper run finishes with JSON containing `"status": "VERIFIED"` and this policy:

```json
{
  "policy_version": "weekly-v1",
  "period_seconds": 604800,
  "limit_bytes": 300000000,
  "max_video_bytes": 100000000
}
```

You can independently read the public capability response:

```powershell
Invoke-RestMethod 'https://jzk7fbck01.execute-api.us-east-1.amazonaws.com/health' | ConvertTo-Json -Depth 4
```

It must report `quota_ledger_version: 1` and the weekly policy above. Refresh the website after this succeeds. Until then, the website retains its current allowance wording and labels weekly availability as coming soon.

This verification proves the deployed code and advertised allowance policy. It does not submit a video or prove that a new analysis job has completed. A normal signed-in analysis is a separate end-to-end check.

## What the helper protects

The helper verifies the expected account, region, function names, roles, Python runtime, architecture, handler names, bucket/table bindings, and disabled billing/GPU gates. The public health and essential upload/settlement routes must point to the same unqualified API function. The reconciliation schedule must have exactly one target, the expected unqualified reconciler.

It compares every packaged application module with the current checkout, checks that boto3 and botocore are packaged, and rechecks the ZIP hash before each upload. Each code/configuration write uses the current Lambda `RevisionId` to prevent overwriting a concurrent deployment. After the write, it waits for `State=Active` and `LastUpdateStatus=Successful`, verifies the exact intended code hash and environment plus preserved function settings, and confirms the settled revision in two consecutive successful reads. It does not assume the initial update response contains the final revision. AWS's [function-updated-v2 waiter](https://docs.aws.amazon.com/cli/latest/reference/lambda/wait/function-updated-v2.html) likewise tracks `LastUpdateStatus` for update completion.

Before weekly activation, the helper checks that both verified function snapshots still match after the reconciliation wait. Unexpected code, configuration, environment, or a changed settled revision stops the rollout. Dynamic AWS status metadata is not treated as a user configuration change.

Lambda replaces the entire environment map when one variable is changed. The helper therefore carries existing variables forward in memory, changes only the two allowance keys, and sends a private temporary JSON request. It does not print the environment or write a persistent configuration export. The temporary request is removed even if the update fails. AWS documents the replacement behavior and revision safeguard in [Working with Lambda environment variables](https://docs.aws.amazon.com/lambda/latest/dg/configuration-envvars.html); the code-upload revision and hash fields are documented in [update-function-code](https://docs.aws.amazon.com/cli/latest/reference/lambda/update-function-code.html).

There are no direct edits to account balances, job records, or user tables. There is no Terraform apply, IAM change, worker-image update, GPU launch, scheduler change, or analysis submission in the helper.

## Allowance behavior after activation

The first successful weekly reservation anchors an account's seven-day windows. Each following window has a fresh 300 MB allowance; unused capacity does not carry over. Reservation, consumption, and refund operations remain atomic with the associated job record.

Existing lifetime balances and jobs are retained. New weekly jobs use a separate period ledger and record their policy/window identity. A delayed success or failure settles against that job's original period, rather than increasing or decreasing a later week's allowance. The updated reconciler understands both the old and new job formats.

The existing shared analysis-admission caps remain in effect. Having weekly megabytes available does not bypass a site-wide job cap. The 100 MB file limit and three-day report retention are also unchanged by this rollout.

## If deployment stops

If either code update fails, the helper does not enable weekly admissions. A partially updated reconciler is compatible with old lifetime jobs. Resolve the stated issue, rebuild if the source/ZIP changed, and rerun `-Mode Deploy`.

If activation succeeds but health verification fails, the helper restores the previous API allowance gate **only if its verified settled activation revision and configuration still match**. Both updated code packages remain deployed. If the update outcome was never verified, or another operator changed the function, automatic rollback stops and explains that manual verification is required.

### Retry after the old revision-check error

An earlier helper could stop with `changed after this rollout's update; activation was stopped` even when the intended code update completed under a different final revision. That message alone does not establish that another operator changed the function. The corrected helper verifies the intended final contents and settings, retains revision guards on writes, and uses the settled revision for later checks.

Pull the corrected helper into your `aws-dev` checkout and **keep the existing ZIP**. This correction changes deployment tooling, tests, and this guide; it does not change the packaged `strokesense/aws_app` source, so a ZIP built from `c9426c8` remains usable. The helper still checks every packaged source byte before any upload.

From the repository root, inspect the existing package and current function readiness:

```powershell
& '.\infra\aws\deploy-weekly-allowance.ps1' -Mode Check -ExpectedAccountId '851226124502' -AwsProfile 'strokesense-admin'
```

If it reports `READY_TO_DEPLOY`, retry with the same ZIP:

```powershell
& '.\infra\aws\deploy-weekly-allowance.ps1' -Mode Deploy -ExpectedAccountId '851226124502' -AwsProfile 'strokesense-admin'
```

If the reconciler already has that exact ZIP, the helper skips its code upload and proceeds with the remaining stages. A readiness failure, different application source, concurrent configuration change, or `DISABLE_WEEKLY_BEFORE_CODE_UPDATE` result requires following the specific reported recovery; do not rebuild or disable safeguards just to bypass the check.

### Diagnose an AWS CLI upload failure

An AWS CLI exit code such as `255` does not identify why an upload failed. AWS documents `255` as a [general catch-all error](https://docs.aws.amazon.com/cli/latest/topic/return-codes.html). A lost response also does not prove that AWS rejected the update. Keep the original ZIP and check the current deployed code before retrying.

Pull the latest deployment tooling, then run this from the repository root:

```powershell
& '.\infra\aws\deploy-weekly-allowance.ps1' -Mode Diagnose -ExpectedAccountId '851226124502' -AwsProfile 'strokesense-admin'
```

`Diagnose` verifies the account and package, reads both functions' current readiness and code-hash matches, and reports the API's allowance mode. If the API already has the exact ZIP, it skips the upload check. If the API is not ready, it reports that state instead of attempting an update. Otherwise it validates the same ZIP and current revision with `update-function-code --dry-run --no-publish`. AWS documents [`--dry-run`](https://docs.aws.amazon.com/cli/latest/reference/lambda/update-function-code.html) as checking request parameters and permissions without modifying function code. The diagnostic then reads the functions again to identify changes during the check.

The diagnostic makes no code or environment changes and does not activate weekly allowances. It is separate from the full deployment preflight: a successful dry run is not proof that the rollout has completed. Share the resulting diagnostic JSON, including the API upload check, to determine the next step. The same ZIP remains usable when only deployment tooling has changed.

CLI failures now report a recognized AWS error code or a fixed category such as a connection timeout, TLS validation failure, credential failure, or revision conflict. The helper requests [structured CLI errors](https://docs.aws.amazon.com/cli/latest/userguide/cli-usage-error-format.html) in its child process and also handles older CLI text errors. Raw messages, environment values, credential-bearing URLs, and private file paths remain suppressed. An unknown error stays unknown; the helper does not infer its cause from the exit code or automatically retry a write.

To disable new weekly admissions while keeping ledger-aware code:

```powershell
& '.\infra\aws\deploy-weekly-allowance.ps1' -Mode DisableWeekly -ExpectedAccountId 851226124502 -AwsProfile strokesense-admin
```

This mode verifies the Lambda configuration and changes only the API gate. It can close the gate even if public health is unavailable; an unavailable health endpoint is then reported separately rather than preventing recovery.

**Do not restore the older API or reconciler binaries after any weekly job has been admitted.** Old code does not understand the weekly job markers. Disabling the gate is the supported rollback: the new code continues to settle existing weekly and lifetime jobs correctly.

Terraform source now expresses weekly mode as the desired state, so a later reviewed apply retains the policy after successful rollout. Keep the newly built ZIP at `infra/aws/dist/strokesense-api-lambda.zip` for that future plan. If you intentionally disable weekly mode for longer, set `free_allowance_mode = "lifetime"` in your maintained Terraform inputs before the next reviewed plan; otherwise the desired weekly setting will re-enable it. The first migration still requires the sequenced helper above.
