# Prepared sample pose data

The checked-in files contain genuine detector outputs originally verified for
the first 16 seconds of the fixed 20-second public rowing sample. The current
runtime validates the whole artifact and exposes only the first 15 seconds
(75%). The ten cached extraction entries at source frames 450 through 477 are
discarded. They contain no finished report, rower
identity assignments, technique scores, invented observations, or user data.

The AWS worker enables `--prepared-sample-cache`. The CLI verifies the complete
source video and pinned model bytes before considering the artifact. Detector
settings, detector source code, ONNX Runtime, OpenCV and NumPy must also match.
Source text hashes normalize CRLF to LF for Windows checkouts; media, model and
array hashes remain exact. Worker-only dependency constraints preserve the
verified runtime during Docker builds. An incompatible or missing cache falls
back to real inference.

Each entry identifies a decoded source frame and its exact tile plan. An
explicit source-frame index is required for reuse. Every frame from index 450
onward (the last five seconds at 30 fps) invokes the model, even if its pixels
repeat a prefix frame. Calls without a frame index also invoke the model. The
preparation tool additionally excludes any prefix pixel hash repeated in the
tail. No runtime cache is accepted from the browser or the upload request.

At 10 analysis frames per second the complete sample has 200 observations.
The filtered artifact supplies 150 prefix extraction calls and four prefix pilot
calls. A compatible run performs 50 new tail extraction calls and one new tail pilot call.
All 200 observations then pass through the normal, single full-clip crew
tracking, stroke measurement, annotation, snapshot and report pipeline. This
preserves stroke windows and model identities across the 15-second boundary.

The report's `sync.sample_processing` records eligibility separately from the
observed reuse/fresh-call counts. It may claim a complete 20-second report only
after receiving all 200 observations and all 50 fresh tail sample indices. It
does not describe elapsed processing time as clip duration. Actual worker
timing remains separately measured. A prior whole-video cache is ignored when
the prepared-sample option is enabled, so a later run still computes the tail.

The fixed public guest demo shares one analysis per UTC day; subsequent guests
reuse the completed shared report. Private uploads continue through the usual
account and quota rules. A new worker image is required to activate the
15-second boundary. Existing results retain their original provenance.

## Reproduce the artifact

Use the pinned packages in `constraints-aws-cpu.txt` with Python 3.12 and a CPU
runtime. From the repository root:

```sh
ORT_DISABLE_TELEMETRY=1 PYTHONPATH=strokesense python -m strokesense.prepare_sample_cache \
  website-aws-dev/sample-media/rowing-20s.mp4
```

The utility performs baseline inference on the complete real clip, saves only
the prefix detector outputs, then runs again with a freshly computed tail.
It requires exact equality of all 200 final detection arrays, extraction
metadata and crew-selection audit. It also checks the expected 154 reused and
51 fresh calls. Regenerate after changing the detector, model, relevant runtime
versions or the sample itself. A changed sample additionally requires updating
the explicit source identity and the frontend's sample identity.

The historical 16-second-prefix verification on 2026-11-29 measured 92.98 seconds for
complete pose extraction and 19.83 seconds for extraction with prefix reuse. Both used two
inference threads and produced identical complete detection arrays. These
measurements exclude rendering, report creation, upload and queue time; they
are not a promised end-to-end speedup or an accuracy claim. They are not
measurements of the new 15-second boundary.

## Telemetry

The worker image and subprocess set `ORT_DISABLE_TELEMETRY=1`. `PoseDetector`
also sets it before importing ONNX Runtime and then calls
`disable_telemetry_events()`. The process-level opt-out matters because an
API-only opt-out can happen after initialization telemetry. See the official
[ONNX Runtime privacy documentation](https://github.com/microsoft/onnxruntime/blob/main/docs/Privacy.md).
Preparation and verification use the already verified local model and do not
upload video, detections or reports to a service.
