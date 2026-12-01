# Nineteen-second prepared sample worker

The public analyzer has one **Try the demo video** action. It does not need
an account, upload a visitor's file, or add a private history entry. Personal
uploads still use the existing authenticated flow.

The new worker builds a genuine 19-second pose-cache artifact in its own
pinned CPU runtime. The old checked-in 16-second fixture cannot activate the
optimization. Source frames 570 onward (the final second) are always fresh.
At 10 FPS, 190 cached extraction calls plus four cached pilot calls are
reused, and 10 tail extraction calls plus one tail pilot call are fresh
(194 reused and 11 fresh calls). Crew tracking, measurements, annotation and
the report are recomputed across the whole 20-second clip.

## Existing AWS deployment

The API and guest routes must already be deployed. Start Docker Desktop in
Linux container mode, update the aws-dev checkout without overwriting local
edits, and authenticate with the existing strokesense-admin profile.

    python infra/aws/deploy_sample_worker.py --mode Check --profile strokesense-admin
    python infra/aws/deploy_sample_worker.py --mode Deploy --profile strokesense-admin

Optional local-only preparation (no AWS login or AWS calls required):

    python infra/aws/deploy_sample_worker.py --mode Prepare

Deploy reuses the commit-specific local image when it exists and repeats the
full-report benchmark. Docker Desktop must support BuildKit named contexts.

Deploy uses a uniquely commit-tagged image in the existing CPU ECR repository.
The multi-stage Docker build reads only the fixed sample through a named
context. It runs full baseline inference and checks exact equality against
an independent cached-prefix/fresh-tail extraction, with networking disabled
during inference. Only the verified cache files are copied into the final
image. The deployment helper also runs the complete real sample report
locally at 2 vCPUs / 4 GiB and rejects an image without exact fresh-tail
provenance, usable strokes and a verified report. It
registers an otherwise unchanged digest-pinned Batch definition, grants only
the necessary exact revisions on the existing queue, and changes only the
API's CPU_BATCH_JOB_DEFINITION environment value. All other settings, existing
IAM grants, protected routes and API code remain unchanged. There is no new
compute environment or Batch test submission. ECR storage and future analyses
use the existing metered services.

Already submitted jobs retain their original worker. New guest jobs use the
updated worker. The independent guest admission policy is described in
GUEST_DEMO.md; do not delete job records to force retries.

After deployment, preserve the returned image digest in the existing local
Terraform variables before any future Terraform apply. Review the CPU worker
definition and API binding plan. The separate exact-revision submit grant
(sample-worker-submit) is an additive transition policy; do not remove it
until the normal API policy authorizes the active definition and old
invocations have drained. No Terraform state is edited by this helper.
