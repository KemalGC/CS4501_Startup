# Selected startup: StrokeSense — rowing technique feedback

**Current summary: December 6, 2026.** StrokeSense helps rowers and coaches turn
ordinary rowing footage into interpretable technique feedback: candidate
recurring faults, stroke sequencing, and crew catch-timing differences.
Measurements and generated advice remain subject to the limitations below.

**Y Combinator inspiration:** [HYBRD (YC Fall 2024)](https://www.ycombinator.com/companies/hybrd)
applies adaptive AI coaching to athlete training data. StrokeSense adapts that
broader concept to rowing video analysis. We do not claim HYBRD offers this
rowing video feature.

Open the [production application](https://strokesense-review.vercel.app/) or
[public sample demo](https://strokesense-review.vercel.app/demos/).
`main` is the canonical source. The [project status and evidence map](../docs/PROJECT_STATUS.md)
links implementation, tests, observed verification, and remaining requirements.
This page maps the eight criteria from the original proposal; the official
final grading rubric is not included in the repository.

The [original proposal](history/readme-startupSelected-original.md) is preserved
separately. Its old “not yet implemented” statements and synthetic mock preview
describe that historical checkpoint, not the current application.

## 1. Solve one specific problem well

The workflow focuses on reviewing recurring technique and synchronization
patterns in short rowing videos. The [analysis pipeline](../strokesense/strokesense/cli.py)
produces annotated video, measured JSON, and HTML reports; the web application
makes analysis and saved results accessible without a local Python setup.
Whether this saves review time while preserving useful coaching detail must be
established with actual user measurements.

## 2. Know or reach the target customers

The target users are rowers and coaches. A [review site](https://strokesense-review.kemalgcortuk.chatgpt.site/)
and [seven-reviewer Alpha plan](../docs/ALPHA_7_ROWERS_VALIDATION.md) support
feedback collection. A recruitment plan, clip count, or synthetic test session
does not establish completed independent customer validation. Claims about
usefulness, demand, repeat use, or willingness to pay need consent-cleared
responses and stated denominators.

## 3. Know the infrastructure

The implementation uses Python, NumPy, SciPy, OpenCV, ONNX Runtime, and
Matplotlib for video analysis; YOLO11-pose supplies joint detections.
The [AWS backend](../strokesense/aws_app/) and [infrastructure](../infra/aws/)
support account authentication, private uploads, queued CPU processing, and
stored results. The [Vercel frontend](../website-aws-dev/) provides the public
application. These source components have separate offline and deployment
verification scopes.

## 4. Reimagine the review workflow

The application combines per-rower measurements, candidate findings,
video-linked evidence, crew timing, and generated explanations in a report.
Saved analyses can be reopened for review. This supports a focused review
workflow, while comparative value and adoption still require customer evidence.
Rowing video-analysis competitors exist; this project does not claim to be the
first AI rowing coach.

## 5. Make a generative model core to the product

Local [Qwen2.5-1.5B](../strokesense/strokesense/local_llm.py) generates coaching
prose from saved measurements through [llm_feedback.py](../strokesense/strokesense/llm_feedback.py)
and the [AWS worker](../strokesense/aws_app/worker.py). The generated prose is
identified separately from measured flags and deterministic fallback cues.

The fixed public sample reuses prepared measurements and six prepared rower
responses. Each new run generates feedback for the remaining two rowers and
the crew summary. It does not rerun pose inference for that sample.
[Sample provenance](../infra/aws/SAMPLE_WORKER.md) explains the exact boundary.
Ordinary uploaded videos use the analysis pipeline.

## 6. Validate generated output before release

Production checks response structure, allowed rower/finding references,
text constraints, model identity, and report/measurement binding before
replacing report prose. [Regression tests](../strokesense/tests/test_llm_feedback.py)
exercise rejected responses and artifact integrity.

These checks do not establish that every free-form recommendation is correct.
The original proposal's independently reviewed measurements, authenticated
coach-approved cue library, and semantic validation of recommendations remain
partly unfulfilled. The [optional saved-evidence CLI](../strokesense/COACHING_CLI.md)
has a stricter structural approval contract; synthetic review assertions in its
tests are not real coach approval or the production authorization process.

## 7. Correct invalid output automatically

The production generator allows one corrective retry per response, for at
most two attempts. If coaching fails validation or cannot complete, the
[worker](../strokesense/aws_app/worker.py) preserves the measured report with
an explicit coaching status. [Worker tests](../strokesense/aws_app/test_qwen_worker.py)
exercise rejection, timeout, and fallback behavior.

The separate saved-evidence CLI permits at most three total attempts and
returns `published=false`. Neither passing synthetic correction tests nor
a generated response establishes an empirical coaching-correction success rate.

## 8. Provide a deployable MVP

The production workflow supports a public sample, account uploads, queued
analysis, saved results, deletion, and feedback. The [README](../README.md)
documents the current offering, upload limits, retention, and deployment
entry points. Premium/GPU functionality and broader validation remain limited
as described there.

A working deployment is evidence of an available workflow. Technique accuracy,
professional coaching approval, and the original customer hypothesis require
separate evaluation.

## Demonstration and evaluation

Open the public sample, inspect its measured report and annotated media, and
check the report's coaching provenance. Explain the prepared-sample boundary
and any unavailable or fallback state. An ordinary user upload demonstrates a
different processing path and requires suitable footage and consent.

The optional CLI's reject/correct/withhold demonstration is an explicitly
synthetic software check; it must not be presented as a completed human
approval or live provider validation study. See the [dated verification record](../docs/PROJECT_STATUS.md)
for test scope and measured coverage.

Useful evaluation measures include paired manual/assisted review time,
preserved coaching detail, independently labelled fault and catch-timing
agreement, and the rate at which generated advice passes meaningful review.
Side-view 2D poses, occlusion, low frame rates, and heuristic thresholds can
distort measurements. The project does not establish injury prevention or
guarantee improved rowing performance.
