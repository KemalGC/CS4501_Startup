# Check is read-only. Deploy builds/benchmarks locally, then performs only the
# bounded existing-resource changes described by deploy_premium_preview.py.
param(
    [ValidateSet('Check', 'Deploy')]
    [string]$Mode = 'Check',
    [Parameter(Mandatory = $true)]
    [ValidateNotNullOrEmpty()]
    [string]$PreviewEmail,
    [ValidatePattern('^[0-9]{12}$')]
    [string]$ExpectedAccountId = '851226124502',
    [string]$AwsProfile = 'strokesense-admin',
    [string]$PythonCommand = 'python'
)

$ErrorActionPreference = 'Stop'
$powerShellExecutable = if ($PSVersionTable.PSEdition -eq 'Core') {
    Join-Path $PSHOME 'pwsh.exe'
} else {
    Join-Path $PSHOME 'powershell.exe'
}
$helper = Join-Path $PSScriptRoot 'deploy_premium_preview.py'
$arguments = @(
    $helper, '--mode', $Mode, '--preview-email', $PreviewEmail,
    '--expected-account-id', $ExpectedAccountId, '--profile', $AwsProfile,
    '--powershell-command', $powerShellExecutable
)
& $PythonCommand @arguments
if ($LASTEXITCODE -ne 0) {
    throw 'Private Premium CPU preview did not complete. Follow the specific message above; keep the prepared image and ZIP, then rerun Check.'
}
