# Premium CPU processing

Premium now has a prepared CPU execution path that requests twice the CPU and
memory allocated to a Free analysis. It remains **Coming soon**. Committing or
publishing this source does not enable billing or submit a paid job.

| Per-analysis allocation | Free | Premium CPU |
| --- | ---: | ---: |
| Fargate vCPUs | 2 | 4 |
| Memory | 4 GiB | 8 GiB |
| ONNX inference threads | 2 | 4 |
| Public upload allowance | 300 MB per seven days after the weekly rollout | 3 GB per week, planned |

These are resource allocations. A twofold processing-speed improvement has
not been measured. Both profiles use the same CPU pose/technique pipeline;
additional CPU does not imply improved model accuracy.

## Private CPU preview

The separately gated private preview lets an operator allowlist a verified
Cognito account for the 4-vCPU/8-GiB/four-thread allocation. This is a compute
option on the **Free** tier: it shares the same 300 MB weekly ledger, 100 MB
video cap, Free storage paths, and three-day report access. It grants no paid
credits, administrator role, subscription, queue priority, or 3 GB allowance.
The public website continues to display **Coming soon**.

The API checks the immutable authenticated Cognito `sub` against a server-only
allowlist at upload creation and again at submission. `GET /account` exposes
only the current account's capability and allowance. CPU settings are chosen
from the stored server-authorized mode, never from browser overrides.

See [PREMIUM_PREVIEW.md](PREMIUM_PREVIEW.md) for the scoped deployment helper.
It updates the CPU worker and Lambda code before enabling the private gate;
both public paid gates and GPU processing stay disabled. The original
weekly-migration helper does not perform this worker upgrade.

## Implementation

`strokesense/aws_app/compute.py` defines both profiles. The API selects one from
the stored upload tier, after server-side quota/credit reservation. It never
accepts a browser's requested vCPU, memory, thread count, or override object.
`SubmitJob.containerOverrides.resourceRequirements` sets both `VCPU` and
`MEMORY`; both profiles reuse the existing Batch job definition and queue.

The worker passes the profile's thread count to the CLI and its ONNX session,
and overrides the container's OpenMP, OpenBLAS, and MKL thread defaults. It
validates the exact owner/job/tier report path before accessing storage.
Paid reports, annotated video, library entries, and consented administrative
playback use the paid prefix and existing ownership/retention checks.

The job's requested allocation is included in the report's `compute_profile`
and timing sidecar. These configuration values are not utilization or speed
measurements. Existing `analysis_wall_ms` and `cpu_time_ms` remain measurements.

## Activation remains separate

All of the following must hold before the API admits a paid job:

1. CPU processing is configured and the public Batch queue is enabled.
2. `PAID_CPU_ANALYSIS_ENABLED=true` is configured on the API.
3. `PAID_BILLING_ENABLED=true` is configured on the API.
4. The account has a server-issued paid credit which can be reserved atomically.

Both paid gates are checked at upload creation and again before submission.
Reconciliation and access to existing results continue if either gate is
subsequently disabled. Daily/monthly submission caps still apply to both tiers.

Terraform's `enable_paid_cpu_analysis` defaults to `false`. Enabling it also
requires `enable_cpu_analysis=true`, no smoke mode, and `cpu_max_vcpus>=4`.
Terraform still sets `PAID_BILLING_ENABLED=false`: a compute setting alone
cannot launch a subscription or create an entitlement. The frontend continues
to offer Free uploads, with the separately authorized private compute option,
and a public Premium plan marked Coming soon.

The legacy paid-credit ledger is the gated backend entitlement mechanism.
Payment checkout, verified payment webhooks, and the advertised **3 GB weekly
Premium allowance are not implemented by this change**. They need a separate
launch implementation; do not advertise the credit ledger as that allowance.
The prepared paid upload cap is the existing 750 MB maximum and report
retention is 30 days. These are not active public Premium benefits yet.

## Deployment sequence

The existing weekly-allowance helper updates Lambda code and Free allowance
settings. It does **not** rebuild the CPU worker, enable Premium, or change
Batch resources. It refuses a configuration with any paid gate enabled.

For an authorized Premium launch, deploy in this order:

1. Complete any initial weekly migration with the ordered helper described in
   [WEEKLY_ALLOWANCE.md](WEEKLY_ALLOWANCE.md). Preserve the active Free policy.
2. Build the updated CPU image and benchmark it under both allocations using
   the same representative clip. Record the image digest and measured times.
3. Push that reviewed image under a unique tag, update the existing Batch
   definition's `worker_image_tag`, and verify the deployed image digest.
   Keep both paid API gates disabled during this step.
   The old worker rejects paid paths and always uses two threads, so an API-only
   deployment is insufficient.
4. Deploy the current API/reconciler package, verify both paid gates remain
   disabled, and confirm Free analysis still uses 2 vCPUs/4 GiB.
5. Complete and verify the payment/entitlement implementation and Premium
   weekly allowance. Review the real account quota and task cost before enabling
   paid admission. Run an authorized end-to-end paid video after activation.

There is no new always-on service, GPU, separate paid queue, or higher global
capacity limit in this change. The default `cpu_max_vcpus=10` is shared:
for example, two paid jobs plus one free job occupy all ten vCPUs. The actual
regional Fargate quota can be lower and may cause queueing. Increasing job size
does not itself provide queue priority.

The user's existing requirement to approve additional billable AWS changes
still applies. No Terraform apply or live paid job is part of the code change.

## Local comparison in IntelliJ PowerShell

From the updated project, choose the same real rowing clip of at most 100 MB
for both runs. Docker Desktop must use Linux containers and have enough CPU
and memory available for the 4-vCPU/8-GiB run.

```powershell
& {
    $ErrorActionPreference = 'Stop'
    Set-Location 'C:\Users\kemal\IdeaProjects\CS4501_StartupAws'
    $sampleVideo = Read-Host 'Full path to the same rowing clip (100 MB or less)'

    & '.\infra\aws\benchmark-cpu-worker.ps1' -VideoPath $sampleVideo -Tier free -ImageTag 'strokesense-aws-cpu:premium-check'
    & '.\infra\aws\benchmark-cpu-worker.ps1' -VideoPath $sampleVideo -Tier paid -ImageTag 'strokesense-aws-cpu:premium-check' -SkipBuild
}
```

Both runs use identical footage and the same built image, with fresh analysis
outputs and the corresponding CPU/memory/thread limits. The script validates a
real report and prints elapsed seconds, usable strokes, and the output folder.
It makes no AWS calls. A local result measures the local Docker environment,
not Fargate queueing, image-pull time, or live end-to-end service latency.

## AWS references and cost

- [AWS Batch supported CPU/memory combinations](https://docs.aws.amazon.com/batch/latest/userguide/job_definition_parameters.html)
- [SubmitJob resource overrides](https://docs.aws.amazon.com/batch/latest/APIReference/API_SubmitJob.html)
- [Fargate service quotas](https://docs.aws.amazon.com/general/latest/gr/ecs-service.html)
- [Fargate pricing](https://aws.amazon.com/fargate/pricing/)
- [ONNX Runtime thread configuration](https://onnxruntime.ai/docs/performance/tune-performance/threading.html)

At the published Linux/x86 N. Virginia example rates, CPU plus memory is about
$0.0987 per task-hour for Free and $0.1975 per task-hour for Premium. This
calculation excludes logs, networking, public IPv4, and other services.
Premium costs twice as much per task-second; cost per completed video depends
on its measured runtime. Fargate bills image download through termination.
