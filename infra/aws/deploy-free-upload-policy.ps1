# Check and Verify are read-only. Deploy updates both existing Lambda packages,
# waits out earlier reconciler work, then changes only the API Free upload mode.
param(
    [ValidateSet('Check', 'Deploy', 'Verify')]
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
$helper = Join-Path $PSScriptRoot 'deploy_free_upload_policy.py'
$arguments = @(
    $helper, '--mode', $Mode, '--expected-account-id', $ExpectedAccountId,
    '--profile', $AwsProfile, '--package', $PackagePath
)
& $PythonCommand @arguments
if ($LASTEXITCODE -ne 0) {
    throw 'Free upload policy update did not complete. Follow the specific message above; keep the exact ZIP and rerun Check before retrying.'
}
