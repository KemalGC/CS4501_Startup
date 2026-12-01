# Offline, zero-AWS-write preflight for the AWS Batch CPU container.
# Example from the repository root:
#   .\infra\aws\benchmark-cpu-worker.ps1 -VideoPath 'C:\Users\kemal\Videos\my-real-clip.mp4'
param(
    [Parameter(Mandatory = $true)]
    [string]$VideoPath,

    [string]$ImageTag = 'strokesense-aws-cpu:smoke',

    [ValidateSet('free', 'paid', 'preview')]
    [string]$Tier = 'free',

    [switch]$SkipBuild
)

$ErrorActionPreference = 'Stop'
$Tier = $Tier.ToLowerInvariant()
$allocatedCpus = if ($Tier -eq 'free') { 2 } else { 4 }
$memoryGiB = if ($Tier -eq 'free') { 4 } else { 8 }
$maxVideoBytes = if ($Tier -eq 'paid') { 750000000 } else { 100000000 }
$reportTier = if ($Tier -eq 'paid') { 'paid' } else { 'free' }
$computeMode = if ($Tier -eq 'preview') { 'premium_preview' } else { 'standard' }
$paidEnabled = if ($Tier -eq 'paid') { 'true' } else { 'false' }
$previewEnabled = if ($Tier -eq 'preview') { 'true' } else { 'false' }

$sample = Get-Item -LiteralPath $VideoPath -ErrorAction Stop
if ($sample.PSIsContainer) {
    throw 'VideoPath must identify a video file, not a directory.'
}
if ($sample.Extension.ToLowerInvariant() -notin @('.mp4', '.mov', '.webm')) {
    throw 'Only MP4, MOV and WebM clips are supported.'
}
if ($sample.Length -le 0 -or $sample.Length -gt $maxVideoBytes) {
    throw "The $Tier CPU benchmark requires a nonempty file no larger than $($maxVideoBytes / 1000000) MB."
}

$strokesenseDir = (Resolve-Path (Join-Path $PSScriptRoot '..\..\strokesense')).Path
$reportDir = Join-Path $env:TEMP ("strokesense-cpu-benchmark-" + [guid]::NewGuid().ToString('N'))
New-Item -ItemType Directory -Path $reportDir | Out-Null

$dockerOs = docker info --format '{{.OSType}}'
if ($LASTEXITCODE -ne 0 -or $dockerOs.Trim() -ne 'linux') {
    throw 'Start Docker Desktop in Linux-container mode before benchmarking.'
}

if (-not $SkipBuild) {
    Write-Host 'Building the CPU image for AWS Fargate linux/amd64...'
    $sampleMedia = (Resolve-Path (Join-Path $PSScriptRoot '..\..\website-aws-dev\sample-media')).Path
    docker build --platform linux/amd64 --build-context "sample_media=$sampleMedia" -f (Join-Path $strokesenseDir 'Dockerfile.aws-cpu') -t $ImageTag $strokesenseDir
    if ($LASTEXITCODE -ne 0) {
        throw 'Docker image build failed. Do not push an unverified image to ECR.'
    }
}

$inputMount = "type=bind,source=$($sample.DirectoryName),target=/input,readonly"
$outputMount = "type=bind,source=$reportDir,target=/output"

Write-Host "Running real-video inference with $Tier limits ($allocatedCpus vCPUs, $memoryGiB GiB)..."
$watch = [System.Diagnostics.Stopwatch]::StartNew()
docker run --rm --platform linux/amd64 "--cpus=$allocatedCpus" "--memory=$($memoryGiB)g" --pids-limit=256 `
    --env "OMP_NUM_THREADS=$allocatedCpus" --env "OPENBLAS_NUM_THREADS=$allocatedCpus" --env "MKL_NUM_THREADS=$allocatedCpus" `
    --mount $inputMount --mount $outputMount `
    --entrypoint python $ImageTag -m strokesense.cli "/input/$($sample.Name)" `
    --out /output --fps 10 --dominant-crew --threads $allocatedCpus --fresh --bounded-media --prepared-sample-cache
$runExit = $LASTEXITCODE
if ($runExit -ne 0) {
    $watch.Stop()
    throw "The container exited $runExit after $([int]$watch.Elapsed.TotalSeconds) seconds. Do not publish it. Diagnostic output is in $reportDir."
}

$reports = @(Get-ChildItem -LiteralPath $reportDir -Recurse -File -Filter 'report.html')
if ($reports.Count -ne 1) {
    throw "Expected exactly one report.html, found $($reports.Count). Do not publish the image."
}
$metricsPath = Join-Path $reports[0].DirectoryName 'metrics.json'
if (-not (Test-Path -LiteralPath $metricsPath -PathType Leaf)) {
    throw 'The CLI did not generate metrics.json. Do not publish the image.'
}

