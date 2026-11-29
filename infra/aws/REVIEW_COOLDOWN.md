# Weekly reviews and individual analysis limits

The same API update moves analysis admission from shared counters to counters
for each authenticated account. The requested settings allow **15 submissions per
UTC day and 50 per UTC month per account**. Another account cannot consume these
slots. The separate **300 MB every seven days** allowance is unchanged.

Existing shared counts are not assigned to any user; individual counts begin
with this rollout. Existing in-progress jobs keep their state and are not
submitted again. Failed or ambiguous Batch submission attempts still consume
one individual submission slot, because an uncertain response can mean that
AWS accepted the job. Failed analyses return reserved upload bytes as before.

The legacy `CPU_GLOBAL_DAILY_LIMIT` and `CPU_GLOBAL_MONTHLY_LIMIT` environment
names are retained for compatibility, but the new API applies their numeric
values per account. This helper sets the API's daily value to `15`, preserving
the existing monthly value and all other variables. No table schema or IAM
change is needed for this change in counter keys.

## One review every seven days

The feedback page requires sign-in and lets each Cognito account send one
accepted review every **604800 seconds**. It displays the next eligible date
from the API. Failed validation or rejected daily limits do not start a
cooldown. A transaction writes the cooldown marker, daily counters and review
together, so two tabs or devices cannot both submit at once.

The review itself still contains no account identifier or email. The separate
cooldown key is `cooldown#<sha256(Cognito sub)>`. The status route reads only
these markers and returns no review contents. Existing reviews were anonymous
and cannot be assigned back to accounts; cooldowns begin with the first
accepted review after deployment.

## Deploy the API change

The website can be published separately. It keeps feedback submission disabled
until the API returns the weekly eligibility contract. Do not describe that
browser safeguard as a deployed server limit.

If an older, retained Premium image/ZIP rollout is still pending, finish it
**before this review deployment**. That older helper also updates the API ZIP
and would otherwise replace the weekly review code. A downloaded review bundle
can run outside the original checkout to preserve its exact image source pin.

Using an updated checkout with a matching built API ZIP, run:

```powershell
& '.\infra\aws\deploy-review-cooldown.ps1' `
    -Mode Check `
    -ExpectedAccountId '851226124502' `
    -AwsProfile 'strokesense-admin'

& '.\infra\aws\deploy-review-cooldown.ps1' `
    -Mode Deploy `
    -ExpectedAccountId '851226124502' `
    -AwsProfile 'strokesense-admin'
```

Check is read-only. Deploy is restricted to the existing account and region.
It verifies the exact API source/ZIP, Lambda runtime and revision, current
weekly allowance, existing Cognito authorizer and unqualified Lambda
integration, and the current routes and API role policies. It then:

1. Adds the dedicated `strokesense-aws-dev-feedback-cooldown` inline policy to
   `strokesense-aws-dev-api`, permitting only `dynamodb:GetItem` on the existing
   feedback table with `dynamodb:LeadingKeys` matching `cooldown#*`.
2. Changes the existing `POST /feedback` route to the verified JWT authorizer.
3. Updates only the API code using its current Lambda revision as a guard.
4. Sets the API daily limit to `15` after its new code is ready. A fresh read and
   revision guard preserve every other environment value.
5. Creates `GET /feedback` with the same verified JWT binding if it is missing.
6. Rechecks the routes, role policies, Lambda settings and public health policy.

Success is `WEEKLY_REVIEWS_VERIFIED`, with
`individual_submission_limits_verified: true`. No worker or reconciler code changes, user
data edits, review submissions or analysis jobs are made. The only environment
key the helper may change is `CPU_GLOBAL_DAILY_LIMIT`, to `15`.
Existing Premium entitlements and worker bindings remain in the environment.
The public `/health` response adds:

```json
"feedback": {
  "policy_version": "weekly-v1",
  "cooldown_seconds": 604800,
  "sign_in_required": true
}
```

It also advertises the individual analysis policy, which the helper must verify
against the retained numeric environment settings before reporting success:

```json
"analysis_admission": {
  "policy_version": "account-v1",
  "scope": "account",
  "daily_limit": 15,
  "monthly_limit": 50
}
```

Authenticated `GET /account` includes that account's remaining daily and monthly
counts and reset times. The website displays those values only when it receives
the `account-v1` contract. An older backend's shared counts are never described
as the person's own usage.

Only one operator should publish at a time. Lambda supports a revision guard;
IAM policy and API Gateway route writes do not provide compare-and-swap. The
helper reads immediately around each step and stops on observed changes. It
does not roll back settings or automatically retry ambiguous writes. Rerun
Check before a manual retry; already verified steps are reused. An interruption
after POST is secured may temporarily make feedback unavailable.

## Reconcile Terraform

The helper prints the verified IDs. Before the next reviewed Terraform plan,
import any resources not already in the existing remote state:

- `aws_apigatewayv2_route.authenticated["GET /feedback"]` using
  `feedback_status_route_import_id`.
- `aws_iam_role_policy.feedback_cooldown` using `cooldown_policy_import_id`.

`aws_apigatewayv2_route.feedback` keeps its existing resource address. Import
its `feedback_post_route_import_id` only if that existing route is absent from
the current state. Preserve the review domain's CORS and Cognito callback
settings in the Terraform inputs when reconciling.

## Verification limits

Offline tests exercise the exact seven-day boundary, independent accounts,
same-account concurrency, failed transactions, anonymous rejection, next-date
responses, browser reloads, unavailable older APIs and partial deployment
recovery. Deployment verifies code and configuration without submitting a real
review. The first signed-in submission confirms the full live account flow.
