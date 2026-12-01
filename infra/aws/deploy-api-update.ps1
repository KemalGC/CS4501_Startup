# Check is read-only. Deploy updates the existing API code and, only if missing,
# its authenticated account route. Weekly policy and all environment values stay.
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
$helper = Join-Path $PSScriptRoot 'deploy_api_update.py'
$arguments = @(
    $helper, '--mode', $Mode, '--expected-account-id', $ExpectedAccountId,
    '--profile', $AwsProfile, '--package', $PackagePath
)
& $PythonCommand @arguments
if ($LASTEXITCODE -ne 0) {
    throw 'API update did not complete. Follow the specific message above; keep the exact ZIP and rerun Check before retrying.'
}
