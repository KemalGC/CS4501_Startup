# Fifteen-second prepared sample worker

The public analyzer now has one **Try the demo video** action. It does not need
an account, upload a visitor's file, or add a private history entry. Personal
uploads still use the existing authenticated flow.

The current cache reader verifies the original 16-second artifact, discards
its extra ten sampled entries, and only exposes data from source frames below
450. The real model handles all 50 sampled frames in the final five seconds.
Four cached pilot calls and one fresh pilot call are included in provenance
(154 reused and 51 fresh detector calls). Crew tracking, measurements,
annotation and the report are recomputed across the whole 20-second clip.

## Existing AWS deployment

The API and guest routes must already be deployed. Start Docker Desktop in
Linux container mode, update the aws-dev checkout without overwriting local
edits, and authenticate with the existing strokesense-admin profile.

    python infra/aws/deploy_sample_worker.py --mode Check --profile strokesense-admin
    python infra/aws/deploy_sample_worker.py --mode Deploy --profile strokesense-admin

Deploy uses a uniquely commit-tagged image in the existing CPU ECR repository.
It runs the actual sample locally first and rejects an image that does not
produce a verified full report and exact cache/fresh-tail provenance. It
registers an otherwise unchanged digest-pinned Batch definition, grants only
the necessary exact revisions on the existing queue, and changes only the
API's CPU_BATCH_JOB_DEFINITION environment value. All other settings, existing
IAM grants, protected routes and API code remain unchanged. There is no new
compute environment or Batch test submission. ECR storage and future analyses
use the existing metered services.

Already submitted jobs and the current day's shared guest result keep their
original worker. The next new daily guest job uses the updated worker. The
shared guest limit remains one new job per UTC day; do not delete guest job
records to force a new analysis.

After deployment, preserve the returned image digest in the existing local
Terraform variables before any future Terraform apply. Review the CPU worker
definition and API binding plan. The separate exact-revision submit grant
(sample-worker-submit) is an additive transition policy; do not remove it
until the normal API policy authorizes the active definition and old
invocations have drained. No Terraform state is edited by this helper.
