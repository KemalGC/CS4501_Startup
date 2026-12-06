# StrokeSense project status and evidence

**Review date: December 6, 2026. Baseline main commit:
[`e53aff10`](https://github.com/KemalGC/CS4501_Startup/commit/e53aff1011dbbcded40368257b44dd52461585c5).**
This page distinguishes current source capabilities from historical plans and
empirical results. It maps the eight criteria recorded in the
[selected startup proposal](../README-startups/readme-startupSelected.md).
The official final grading rubric is not included in this repository, so this
map does not claim complete rubric compliance or predict a grade.

## Current entry points

| Purpose | Entry point |
| --- | --- |
| Production application | [strokesense-review.vercel.app](https://strokesense-review.vercel.app/) |
| Fixed public sample and analyzer | [Production demo](https://strokesense-review.vercel.app/demos/) |
| Separate reviewer study | [StrokeSense review study](https://strokesense-review.kemalgcortuk.chatgpt.site/) |
| Current source and architecture | [`main` README](../README.md), [AWS worker](../strokesense/aws_app/worker.py), [website](../website-aws-dev/) |
| Local analysis instructions | [Technical README](../strokesense/README.md) |

`main` is the canonical development and production source. The directory name
`website-aws-dev` remains for compatibility; it does not identify a different
current public website. The Python review app, older Render deployment guides,
and optional saved-evidence coaching CLI remain separate tools. They should not
be substituted for the current production deployment in a demonstration.

### Deployment snapshot — December 6, 2026

Read-only requests to the production homepage and `/demos/` returned HTTP 200.
The Vercel production record was `READY` at source commit
[`bafc53be`](https://github.com/KemalGC/CS4501_Startup/commit/bafc53beb7a8990ebebf81a5b9a33146a1add922),
created December 3 with `aws-dev` in its historical Git metadata. That commit
is also an ancestor of current `main`. The production project is released
explicitly; these repository test workflows do not deploy it. Therefore this
cleanup's source changes, including the analytics fix, are not established as
live by a merge alone. This check did not start an analysis or inspect private
AWS settings, videos or participant records.

## Proposal criteria and current evidence

| Proposal criterion | Current implementation evidence | Remaining evidence or limitation |
| --- | --- | --- |
| **1. Solve one specific problem** | The [analysis pipeline](../strokesense/strokesense/cli.py) produces rowing measurements, candidate technique flags, annotated media, and reports. | Demonstrating time saved and useful coaching detail requires measured user outcomes. Completing an analysis is not evidence of technique accuracy. |
| **2. Access target customers** | A [seven-reviewer Alpha plan](ALPHA_7_ROWERS_VALIDATION.md), [study workflow](../EIGHTS_STUDY.md), and separate review site exist. | Planned people, clip counts, and software fixtures do not establish completed independent reviews. Consent-cleared study exports and the analysis method are needed for any customer-validation claim. |
| **3. Know the infrastructure** | The [AWS backend](../strokesense/aws_app/), [Terraform configuration](../infra/aws/), and [Vercel frontend](../website-aws-dev/) implement uploads, queued jobs, stored results, and account flows. | Unit tests and configuration files do not prove every live deployment setting or external-service integration. Live acceptance must identify the tested deployment and date. |
| **4. Reimagine the workflow** | Reports combine measured flags, source-linked media, crew timing, and generated explanations; saved analyses can be reopened. | Differentiation, adoption, and coaching effectiveness still require comparative or customer evidence. This is not a claim to be the first rowing analysis product. |
| **5. Make a generative model core** | [Local Qwen](../strokesense/strokesense/local_llm.py) generates evidence-conditioned prose through [llm_feedback.py](../strokesense/strokesense/llm_feedback.py), integrated by the [AWS worker](../strokesense/aws_app/worker.py). | The fixed sample uses prepared measurements and six prepared rower responses; two rower responses and the crew summary are generated for a run. A failed generation leaves an explicitly labelled measured-report fallback. [Sample provenance](../infra/aws/SAMPLE_WORKER.md). |
| **6. Validate before releasing output** | Production validates JSON structure, rower/finding references, text constraints, model identity, and report/measurement binding before replacing report prose. [Output tests](../strokesense/tests/test_llm_feedback.py). | These checks do not prove free-form advice is correct or coach-approved. The proposal's independently reviewed findings and authenticated approved-cue process are not established by the production checks. |
| **7. Correct automatically** | Production allows one corrective retry per generated response, then falls back to the measured report on failure. [Worker regression tests](../strokesense/aws_app/test_qwen_worker.py) cover rejection and fallback contracts. | The separate [saved-evidence CLI](../strokesense/COACHING_CLI.md) permits at most three total attempts and returns `published=false`. Its fictional reviewed fixtures do not establish production coach approval or an empirical correction-success rate. |
| **8. Deploy an MVP** | Current source supports the public sample, account uploads, queued analysis, saved results, deletion, and feedback; the application entry points are above. | Deployed capability does not establish the original customer hypothesis, general accuracy, or professional coaching approval. Premium/GPU access and broader validation remain limited as documented in the [README](../README.md). |

## What the public demo actually runs

The fixed twenty-second sample is matched by its exact media hash. Its full
measurement and rendered-media bundle was prepared from model output; a demo
request does not run fresh pose inference, tracking, or rendering. Six rower
coaching responses are also prepared and bound to the sample, model, and prompt.
The worker generates the remaining two rower responses and crew summary for the
request. Ordinary uploaded videos use the analysis pipeline. The report and
status metadata distinguish generated coaching from the measured fallback.
See [SAMPLE_WORKER.md](../infra/aws/SAMPLE_WORKER.md),
[prepared_demo.py](../strokesense/aws_app/prepared_demo.py), and the
[prepared-coaching contracts](../strokesense/aws_app/test_prepared_coaching.py).

This reuse supports a responsive demonstration. It is not evidence of fresh
vision inference on every demo request, nor does it validate the rowing findings.

## Engineering evidence and reproduction

The following checks have distinct scopes. Run them in a suitable environment
with the dependencies specified by their workflows, and record the actual result
with its commit. The presence of a test or workflow is not a passing test result.

| Check | Repository entry point | What it measures |
| --- | --- | --- |
| Core Python regression suite | `python strokesense/quality.py`; [workflow](../.github/workflows/strokesense-quality.yml) | Offline software behavior, including synthetic analysis fixtures. |
| AWS API and worker contracts | From `strokesense/`: `python -m unittest discover -s aws_app -p 'test_*.py' -q`; [workflow](../.github/workflows/strokesense-aws-dev-ci.yml) | Offline authorization, limits, worker, and artifact contracts; external services/inference are simulated where tests specify. |
| Frontend tests | `npm --prefix website-aws-dev test`; [package scripts](../website-aws-dev/package.json) | JavaScript syntax and Node test contracts. Native-browser acceptance is a separate check. |
| Scoped Python coverage | [Alpha coverage workflow](../.github/workflows/strokesense-alpha-coverage.yml) | Coverage of the Python package under the specified offline suite, not whole-product, real-video, or coaching accuracy. |
| Browser workflows | [Browser workflow](../.github/workflows/strokesense-browser.yml) and [hosted workflow](../.github/workflows/strokesense-hosted.yml) | The particular browser/hosted paths and fixtures configured by each workflow. These do not represent human participants. |

For submission evidence, record the tested commit, commands, runtime, failures,
skips, and coverage scope. Distinguish test executions from unique test cases:
imported fixtures may be discovered more than once. Preserve the AI-assistance
history in [llm.md](../llm.md) and its linked logs. Historical authorship that was
not recorded remains unknown; a passing test is not evidence that a person
reviewed it or that it preceded the implementation.

### Local verification — December 6, 2026

Multiple AI agents reviewed and tested the cleanup working tree based on the
baseline above. These are observed local results; they do not imply human code
review or successful GitHub Actions runs for a subsequently published commit.
Python checks used Python 3.12.16 with `requirements-demo-hosted.txt`,
`constraints-aws-cpu.txt`, and `boto3==1.44.13`. Core, coverage and native-browser CI use Python 3.11; hosted CI uses Python
3.14. Those environments need their own CI results.

| Suite | Command and working directory | Observed result |
| --- | --- | --- |
| Core analysis and application | Repository root: `python strokesense/quality.py` | 882 unittest executions and four legacy synthetic analysis checks passed. |
| AWS API/worker | `strokesense/`: `python -m unittest discover -s aws_app -p 'test_*.py' -q` | 226 executions passed. |
| Hosted integration | Repository root: `python -m unittest discover -s strokesense/hosting_tests -p 'test_*.py' -v` | 85 executions passed. |
| Deployment helpers | Repository root: `python -m unittest discover -s infra/aws -p 'test_deploy_*.py' -q` | 178 executions passed. |
| Frontend (Node 24.22.3) | Repository root: `npm --prefix website-aws-dev test` | 242 Node test executions passed. |
| Website build | Repository root: `npm --prefix website-aws-dev run build` | Passed. |

These are execution counts, not a deduplicated inventory of unique tests or
an issue-to-test mapping. Offline suites use simulated services and synthetic
fixtures where specified by the tests. No new cloud inference, athlete
validation, or paid job is represented by these results. Local native-browser
execution was unavailable. Native-browser execution and the other remote
environments are recorded separately in the
[cleanup pull request checks](https://github.com/KemalGC/CS4501_Startup/pull/208/checks).

Coverage was measured separately with `coverage==7.10.7`, from `strokesense/`:

```sh
python -m coverage run --branch --source=strokesense -m unittest discover -s tests -p 'test_*.py' -v
python -m coverage report --skip-empty
python -m coverage json -o coverage.json
```

All 882 executions passed in that repeat run. The declared scope is the
`strokesense` Python package: 68 files, with zero excluded statements reported.

| Coverage measure | Covered / total | Percentage |
| --- | ---: | ---: |
| Statements (line coverage) | 8,715 / 11,386 | 76.54% |
| Branches | 3,091 / 4,618 | 66.93% |
| Combined coverage.py measure | Statements and branches together | 73.77% (displayed as 74%) |

This scope excludes the AWS package, JavaScript frontend, infrastructure, and
other services. It is not full-product coverage or rowing accuracy. Historical
Alpha coverage values used older code and scopes and are not interchangeable
with this measurement. No unprovided grading threshold is assumed satisfied.

## Human validation and historical records

The public repository contains a historical Alpha plan and a blank participant
template, not a current consent-cleared aggregate study result. The planned
review-time, usefulness, and independent technique-agreement targets in
[ALPHA_7_ROWERS_VALIDATION.md](ALPHA_7_ROWERS_VALIDATION.md) must be assessed from
actual eligible responses with denominators. This source review does not
establish whether later private study collection is complete. Keep participant
identities, consent records, and raw private responses out of public Git.

[QUALITY_REVIEW.md](../QUALITY_REVIEW.md) records the earlier ten-clip study
design. [EIGHTS_STUDY.md](../EIGHTS_STUDY.md), the Alpha document, and the AI work
logs describe later but still dated checkpoints. Their old branches, planned
sessions, incomplete deployment steps, and test totals are historical evidence.
Closing an issue or a superseded pull request does not convert its unfinished
acceptance checklist into a verified result. The original outcomes and honest
limitations are retained.

Before claiming the customer hypothesis or the full proposal is validated,
separate evidence is still needed for independently reviewed technique labels,
coach-approved recommendations, and the stated user-outcome metrics. No
software cleanup can substitute for those measurements or for checking the
actual final assignment instructions and deliverables.
