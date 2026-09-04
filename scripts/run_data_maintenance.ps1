param(
  [ValidateSet('startup-check', 'daily-update', 'status', 'verify-snapshot', 'rollback-publication')]
  [string]$Mode = 'daily-update',
  [string]$RunId = '',
  [switch]$Preflight
)

$ErrorActionPreference = 'Stop'
$ProjectRoot = (Resolve-Path (Join-Path $PSScriptRoot '..')).Path
$Python = Join-Path $ProjectRoot '.venv\Scripts\python.exe'
if (-not (Test-Path -LiteralPath $Python -PathType Leaf)) {
  throw "找不到项目 Python：$Python"
}
if (-not $env:WUZIDITU_RUNTIME_DIR) {
  $env:WUZIDITU_RUNTIME_DIR = Join-Path $ProjectRoot 'runtime'
}
Set-Location $ProjectRoot

$Arguments = @('-m', 'server.data_runtime', $Mode)
if ($Mode -eq 'rollback-publication') {
  if (-not $RunId) { throw 'rollback-publication 必须提供 -RunId' }
  $Arguments += $RunId
}
if ($Mode -eq 'daily-update' -and $Preflight) {
  $Arguments += '--preflight'
}
& $Python @Arguments
exit $LASTEXITCODE
