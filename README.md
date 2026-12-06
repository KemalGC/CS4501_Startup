<div align="center">

<br>

<a href="https://strokesense-review.vercel.app/">
  <img src="website-aws-dev/assets/favicon.svg" alt="StrokeSense logo" width="72" height="72">
</a>

# StrokeSense

### Rowing technique analysis with no markers on the athletes.
**Record a crew. In approximately two minutes, StrokeSense gives you an annotated video and a coaching report.**<br>
**The report combines measured stroke metrics with Qwen-generated coaching feedback for each rower and the crew.**

<br>

[![Live site](https://img.shields.io/badge/Live_site-strokesense--review.vercel.app-E63946?style=for-the-badge)](https://strokesense-review.vercel.app/)
[![Try the demo](https://img.shields.io/badge/Free_demo-no_account-0B1F44?style=for-the-badge)](https://strokesense-review.vercel.app/demos/)
[![Reviewer study](https://img.shields.io/badge/Reviewer_study-give_feedback-1D3557?style=for-the-badge)](https://strokesense-review.kemalgcortuk.chatgpt.site/)

![YOLO11n-pose](https://img.shields.io/badge/pose-YOLO11n_·_ONNX_Runtime-5B8DEF?style=flat-square)
![Qwen2.5](https://img.shields.io/badge/coaching_LLM-Qwen2.5--1.5B_·_llama.cpp-8E7CC3?style=flat-square)
![AWS](https://img.shields.io/badge/compute-AWS_Batch_·_Fargate-FF9900?style=flat-square&logo=amazonaws&logoColor=white)
![Vercel](https://img.shields.io/badge/web-Vercel-000000?style=flat-square&logo=vercel&logoColor=white)
![Terraform](https://img.shields.io/badge/IaC-Terraform-7B42BC?style=flat-square&logo=terraform&logoColor=white)
![Python](https://img.shields.io/badge/pipeline-Python_3-3776AB?style=flat-square&logo=python&logoColor=white)
![Status](https://img.shields.io/badge/status-limited_beta-2A9D8F?style=flat-square)

[**Functions**](#the-functions-of-strokesense) ·
[**Example**](#a-typical-analysis-from-start-to-end) ·
[**How it operates**](#how-strokesense-operates) ·
[**Qwen coaching**](#qwen-coaching-feedback-generation) ·
[**Architecture**](#architecture) ·
[**Benchmark**](#benchmark) ·
[**Local use**](#use-strokesense-on-your-computer) ·
[**Limits**](#known-limits)

</div>

<br>

<div align="center">
  <img src="docs/readme/annotated-crew.gif" alt="StrokeSense annotated video. Eight rowers have the labels R1 to R8. Each rower has a skeleton and a phase label." width="92%">
  <br>
  <p><b>Actual analyzer output from the public sample.</b> These five seconds of annotated video come from the prepared public demo. StrokeSense selects the eight rowers and gives them the model IDs <code>R1</code> to <code>R8</code>. The video shows the body angles and the drive and recovery labels. It also shows the catch offset of each seat from the crew median.</p>
</div>

<br>

> [!NOTE]
> StrokeSense is a **prototype that helps a coach. It does not replace the coach.** Each value is an estimate from one 2D camera. Each coaching cue is information for a coach to examine. It is not a decision.

---

## The functions of StrokeSense

<table>
<tr>
<td width="33%" valign="top">

### Follow the rowers
YOLO11n-pose finds all the persons in the frame. StrokeSense selects **the crew** and ignores the launch, the bank and other boats. Then it follows each seat through the clip. A continuity gate keeps each ID on the same rower.

</td>
<td width="33%" valign="top">

### Measure the rhythm
StrokeSense divides the body movement into strokes: **catch, drive, finish, recovery**. Then it calculates one stroke rate for the boat and the recovery-to-drive ratio. It also measures the body angles and **the catch timing of each seat** in milliseconds.

</td>
<td width="33%" valign="top">

### Generate coaching feedback with Qwen
**Qwen2.5-1.5B-Instruct**, running locally through llama.cpp in the analysis worker, generates a short observation and coaching cue for each rower, plus a crew summary, from technique findings derived from the measured analysis.

</td>
</tr>
</table>

<div align="center">
  <img src="docs/readme/features.jpg" alt="The website section about the functions of StrokeSense" width="100%">
</div>

---

## A typical analysis, from start to end

We made all the screenshots below on the **live site on December 3, 2026**. We clicked *Try the demo video* for the 20-second clip of an eight-person crew. We did not use an account and we did not change the results. You will get the same results.

### 1. Select the video

The **StrokeSense Studio** page gives all visitors a prepared 20-second clip. If you sign in with Google, you can also upload your MP4, MOV, or WebM video (100 MB maximum). The site does not upload a video until you click *Start analysis*.

<div align="center"><img src="docs/readme/analyzer.jpg" alt="The StrokeSense Studio page with the prepared clip and the analysis controls" width="92%"></div>

### 2. Look at the annotated video

After approximately two minutes, the annotated video is available. Each rower has a color, a skeleton, a phase label and a body angle. The header of the video shows the catch offset of each seat.

<div align="center"><img src="docs/readme/annotated-frame.jpg" alt="A frame of the annotated video. The crew has R1 to R8 boxes and skeletons. A table shows the catch timing of each seat." width="92%"></div>

### 3. Examine each rower

Click a seat to see the frames of that rower. You can see the catch, the finish and each stroke with a flag. Each frame shows the stroke number and the time in the source video.

<div align="center"><img src="docs/readme/rower-frames.jpg" alt="The frame gallery for R4. It shows drive and recovery frames with skeletons and a flag." width="80%"></div>

### 4. Read the report

The HTML report is one file. It starts with the primary values and a Qwen-generated coaching summary for the crew. Then it shows the boat rhythm, the tracking coverage and the crew timing.

<div align="center"><img src="docs/readme/report-summary.jpg" alt="The report header: 8 rowers, 6 strokes, 22.4 spm and a 20 s clip. Below it is the LLM coaching summary." width="80%"></div>

<table>
<tr>
<td width="50%" valign="top">

**Crew timing at the catch.** Each bar shows the mean offset of one seat from the crew median catch. The whiskers show the range from stroke to stroke. In this analysis, the mean absolute offset was **118 ms**. Seats 2 and 6 were always after the crew median.

<img src="docs/readme/catch-timing.png" alt="A bar chart of the catch timing of R1 to R8 in milliseconds" width="100%">

</td>
<td width="50%" valign="top">

**One card for each rower.** Each card shows the number of strokes, the rate, the recovery-to-drive ratio and the body angles. It also shows a consistency score and the catch timing. At the bottom, it shows the LLM feedback and the measured flags.

<img src="docs/readme/rower-card.jpg" alt="The report cards for R1 and R2 with values, LLM feedback and measured flags" width="100%">

</td>
</tr>
</table>

<details>
<summary><b>The values from this analysis</b></summary>

<br>

| | R1 | R2 | R3 | R4 | R5 | R6 | R7 | R8 |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| **Frames with the rower (of 200)** | 197 | 200 | 200 | 200 | 199 | 200 | 200 | 199 |
| **Stroke cycles that StrokeSense can use** | 5 | 5 | 5 | 6 | 6 | 6 | 6 | 6 |
| **Catch offset from the crew median (ms)** | −11 | +306 | +75 | −64 | −37 | +285 | −54 | −113 |

- **Boat stroke rate:** 22.4 spm. All 8 rowers give data for this rate. The range is 20.0 to 23.4 spm for 16.3 s of data.
- **Crew selection:** StrokeSense found the crew in 200 of 200 frames. It ignored 34 other persons.
- **LLM summary for the crew:** *"limited forward body angle at catch and knees rising before body preparation"*. The report shows these items as possible problems for a coach to examine.

A value less than 0 is before the crew median. A value more than 0 is after the crew median. `R1` to `R8` are model track IDs. They are not seat numbers that a person examined.

For this demo, StrokeSense uses prepared measurements for all 200 sampled frames and prepared Qwen responses for six of the eight rowers. Each new run generates coaching for the remaining two rowers and the crew summary. Other videos follow the full analysis pipeline; a byte-identical copy of the public sample can reuse its prepared bundle. Refer to the [guest demo contract](infra/aws/GUEST_DEMO.md) and the [sample worker deployment](infra/aws/SAMPLE_WORKER.md).

</details>

---

## How StrokeSense operates

```mermaid
flowchart TB
    V(["Side-on rowing video · MP4 / MOV / WebM"]):::input

    subgraph SEE["1 · FOLLOW"]
        direction LR
        P["Pose estimation<br/>YOLO11n-pose · ONNX"]:::cv --> C["Crew selection<br/>largest aligned group"]:::cv --> T["Seat tracking<br/>R1 to Rn IDs"]:::cv
    end

    subgraph MEASURE["2 · MEASURE"]
        direction LR
        S["Stroke segmentation<br/>catch · drive · finish · recovery"]:::metrics --> K["Kinematics<br/>angles · rate · catch offset"]:::metrics --> F["Fault rules<br/>10 rules"]:::metrics
    end

    subgraph EXPLAIN["3 · COACHING CUES"]
        direction LR
        L["Qwen2.5-1.5B-Instruct<br/>llama.cpp · local"]:::llm
        R["Rule-based cues<br/>if the LLM is not available"]:::llm
    end

    subgraph OUT["OUTPUT"]
        direction LR
        O1[/"Annotated video"/]:::out
        O2[/"HTML report"/]:::out
        O3[/"JSON data"/]:::out
    end

    V --> Q{"Public demo clip?"}:::input
    Q -->|no| SEE --> MEASURE --> EXPLAIN --> OUT
    Q -->|yes| PREP["Stored values<br/>all 200 frames"]:::metrics --> EXPLAIN

    classDef input fill:#E63946,stroke:#E63946,color:#fff
    classDef cv fill:#1D3557,stroke:#5B8DEF,color:#fff
    classDef metrics fill:#14213D,stroke:#2A9D8F,color:#fff
    classDef llm fill:#3C2A5C,stroke:#8E7CC3,color:#fff
    classDef out fill:#F1FAEE,stroke:#1D3557,color:#0B1F44
    style SEE fill:#5B8DEF14,stroke:#5B8DEF
    style MEASURE fill:#2A9D8F14,stroke:#2A9D8F
    style EXPLAIN fill:#8E7CC314,stroke:#8E7CC3
    style OUT fill:#E6394614,stroke:#E63946
```

### Qwen coaching feedback generation

StrokeSense runs **Qwen2.5-1.5B-Instruct (Q4_K_M)** through **llama.cpp** inside the CPU analysis worker. It supplies technique flags and sample context derived from saved measurements, then generates **per-rower observations, actionable coaching cues, and a crew summary** for the downloadable HTML report. The analysis pipeline produces the numerical measurements, charts, and annotated video; Qwen produces the explanatory text. Generation runs locally in the worker, without sending the video or prompts to an external LLM service.

Each rower receives a separate generation request to keep that rower's findings together. Responses are checked for the required structure, valid finding references, text constraints, and matching report provenance. A response that fails validation gets **one corrective retry**. If generation fails or times out, the report retains the measured results and rule-based cues. Missing measurements remain unavailable.

For the fixed **20-second public demo**, all measurements and **six rower responses** are prepared in advance. Each new run generates coaching for the **remaining two rowers and the crew summary**. Other videos follow the full analysis pipeline. The [sample worker documentation](infra/aws/SAMPLE_WORKER.md) explains how prepared and live generation are recorded.

**Implementation:** [local Qwen runtime](strokesense/strokesense/local_llm.py) · [feedback generation and validation](strokesense/strokesense/llm_feedback.py) · [AWS worker integration](strokesense/aws_app/worker.py).

### The ten fault rules

| Phase | Flag | Condition that the rule looks for |
|---|---|---|
| **Catch** | "Not enough body angle at the catch" | The shoulders are not in front of the hips (approximately 1 o'clock). |
| | "Lunging / over-reaching at the catch" | The rower moves the shoulders forward at the catch, not during the recovery. |
| | "Over-compressed at the catch" | The slide continues after the shins are vertical. |
| **Drive** | "Shooting the slide" | The seat moves before the shoulders move. |
| | "Breaking the arms early" | The elbows bend before the legs are almost down. |
| | "Opening the back too early" | The body moves back before the legs push. |
| **Finish** | "Too much layback at the finish" | The body moves back more than approximately 11 o'clock. |
| | "Upright finish (little body swing)" | The body does not move back after the vertical position. |
| **Recovery** | "Rushing the slide" | The recovery is too short compared with the drive (approximately 2:1 at low rates). |
| | "Knees up before the body is set" | The knees go up before the body angle is set. |

You can change the limits of each rule. The faults, cues and severity levels are in [`strokes.py`](strokesense/strokesense/strokes.py). StrokeSense calculates the body angles in [`kinematics.py`](strokesense/strokesense/kinematics.py).

---

## Try StrokeSense

<div align="center"><img src="docs/readme/how-it-works.jpg" alt="The three steps on the website: sign in with Google, select a rowing video, examine your results" width="92%"></div>

| | |
| --- | --- |
| **Free public demo** | One click. An account is not necessary. Each demo has a different job and report. |
| **Your video** | Google sign-in · MP4, MOV, or WebM · **100 MB** maximum for each video |
| **Account limit** | **15** analyses each UTC day and **50** analyses each UTC month. There is no limit for each week. |
| **Demo limit** | 50 new demos each UTC day and 250 each UTC month. This limit is for all visitors together. |
| **Results** | Annotated video, rower frames and a technique report. You can open or close each of the three sections. You can download the report as one HTML file. StrokeSense keeps the analyses for your account for **3 days**. |
| **Saved demo** | Your browser keeps your last demo report and video. You can open them again without a new job until you delete or replace them. |
| **My Analyses** | A list of your analyses. If you refresh the page during an analysis, the site connects to the same job again. You do not upload the video again. |
| **Display name** | Click your name in the header to change it. After each change, you must wait 10 minutes for the next change. |
| **Website feedback** | When you sign in, you can give a rating and a comment. You can give one rating each 7 days. |
| **Premium** | *Not available at this time.* A faster CPU preview is only for approved accounts. Analysis with a cost is not available. GPU analysis is not available. |

> [!TIP]
> **For the best results:** Record from the side of the boat, at 90 degrees to the boat. Keep the full crew in the frame. Keep the camera as stable as possible. A short, clear clip is better than a long clip that moves.

---

## Architecture

```mermaid
flowchart TB
    subgraph Client["Browser"]
        A["Vercel site · website-aws-dev/"]
    end
    subgraph Identity["Identity"]
        C["Amazon Cognito + Google sign-in"]
    end
    subgraph API["Control plane"]
        direction LR
        B["API Gateway + Lambda<br/>ownership · limits · signed links"]
        E[("DynamoDB<br/>jobs · limits")]
        H["EventBridge<br/>reconciliation Lambda"]
        B --> E
        H --> E
    end
    subgraph Compute["Analysis"]
        direction LR
        G["Amazon ECR<br/>worker image"] --> F["AWS Batch on Fargate<br/>2 vCPU · 4 GiB<br/>pose · metrics · Qwen"]
    end
    D[("Private S3 · videos · reports")]

    A <--> C
    A -->|signed requests| B
    A -->|temporary signed links| D
    B -->|submit job| F
    H -.->|try again or close| F
    F -->|annotated video · report| D
    B --> D

    classDef default fill:#14213D,stroke:#5B8DEF,color:#fff
    style Client fill:#E6394622,stroke:#E63946
    style Identity fill:#8E7CC322,stroke:#8E7CC3
    style API fill:#5B8DEF22,stroke:#5B8DEF
    style Compute fill:#FF990022,stroke:#FF9900
```

<details>
<summary><b>The sequence of one analysis</b></summary>

<br>

```mermaid
sequenceDiagram
    autonumber
    actor R as Rower or coach
    participant W as Vercel site
    participant API as API Gateway + Lambda
    participant DB as DynamoDB
    participant S3 as Private S3
    participant B as Batch / Fargate worker

    R->>W: Select the video · Start analysis
    W->>API: Request an upload (auth token)
    API->>DB: Examine the account and the limit
    API-->>W: Temporary signed upload link
    W->>S3: Upload the video directly
    W->>API: Tell the API that the upload is complete
    API->>B: Submit the analysis job
    loop Status check
        W->>API: Request the job status
        API->>DB: Read the job record
    end
    B->>S3: Read the video
    B->>B: Pose → tracking → strokes → flags → cues
    B->>S3: Store the video, report and JSON data
    B->>DB: Set the job to complete
    W->>API: Request the results
    API-->>W: Signed links for the report and video
    W-->>R: Video · frames · report
```

The guest demo uses a different routing. It has session job IDs and different limits. EventBridge starts a reconciliation Lambda. This Lambda finds jobs that stop or do not operate correctly. Thus, the limits and the job status stay correct.

</details>

The API makes sure that each job is for the correct account. It applies the limits for each video and for each account. It gives only temporary signed links to the files. **Terraform** in [`infra/aws/`](infra/aws/) has all the infrastructure. The deployment tools for the API and the worker are also in that folder.

---

## Benchmark

We compared StrokeSense with **Sports2D 0.8.35** on seven clips. We used the **development snapshot of November 29** (`fa1da784`). The two tools used the same 10 FPS input and the same Docker limits (2 vCPU, 4 GiB RAM). There were 14 analyses in total.

<table>
<tr>
<td width="50%">

```mermaid
%%{init: {"themeVariables": {"xyChart": {"plotColorPalette": "#E63946"}}}}%%
xychart-beta
    title "Median analysis time (s): less is better"
    x-axis ["StrokeSense", "Sports2D"]
    y-axis "seconds" 0 --> 180
    bar [128.0, 166.6]
```

</td>
<td width="50%">

```mermaid
%%{init: {"themeVariables": {"xyChart": {"plotColorPalette": "#E63946"}}}}%%
xychart-beta
    title "Median processing cost for each clip (cents): less is better"
    x-axis ["StrokeSense", "Sports2D"]
    y-axis "cents" 0 --> 0.5
    bar [0.354, 0.458]
```

</td>
</tr>
</table>

| Metric | Target | StrokeSense | Sports2D |
| --- | ---: | ---: | ---: |
| Video frames kept | ≥ 95% | **100%** (1,430 of 1,430) | 99.5% (1,423 of 1,430) |
| Median analysis time | < 150 s | **128.0 s** | 166.6 s |
| Estimated median processing cost for each clip | < $0.005 | **$0.00354** | $0.00458 |
| Completed analyses | 100% | **7 of 7** | 7 of 7 |

<div align="center">

**23.2% faster** · **22.8% less processing cost** · **all frames kept**

</div>

The processing cost of the two tools uses the same rate of $0.09874 each hour. These are local test results. They are not AWS bills or cloud latency. They do not show the precision of the tracking or the value of the coaching. We did this test before the December changes to the guest demo and before the Qwen worker. Do not use these results as a benchmark of the pipeline with Qwen.

---

## Use StrokeSense on your computer

The Python pipeline operates fully on your computer. It makes the same annotated video, HTML report and JSON data. For the full procedure, refer to [`strokesense/README.md`](strokesense/README.md).

**You must have:** Python 3 and the packages in `requirements.txt`. FFmpeg is optional. We recommend FFmpeg for MP4 output.

<details open>
<summary><b>macOS or Linux</b></summary>

```bash
cd strokesense
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt

# One rower on an indoor rowing machine
python3 -m strokesense.cli path/to/erg.mp4 --single

# A crew from the side: 30 s, start at 0:05
python3 -m strokesense.cli path/to/crew.mp4 --start 5 --duration 30
```

</details>

<details>
<summary><b>Windows PowerShell</b></summary>

```powershell
cd strokesense
py -3 -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt

python -m strokesense.cli "C:\path\to\erg.mp4" --single
python -m strokesense.cli "C:\path\to\crew.mp4" --start 5 --duration 30
```

</details>

By default, StrokeSense writes results under `strokesense/results/<video-stem>--<source-path-hash>/` when run from the `strokesense/` directory. Open `report.html` in that result directory.

### Tests

Run these commands from the repository root, with a Python virtual environment active:

```bash
# Install the same analysis/hosting dependencies and detector pins as CI.
python3 -m pip install -r strokesense/requirements-demo-hosted.txt -c strokesense/constraints-aws-cpu.txt boto3==1.44.13

# Analysis regressions, including synthetic detector checks
python3 strokesense/quality.py

# AWS API/worker contracts and deployment helpers, with fake cloud clients
(cd strokesense && python3 -m unittest discover -s aws_app -p 'test_*.py' -q)
python3 -m unittest discover -s infra/aws -p 'test_deploy_*.py' -q

# Local hosted integration checks
python3 -m unittest discover -s strokesense/hosting_tests -p 'test_*.py' -v

# Static website's Node tests and build
npm --prefix website-aws-dev ci --ignore-scripts
npm --prefix website-aws-dev test
npm --prefix website-aws-dev run build
```

The [GitHub Actions workflows](.github/workflows) also run the native Chrome
browser scripts, scoped Python coverage and Terraform validation. Those checks
run on relevant pull requests to `dev-consolidated` and `main` before promotion.
The Node tests above check frontend contracts; native browser checks are a
separate suite. See [project status and verification](docs/PROJECT_STATUS.md)
for dated results and the remaining validation work.

The detector tests put known technique faults into **synthetic** pose sequences. These tests show that the rules operate as specified. They do not show the precision of the analysis on typical rowing videos.

---

## Repository map

Start with [current project status and evidence](docs/PROJECT_STATUS.md). The
[AI-assisted development log](llm.md) links the dated history; historical Alpha
and Render documents are retained with their scope labeled.

```text
stroke-sense/
├── website-aws-dev/        Live Vercel site: analyzer, My Analyses, feedback, browser tests
├── strokesense/
│   ├── strokesense/        CV pipeline: pose, crew tracking, strokes, kinematics, report, LLM
│   ├── aws_app/            Lambda API, limits, guest demo, Batch worker, reconciliation
│   └── tests/              Analysis and application regression tests
├── infra/aws/              Terraform and deployment and verification tools
├── docs/                   Project status, evaluation evidence and README images
│   └── ai-history/         Dated AI-assisted development logs
└── README-startups/        Startup proposals and project criteria
```

<details>
<summary><b>Branches and deployments</b></summary>

<br>

| Branch | Function |
| --- | --- |
| `main` | Primary development and deployment branch: project source, public documentation, CI, and the production source for the analyzer on AWS and Vercel |
| `dev-consolidated` | Integration branch. Feature pull requests go here first for verification (CI and Render demo). Then you merge it into `main`. |
| `aws-dev` | Previous mirror of `main`. Do not use this branch for development or deployment. |
| `strokesense-render-live` | Configuration for the previous Render analysis service |

The public Vercel project `strokesense-review` serves `website-aws-dev/`.
Release the verified `main` source explicitly; these GitHub workflows do not
deploy Vercel or the AWS worker. Confirm the production alias and source commit
after a release. Open feature pull requests against `dev-consolidated`.
CI operates on both branches. See the dated deployment snapshot in
[project status](docs/PROJECT_STATUS.md).

The reviewer study is a different project. We keep the previous Render code and blueprints for their services. The public analyzer does not use Render. A branch sync does not move videos, reports or reviewer data.

> [!CAUTION]
> Do not deploy a different Render service without approval from the operator. Do not make AWS infrastructure or enable processing with a cost without approval from the operator. If you do these steps, you can cause unwanted costs.

**Documents for operators:** [AWS infrastructure](infra/aws/README.md) · [Upload policy](infra/aws/FREE_UPLOAD_POLICY.md) · [Guest demo](infra/aws/GUEST_DEMO.md) · [Sample worker](infra/aws/SAMPLE_WORKER.md) · [Prepared sample verification](strokesense/strokesense/sample_data/README.md). The previous Render deployment documents are only for information.

</details>

---

## Roadmap

- [x] Pose tracking for many rowers, with automatic crew selection
- [x] Stroke segmentation, one stroke rate for the boat, and the catch timing of each seat
- [x] Annotated video, a frame gallery for each rower, and an HTML report in one file
- [x] Qwen-generated per-rower coaching feedback and crew summaries, with measured-report fallback
- [x] Sign-in, uploads, limits, a list of analyses and a free demo on AWS
- [ ] A library of cues with approval from coaches
- [ ] Full semantic validation of seat IDs, stroke IDs, measured values and coach-approved cue IDs, beyond the current schema and evidence checks.
- [ ] Validation on typical video with labels from coaches ([study template](docs/ALPHA_7_ROWERS_VALIDATION.md))
- [ ] Premium with faster results

The open items are not in the live service. For implementation evidence against the eight proposal criteria, see [current project status](docs/PROJECT_STATUS.md) and the [selected startup proposal](README-startups/readme-startupSelected.md).

---

## Known limits

> [!WARNING]
> - **One camera and 2D only.** The body angles change with the camera position and with objects in front of the rowers. If rowers overlap, the seat tracking can be incorrect.
> - **Estimates from fault rules.** The limits of the rules are only a first estimate. They must have validation with typical video and labels from coaches. A score does not show that a rower is good or that a boat is fast.
> - **Model IDs are not seats.** `R1` to `R8` are tracks. They are not seat numbers that a person examined. The rates and phases come from body movement, not from the blade in the water.
> - **Get approval first.** Use only video that the athletes agree to. Do not put video that identifies a person in a public repository. Do not put the results of other persons there.
> - **Not medical instructions.** StrokeSense does not find injuries. It does not replace a coach.

<br>

<div align="center">

**[Try the free demo](https://strokesense-review.vercel.app/demos/)**

We made StrokeSense for rowers and for the coaches who monitor them. The rowing photos on the website come from Unsplash. All the analysis images in this README come from the public 20-second demo clip.

</div>
