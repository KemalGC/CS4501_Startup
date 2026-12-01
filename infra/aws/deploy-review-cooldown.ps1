# Run after a retained older Premium rollout, which also replaces API code.
param(
    [ValidateSet('Check', 'Deploy')]
    [string]$Mode = 'Check',
    [Parameter(Mandatory = $true)]
    [ValidatePattern('^[0-9]{12}$')]
    [string]$ExpectedAccountId,
    [string]$AwsProfile = 'strokesense-admin',
    [string]$PackagePath = '',
    [string]$PythonCommand = 'python'
)

$ErrorActionPreference = 'Stop'
if ([string]::IsNullOrWhiteSpace($PackagePath)) {
    $PackagePath = Join-Path $PSScriptRoot 'dist/strokesense-api-lambda.zip'
}
$helper = Join-Path $PSScriptRoot 'deploy_review_cooldown.py'
$arguments = @(
    $helper, '--mode', $Mode, '--expected-account-id', $ExpectedAccountId,
    '--profile', $AwsProfile, '--package', $PackagePath
)
& $PythonCommand @arguments
if ($LASTEXITCODE -ne 0) {
    throw 'Weekly reviews did not finish. Keep the package and rerun Check before retrying; the message above identifies the stopped step.'
}
