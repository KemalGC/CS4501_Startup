# StrokeSense — Video-based rowing technique analysis

[**Open the live StrokeSense website**](https://strokesense-review.vercel.app/) · [**Try the video analyzer**](https://strokesense-review.vercel.app/demos/) · [**Reviewer feedback study**](https://strokesense-review.kemalgcortuk.chatgpt.site/)

**StrokeSense** analyzes rowing footage using markerless computer vision, highlights recurring technique patterns, and produces a visual coaching report for individual rowers or a crew. It is a prototype intended to support—not replace—a rowing coach's judgment.

## Try StrokeSense

The live analyzer runs on **Vercel and AWS**. Select **Try the demo video** to run the fixed 20-second rowing sample without signing in. Alternatively, sign in with Google and upload your own MP4, MOV, or WebM video.

| Feature | Current availability |
| --- | --- |
| Free public demo | A separate analysis and report for each run; no account required |
| Personal video analysis | Google sign-in; up to 100 MB per video |
| Personal analysis allowance | 15 submissions per UTC day and 50 per UTC month; no aggregate weekly upload cap |
| Guest demo allowance | 50 new attempts per UTC day and 250 per UTC month across visitors |
| Results | Annotated playback, technique report, downloadable report data; private analyses are available for 3 days |
| My Analyses | Account-scoped history and status checks; reconnect to an unfinished private job after refresh |
| Website feedback | Signed-in usability rating and optional comment, with a seven-day review cooldown |
| Premium | Coming soon; a faster CPU preview is separately restricted to authorized accounts. Public paid and GPU analysis are not enabled. |

The latest worker implementation prepares verified pose detections for the first 19 seconds of the fixed sample and performs fresh inference on the final second (190 cached and 10 fresh sampled frames at 10 FPS). The 19-second prefix and one-second fresh tail were verified and deployed to AWS on December 1. The next worker optimization skips redundant prefix decoding and reuses matching, verified presentation assets while recomputing tracking, measurements and a new report on each run. The optimized worker was deployed to AWS Batch revision 6 on December 1; the local 2-vCPU benchmark completed in 20.0 seconds with 45 usable strokes, 190 cached frames and 10 fresh tail frames. AWS queue and startup times are variable; this is not an end-to-end cloud latency guarantee. Tracking, stroke measurements, annotated playback and the report cover the full 20 seconds. Each new demo run has its own job; retrying an unfinished session reconnects rather than submitting a duplicate. See the [guest demo contract](infra/aws/GUEST_DEMO.md) and [prepared sample verification](strokesense/strokesense/sample_data/README.md) for details. Personal footage is processed through the authenticated upload workflow.

The analyzer presents annotated playback, rower-by-rower frames and the technique report as three independently collapsible sections, with the video expanded initially.

Free demo results have their own analyzer workspace and the latest run can be restored on refresh in the same tab without starting another job. The download action saves the self-contained HTML technique report, not raw JSON. Signed-in visitors can edit their display name by clicking it in the header, with a ten-minute cooldown after each successful change and a live countdown. The account-scoped preference and cooldown are saved in their browser and do not alter Google/Cognito identity or report ownership.

## Architecture

```mermaid
flowchart LR
    A[Browser / Vercel] --> B[API Gateway / Lambda]
    A --> C[Amazon Cognito / Google]
    A --> D[Private Amazon S3]
    B --> D
    B --> E[Amazon DynamoDB]
    B --> F[AWS Batch / Fargate]
    G[Amazon ECR] --> F
    F --> D
    H[EventBridge / reconciliation Lambda] --> E
    H --> F
```

The AWS API verifies authenticated account ownership, enforces per-video and submission limits, and issues short-lived signed links for private uploads and reports. A separate, fixed-sample guest route uses session-bound job identifiers and atomic guest budgets. The standard CPU worker uses 2 vCPUs and 4 GiB of memory. The analysis pipeline uses YOLO11-pose via ONNX Runtime, crew tracking, stroke segmentation, technique heuristics and report generation. The infrastructure is defined in Terraform, with bounded deployment helpers for API and worker updates.

## Competitive benchmark

A local seven-clip comparison on the **November 29 development snapshot** (`fa1da784`) compared StrokeSense with Sports2D 0.8.35 using the same 10 FPS inputs and Docker resource limits (2 vCPUs, 4 GiB RAM). Both tools completed seven runs, for 14 total attempts.

| Metric | Target | StrokeSense | Sports2D |
| --- | ---: | ---: | ---: |
| Video frame retention | ≥95% | 100% (1,430/1,430) | 99.5% (1,423/1,430) |
| Median analysis time | <150 s | 128.0 s | 166.6 s |
| Estimated median compute cost per clip | <$0.005 | $0.00354 | $0.00458 |
| Successful analyses | 100% | 7/7 | 7/7 |

StrokeSense recorded **23.2% lower median processing time** and **22.8% lower estimated median compute cost** than Sports2D on these clips. The cost calculation uses the same $0.09874/hour compute-rate assumption for both tools. These are local benchmark results, not actual AWS bills, cloud latency, independently labeled tracking accuracy or proof of coaching effectiveness. The evaluation predates the December guest-demo updates.

## Repository and deployment branches

| Branch | Responsibility |
| --- | --- |
| `main` | Consolidated project source and public documentation |
| `dev-consolidated` | Integrated development snapshot, synchronized with the current AWS development version |
| `aws-dev` | Active development and deployment source for the AWS-backed Vercel analyzer |
| `strokesense-render-live` | Separate legacy Render analysis service configuration |

The public Vercel project `strokesense-review` uses `website-aws-dev/` from `aws-dev`. The reviewer study remains separate. Legacy Render code and blueprints are retained for their respective services; the public analyzer no longer depends on Render for its AWS analysis workflow. Branch synchronization does not migrate videos, reports, or reviewer data. Do not deploy a separate Render service, provision AWS infrastructure or enable paid compute without operator approval.

| Directory | Purpose |
| --- | --- |
| [`website-aws-dev/`](website-aws-dev/) | Live AWS-backed website, analyzer, account history and browser regression tests |
| [`strokesense/`](strokesense/) | Python computer-vision pipeline, local CLI, tracking and reporting |
| [`strokesense/aws_app/`](strokesense/aws_app/) | Lambda API, quota handling, worker and reconciliation |
| [`infra/aws/`](infra/aws/) | Terraform and deployment/verification helpers |
| [`docs/`](docs/) | Project evaluation and report-preview materials |
| [`README-startups/`](README-startups/) | Original startup proposals and selected project criteria |

For operators: [AWS infrastructure](infra/aws/README.md), [current personal upload policy](infra/aws/FREE_UPLOAD_POLICY.md), [guest demo deployment](infra/aws/GUEST_DEMO.md), and [sample worker deployment](infra/aws/SAMPLE_WORKER.md). The older weekly and Render deployment documents are retained as historical/alternate deployment instructions.

## Report preview

![Illustrative StrokeSense HTML report with technique findings and crew timing](docs/strokesense-report-preview.svg)

*Illustrative preview with synthetic values. This image shows the style and content of the browser-viewable report; it is **not** a screenshot from a real video analysis or a coach-validated score.*

### Example rowing analysis

Imagine filming an eight-person crew from a launch, side-on, for a short piece. For this **synthetic example**, the stroke seat's report contains:

| Example measurement | Illustrative result | Interpretation |
| --- | --- | --- |
| Stroke rate | 22 spm | Estimated strokes per minute |
| Strokes analyzed | 10 | Strokes with usable measurements |
| Early arm bend | 4 of 10 strokes | Rule flags early elbow flexion during the drive |
| Catch offset | +42 ms | Catch was later than the crew median on average |

A coach could review the highlighted frames and sequencing chart, investigate early arm bend, and compare a later clip from the same camera angle. **These numbers are for illustration, not measured results from a particular athlete.**

## What is implemented now

- Processes a local **side-on erg video or launch footage of a crew**.
- Uses pretrained **YOLO11-pose via ONNX Runtime** for markerless person and joint estimation.
- Identifies rowers, segments strokes, and estimates body angles, rate, and drive/recovery sequencing.
- Flags recurring movements using explicit configurable heuristics (for example, early arms, shooting the slide, rushed recovery, too much layback).
- Estimates crew catch timing per seat relative to the crew median.
- Creates an **annotated video**, an **HTML coaching report**, and **JSON metrics**.

The local Python command-line analyzer writes report files. The live Vercel + AWS analyzer adds authenticated uploads, the independent public demo, real job status checks, annotated playback and report viewing in the browser.

## Run locally

For complete details, see the teammate-maintained [StrokeSense setup guide](strokesense/README.md). The root README summarizes the existing interface; it does not replace those technical instructions.

Requirements: Python 3 and the packages listed in the project requirements. FFmpeg is optional but useful for MP4 output.

### Windows PowerShell (from repository root)

~~~powershell
cd strokesense
py -3 -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt

# A single indoor rower:
python -m strokesense.cli "C:\path\to\erg.mp4" --single

# A side-on crew clip:
python -m strokesense.cli "C:\path\to\crew.mp4" --start 5 --duration 30
~~~

For macOS/Linux, activate the environment with source .venv/bin/activate and use python3 if needed.

Successful runs write to a results folder named for the input video. Open its report.html in a browser to view technique cards, photos, and charts.

### Deterministic detector tests

~~~powershell
cd strokesense
python tests\test_analysis.py
~~~

These tests inject known technique patterns into **synthetic pose sequences**. They do **not** establish diagnostic accuracy on real rowing videos.

## Coaching feedback and planned safeguards

The retained Render implementation supports model-assisted coaching observations with report-sidecar provenance checks. The current AWS analyzer produces technique reports from measured stroke metrics and rule-based cues; the presence of legacy LLM code is not a claim that the live AWS worker enables that feature. Estimated measurements and automatically generated guidance require coach review.

A future enhancement would add a coach-approved cue library and an **independent content validator** to check cited seat/stroke IDs, measurements, and cue IDs before publication, with bounded retries for invalid candidates. That separate semantic-validation and retry workflow remains **planned**, not a claim about the deployed service. See the [selected startup proposal](README-startups/readme-startupSelected.md) for the eight project criteria and delivery plan.

## Accuracy and privacy limits

- Single-camera 2D body angles depend on camera alignment, visibility, and occlusion. Full-crew seat tracking can be unreliable with overlapping rowers.
- Coaching thresholds are exploratory heuristics requiring real footage and coach-label validation; an automatically calculated score is not proof of athlete skill or improved speed.
- Use footage with athletes' consent. Do not commit identifiable practice video or private results to a public repository.
- StrokeSense does not diagnose injury or replace professional coaching.
