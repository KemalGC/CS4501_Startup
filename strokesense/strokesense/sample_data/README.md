# Prepared sample pose data

> **Scope: pose-prefix cache and historical fixture.** This document covers the
> CLI's 19-second detector optimization. The production guest demo instead uses
> a fully prepared 20-second presentation with live Qwen coaching, described in
> [SAMPLE_WORKER.md](../../../infra/aws/SAMPLE_WORKER.md). An invalid prepared
> worker bundle fails verification; the legacy prefix is not its recovery path.

The checked-in files contain the historical genuine 16-second pose-detection
fixture for the fixed 20-second rowing sample. It is kept for integrity tests;
the 19-second runtime rejects it as incomplete. The multi-stage CPU worker
build generates and verifies the new 19-second (95%) artifact locally, then
copies only the new manifest and arrays into its final image. These caches
contain no finished report, rower identity assignments, technique scores,
invented observations, or user data.

The AWS worker enables `--prepared-sample-cache`. The CLI verifies the complete
source video and pinned model bytes before considering the artifact. Detector
settings, detector source code, ONNX Runtime, OpenCV and NumPy must also match.
Source text hashes normalize CRLF to LF for Windows checkouts; media, model and
array hashes remain exact. Worker-only dependency constraints preserve the
verified runtime during Docker builds. An incompatible or missing cache falls
back to real inference.

Each entry identifies a decoded source frame and its exact tile plan. An
explicit source-frame index is required for reuse. Every frame from index 570
onward (the last second at 30 fps) invokes the model, even if its pixels
repeat a prefix frame. Calls without a frame index also invoke the model. The
preparation tool additionally excludes any prefix pixel hash repeated in the
tail. No runtime cache is accepted from the browser or the upload request.

At 10 analysis frames per second the complete sample has 200 observations.
The newly generated artifact supplies 190 prefix extraction calls and four
prefix pilot calls. A compatible run performs 10 new tail extraction calls
and one new tail pilot call.
All 200 observations then pass through the normal, single full-clip crew
tracking, stroke measurement, annotation, snapshot and report pipeline. This
preserves stroke windows and model identities across the 19-second boundary.

The report's `sync.sample_processing` records eligibility separately from the
observed reuse/fresh-call counts. It may claim a complete 20-second report only
after receiving all 200 observations and all 10 fresh tail sample indices. It
does not describe elapsed processing time as clip duration. Actual worker
timing remains separately measured. A prior whole-video cache is ignored when
the prepared-sample option is enabled, so a later run still computes the tail.

Each new public guest demo run uses its own job and report, with atomic shared guest budgets. Private uploads continue through the usual
account and quota rules. A new worker image is required to activate the
19-second boundary. Existing results retain their original provenance.

## Reproduce the artifact

The supported preparation path is the Docker build documented in
[the worker rollout](../../../infra/aws/SAMPLE_WORKER.md). It uses the exact
pinned CPU runtime and disables networking during inference. For independent
reproduction with the pinned packages in `constraints-aws-cpu.txt` and Python
3.12, run from the repository root (choose a scratch output directory rather
than overwriting the historical checked-in fixture):

```sh
ORT_DISABLE_TELEMETRY=1 PYTHONPATH=strokesense python -m strokesense.prepare_sample_cache \
  website-aws-dev/sample-media/rowing-20s.mp4 --out /tmp/strokesense-verified-prefix
```

The utility performs baseline inference on the complete real clip, saves only
the prefix detector outputs, then runs again with a freshly computed tail.
It requires exact equality of all 200 final detection arrays, extraction
metadata and crew-selection audit. It also checks the expected 194 reused and
11 fresh calls. Regenerate after changing the detector, model, relevant runtime
versions or the sample itself. A changed sample additionally requires updating
the explicit source identity and the frontend's sample identity.

The historical 16-second-prefix verification on 2026-11-29 measured 92.98 seconds for
complete pose extraction and 19.83 seconds for extraction with prefix reuse. Both used two
inference threads and produced identical complete detection arrays. These
measurements exclude rendering, report creation, upload and queue time; they
are not a promised end-to-end speedup or an accuracy claim. They are not
measurements of the new 19-second boundary.

## Telemetry

The worker image and subprocess set `ORT_DISABLE_TELEMETRY=1`. `PoseDetector`
also sets it before importing ONNX Runtime and then calls
`disable_telemetry_events()`. The process-level opt-out matters because an
API-only opt-out can happen after initialization telemetry. See the official
[ONNX Runtime privacy documentation](https://github.com/microsoft/onnxruntime/blob/main/docs/Privacy.md).
Preparation and verification use the already verified local model and do not
upload video, detections or reports to a service.