# Invoke exactly the same validation that the real Batch worker executes
# before writing report.json to S3 (bounds, metrics shape, nonzero strokes).
$validateCode = @"
from pathlib import Path
import json
from aws_app.worker import _require_config, _report_payload, _enrich_coaching, MAX_COACHING_SECONDS
job = '0' * 32
owner = '0' * 24
environment = {
    'STROKESENSE_JOB_ID': job,
    'STROKESENSE_USER_HASH': owner,
    'STROKESENSE_S3_BUCKET': 'strokesense-offline-probe',
    'STROKESENSE_INPUT_KEY': f'uploads/{owner}/{job}/original.mp4',
    'STROKESENSE_REPORT_KEY': f'reports/$reportTier/{owner}/{job}/report.json',
    'STROKESENSE_ANALYSIS_TIER': '$reportTier',
    'STROKESENSE_COMPUTE_MODE': '$computeMode',
    'STROKESENSE_ENABLE_PAID_CPU': '$paidEnabled',
    'STROKESENSE_ENABLE_PREMIUM_PREVIEW': '$previewEnabled',
    'STROKESENSE_CPU_THREADS': '$allocatedCpus',
}
profile = _require_config(environment)[4]
assert (profile.vcpus, profile.memory_mib, profile.threads, profile.max_video_bytes) == ($allocatedCpus, $($memoryGiB * 1024), $allocatedCpus, $maxVideoBytes)
coaching = _enrich_coaching(Path('/output'), MAX_COACHING_SECONDS)
assert coaching['state'] == 'generated', 'Real Qwen coaching did not pass validation'
payload = _report_payload(Path('/output'), job, tier='$reportTier', compute_mode='$computeMode', coaching=coaching)
print('Qwen coaching verified.')
report = json.loads(payload)
assert report['tier'] == '$reportTier' and report['compute_mode'] == '$computeMode'
print('Validated worker JSON bytes:', len(payload))
"@
docker run --rm --network none --platform linux/amd64 "--cpus=$allocatedCpus" "--memory=$($memoryGiB)g" `
    --mount $outputMount --entrypoint python $ImageTag -c $validateCode
$validationExit = $LASTEXITCODE
$watch.Stop()
if ($validationExit -ne 0) {
    throw 'Real Qwen coaching or report validation failed. Do not publish the image.'
}

$metrics = Get-Content -LiteralPath $metricsPath -Raw | ConvertFrom-Json
$preparedSampleHash = '05f0e673576a0ceb1f37eb83ca4a31ab9a0645f3535dc8432f0b56cb4a74186b'
if ($sample.Length -eq 7773815 -and (Get-FileHash -LiteralPath $sample.FullName -Algorithm SHA256).Hash.ToLowerInvariant() -eq $preparedSampleHash) {
    $processing = $metrics.sync.sample_processing
    if ($null -eq $processing -or $processing.version -ne 1 -or
        $processing.source_sha256 -ne $preparedSampleHash -or
        $processing.report_scope_seconds -ne 20 -or
        $processing.reuse_eligible_prefix_seconds -ne 19 -or
        $processing.always_fresh_tail_seconds -ne 1 -or
        $processing.reused_prefix_detector_calls -ne 194 -or
        $processing.fresh_detector_calls -ne 11 -or
        $processing.observed_fresh_tail_sampled_frames -ne 10 -or
        $processing.full_clip_measurements_recomputed -ne $true) {
        throw 'The prepared-sample benchmark did not verify a 19-second prefix and a fresh final one second. Do not publish this image.'
    }
    Write-Host 'Prepared sample 19-second prefix reuse and fresh final one second verified.'
    if ($Tier -eq 'free') {
        if ($processing.indexed_prefix_frames -ne 190 -or
            $processing.presentation_video_reused -ne $true -or
            $processing.presentation_snapshots_reused -ne $true -or
            $processing.presentation_charts_reused -lt 1) {
            throw 'The fast sample did not verify indexed prefix and matching presentation assets. Do not publish this image.'
        }
        Write-Host 'Fast sample indexed prefix and verified presentation assets confirmed.'
    }
}
$usableStrokeCount = 0
foreach ($rower in $metrics.rowers) {
    if ($null -ne $rower.strokes) {
        $usableStrokeCount += @($rower.strokes).Count
    }
}
if ($usableStrokeCount -le 0) {
    throw 'The real clip produced no usable strokes. Try a clear, permission-cleared rowing clip.'
}

Write-Host 'CPU container benchmark PASSED.'
Write-Host "Profile: $Tier ($allocatedCpus vCPUs, $memoryGiB GiB, $allocatedCpus inference threads)"
Write-Host "Elapsed seconds: $([math]::Round($watch.Elapsed.TotalSeconds, 1))"
Write-Host "Usable strokes: $usableStrokeCount"
Write-Host "Image tag: $ImageTag"
Write-Host "Reports: $reportDir"
Write-Host 'No AWS resources were created or charged by this script.'
