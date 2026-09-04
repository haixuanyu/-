$ErrorActionPreference = 'Stop'

$projectRoot = Split-Path -Parent $PSScriptRoot
$python = Join-Path $projectRoot '.venv\Scripts\python.exe'
$report = Join-Path $projectRoot 'output\backfill_report.json'

if (-not (Test-Path -LiteralPath $python)) {
    throw "未找到项目 Python 环境：$python"
}

New-Item -ItemType Directory -Path (Split-Path -Parent $report) -Force | Out-Null
Push-Location $projectRoot
try {
    & $python -m server.backfill_dashboard_data `
        --mode incremental `
        --refresh-stale `
        --from-year 2020 `
        --report $report
    exit $LASTEXITCODE
}
finally {
    Pop-Location
}
