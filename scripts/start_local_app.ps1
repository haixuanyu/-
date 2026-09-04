param(
  [switch]$Build
)

$ErrorActionPreference = 'Stop'
$ProjectRoot = (Resolve-Path (Join-Path $PSScriptRoot '..')).Path
$Python = Join-Path $ProjectRoot '.venv\Scripts\python.exe'

if (-not (Test-Path -LiteralPath $Python -PathType Leaf)) {
  throw "找不到项目 Python：$Python"
}

if ($Build) {
  Push-Location $ProjectRoot
  try {
    & npm.cmd run build
    if ($LASTEXITCODE -ne 0) { throw "前端生产构建失败，退出码 $LASTEXITCODE" }
  } finally {
    Pop-Location
  }
}

$Index = Join-Path $ProjectRoot 'dist\index.html'
if (-not (Test-Path -LiteralPath $Index -PathType Leaf)) {
  throw "找不到正式前端构建：$Index；请先执行 npm run build"
}

# The local service owns the production build only in this explicit mode. The
# nginx/container deployment keeps the variable false and remains compatible.
$env:LOCAL_SERVE_FRONTEND = 'true'
if (-not $env:WUZIDITU_RUNTIME_DIR) {
  $env:WUZIDITU_RUNTIME_DIR = Join-Path $ProjectRoot 'runtime'
}
Set-Location $ProjectRoot
& $Python -m server.main
exit $LASTEXITCODE

