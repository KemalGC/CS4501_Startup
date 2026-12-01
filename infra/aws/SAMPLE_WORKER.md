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

## Faster public sample target

The optimized CPU worker indexes the verified prefix by source frame and the
live pilot's exact crop plan. It seeks to source frame 570 and performs real
inference on the final ten sampled frames. The full tracking and measurements
are still recomputed. The Docker build generates video, still-frame and chart
assets locally, with no completed report included. At runtime those assets are
reused only if the full freshly computed pose/rower/synchronization state and
source code fingerprint match the verified reference. Otherwise the worker
renders the real result normally. A new HTML report and metrics are produced
for every job. The local rollout verifies the fast path, reports measured
processing time and whether it meets the 25-second target. It does not assert
that Fargate queue, container startup, uploads, or browser turnaround will
meet that target; those remain variable. No warm fleet or paid capacity is
added. Existing quota and per-visitor admission rules are unchanged.

## Video overlay update

The annotated video no longer draws the extra methodology caption at the
bottom of the frame. Crew coverage, rower identifiers, joint overlays, stroke
rate and catch timing remain visible. The written report retains the
measurement limitations and validation qualifications. The renderer source
is part of the presentation fingerprint, so the next CPU image build
regenerates the verified sample video rather than reusing the old overlay.
Previously saved videos are not rewritten; deploy the new worker revision
before checking a new analysis.


## Qwen coaching integration

The updated CPU image adds the existing pinned Qwen2.5-1.5B-Instruct-Q4_K_M
model after pose measurement. It generates validated crew and rower coaching
from bounded measured evidence, not from raw videos. The model is bundled at
build time and verified offline. The worker attempts generation within the
remaining analysis timeout (at most 600 seconds); failure leaves the measured
report usable with a clear fallback notice. No new cloud service is created.
The local rollout requires successful real Qwen feedback on the sample, in
addition to the existing verified cache/fresh-tail checks. The reported local
elapsed time now includes Qwen and report validation; the prior 25-second
processing target is not guaranteed. The model increases image size and can
increase existing metered compute and storage costs. Review the offline
benchmark before authorizing an ECR push or Batch definition change.
