# Deploy only the existing API/reconciler code and the API weekly-allowance gate.
# Default mode checks the prepared ZIP and live configuration without changes.
param(
    [ValidateSet('Check', 'Deploy', 'DisableWeekly', 'Diagnose')]
    [string]$Mode = 'Check',
    [ValidatePattern('^[0-9]{12}$')]
    [string]$ExpectedAccountId = '851226124502',
    [string]$AwsProfile = 'strokesense-admin',
    [string]$PackagePath = '',
    [string]$PythonCommand = 'python'
)

$ErrorActionPreference = 'Stop'
if ([string]::IsNullOrWhiteSpace($PackagePath)) {
    $PackagePath = Join-Path $PSScriptRoot 'dist/strokesense-api-lambda.zip'
}
$helper = Join-Path $PSScriptRoot 'deploy_weekly_allowance.py'
$arguments = @(
    $helper, '--mode', $Mode, '--expected-account-id', $ExpectedAccountId,
    '--profile', $AwsProfile, '--package', $PackagePath
)
& $PythonCommand @arguments
if ($LASTEXITCODE -ne 0) {
    if ($Mode -eq 'Diagnose') {
        throw 'Weekly allowance diagnostics could not complete. Follow the specific message above; no deployment was requested.'
    }
    throw 'Weekly allowance deployment did not complete. Follow the specific message above; keep the updated API and reconciler code.'
}
