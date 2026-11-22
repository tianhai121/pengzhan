param(
    [Parameter(Mandatory)][ValidateSet('test', 'prod')][string]$Environment,
    [ValidateSet('status', 'release', 'accept-test')][string]$Action = 'status',
    [ValidatePattern('^([0-9a-f]{40})?$')][string]$Commit = '',
    [ValidatePattern('^([A-Za-z0-9][A-Za-z0-9_./-]*)?$')][string]$Branch = '',
    [ValidatePattern('^([A-Za-z_][A-Za-z0-9_]*(,[A-Za-z_][A-Za-z0-9_]*)*)?$')][string]$Modules = '',
    [switch]$Apply,
    [switch]$Prompt
)
$ErrorActionPreference = 'Stop'
# PyCharm 可打开交互控制台，逐项输入发布范围；所有输入再次校验后才交给 SSH。
if ($Prompt -and $Action -eq 'release') {
    if (-not $Branch) { $Branch = Read-Host 'Branch (for example master)' }
    if (-not $Commit) { $Commit = Read-Host 'Full 40-character commit' }
    if (-not $Modules) { $Modules = Read-Host 'Modules to upgrade (comma-separated; leave empty for restart only)' }
}
if ($Commit -and $Commit -notmatch '^[0-9a-f]{40}$') { throw 'Invalid commit' }
if ($Branch -and $Branch -notmatch '^[A-Za-z0-9][A-Za-z0-9_./-]*$') { throw 'Invalid branch' }
if ($Modules -and $Modules -notmatch '^[A-Za-z_][A-Za-z0-9_]*(,[A-Za-z_][A-Za-z0-9_]*)*$') { throw 'Invalid modules' }
# 调用已通过 Git 部署的固定脚本；不上传文件、不保存密码、不自动接受主机密钥。
$remoteArgs = @('python3', "/opt/pengzhan/$Environment/deploy/manage.py", $Environment, $Action)
if ($Commit) { $remoteArgs += @('--commit', $Commit) }
if ($Branch) { $remoteArgs += @('--branch', $Branch) }
if ($Modules) { $remoteArgs += @('--modules', $Modules) }
if ($Apply) { $remoteArgs += '--apply' }
$repoRoot = Split-Path $PSScriptRoot -Parent
$projectRoot = Split-Path $repoRoot -Parent
$outputDir = Join-Path $projectRoot 'codex_outs\deployments'
New-Item -ItemType Directory -Force $outputDir | Out-Null
$logPath = Join-Path $outputDir ((Get-Date -Format 'yyyyMMdd-HHmmss') + "-$Environment-$Action.log")
& ssh -o BatchMode=yes -o StrictHostKeyChecking=yes -o ConnectTimeout=10 root@122.8.133.105 ($remoteArgs -join ' ') 2>&1 |
    Tee-Object -FilePath $logPath
if ($LASTEXITCODE -ne 0) { throw "Deployment command failed. Log: $logPath" }
