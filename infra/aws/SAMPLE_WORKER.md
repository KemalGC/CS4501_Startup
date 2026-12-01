# Fully prepared public demo with live Qwen coaching

The fixed 20-second public rowing sample works without an account. Personal
uploads continue through the full authenticated analysis pipeline.

## What runs at build time

The CPU image verifies the exact public sample SHA-256 and size, runs the real
pinned YOLO11n-pose pipeline offline over all 200 sampled frames (10 FPS),
computes all stroke and synchronization measurements, and renders annotated
footage, evidence photographs, charts and a measured HTML report skeleton.
It validates usable strokes and media, then bundles only the measured report,
metrics, manifest, annotated video and gallery images with per-file hashes.
The original source video is not bundled. After the pinned Qwen model is
installed, the build generates and validates coaching for six of the eight
measured rowers, then stores those responses in a separate read-only cache
bound to the complete sample metrics, prompt hashes and model identity.

## What runs when a user starts the demo

The existing guest endpoint submits a normal private-per-session Batch job.
The worker verifies the downloaded sample's exact content and its immutable
bundle, then copies the verified artifacts to that job's fresh results
directory. No YOLO, video decoding, tracking, metric recomputation or rendering
runs for a matched sample. Qwen2.5-1.5B-Instruct reuses the six verified
rower responses and generates coaching for the remaining two rowers and
the crew summary in a bounded, isolated subprocess. The final validated
report records separate preparation and live-generation provenance. The HTML explicitly identifies prepared
measurements; failed Qwen generation retains a clearly labelled measured
fallback. Other videos never match the demo hash and are analyzed normally.
A byte-identical copy of the public sample can reuse the same public bundle.

## Prepare and deploy

Start Docker Desktop in Linux mode and update the clean aws-dev checkout.

    python infra/aws/deploy_sample_worker.py --mode Prepare
    python infra/aws/deploy_sample_worker.py --mode Check --profile strokesense-admin
    python infra/aws/deploy_sample_worker.py --mode Deploy --profile strokesense-admin

Prepare runs locally, with no AWS calls. The helper requires verified
full-sample reuse (zero live pose frames), a real successful offline Qwen
generation under the 2-vCPU/4-GiB profile, verified six-rower cache reuse,
two live rower responses, a live crew summary, and valid report output before
publishing the image. The 25-second target is not guaranteed: live Qwen
generation, Fargate startup and storage transfers still take time.

Deploy uses the existing commit-specific ECR image, digest-pinned Batch
revision, exact-revision submit grant and API worker binding. It creates no
new cloud service, changes no account limits or routes, and does not rewrite
previous reports. Image storage and compute remain metered. Preserve the
returned image digest in local Terraform variables before future applies.
Only deploy after reviewing the actual local benchmark and costs.
