param(
  [switch]$Build,
  [switch]$NoBrowser
)

$ErrorActionPreference = 'Stop'
$ProjectRoot = (Get-Item -LiteralPath $PSScriptRoot).FullName
Set-Location -LiteralPath $ProjectRoot

function Test-PythonRuntime {
  param([Parameter(Mandatory = $true)][string]$Executable)

  try {
    & $Executable -c 'import fastapi, uvicorn, dotenv, httpx, sqlmodel, apscheduler, ddgs' *> $null
    return $LASTEXITCODE -eq 0
  } catch {
    return $false
  }
}

function Ensure-Python {
  $projectPython = Join-Path $ProjectRoot '.venv\Scripts\python.exe'
  if ((Test-Path -LiteralPath $projectPython -PathType Leaf) -and (Test-PythonRuntime $projectPython)) {
    return $projectPython
  }

  $bundleVenv = Join-Path $ProjectRoot '.bundle-venv'
  $bundlePython = Join-Path $bundleVenv 'Scripts\python.exe'
  if ((Test-Path -LiteralPath $bundlePython -PathType Leaf) -and (Test-PythonRuntime $bundlePython)) {
    return $bundlePython
  }

  $systemPython = Get-Command python.exe -ErrorAction SilentlyContinue
  $usePyLauncher = $false
  if (-not $systemPython) {
    $systemPython = Get-Command py.exe -ErrorAction SilentlyContinue
    $usePyLauncher = $true
  }
  if (-not $systemPython) {
    throw 'Python 3 was not found. Install Python 3.12+ and add it to PATH, then run START.bat again.'
  }

  if (-not (Test-Path -LiteralPath $bundleVenv -PathType Container)) {
    Write-Host 'Creating the project Python environment .bundle-venv ...' -ForegroundColor Cyan
    if ($usePyLauncher) {
      & $systemPython.Source -3 -m venv $bundleVenv
    } else {
      & $systemPython.Source -m venv $bundleVenv
    }
    if ($LASTEXITCODE -ne 0) { throw "Could not create the Python environment. Exit code: $LASTEXITCODE" }
  }

  if (-not (Test-PythonRuntime $bundlePython)) {
    Write-Host 'Installing backend dependencies (first launch only) ...' -ForegroundColor Cyan
    & $bundlePython -m pip install --disable-pip-version-check --no-input -r (Join-Path $ProjectRoot 'server\requirements.txt')
    if ($LASTEXITCODE -ne 0) { throw "Backend dependency installation failed. Exit code: $LASTEXITCODE" }
  }

  if (-not (Test-PythonRuntime $bundlePython)) {
    throw 'Backend dependencies are still unavailable after installation. Check Python and pip network settings.'
  }
  return $bundlePython
}

function Ensure-FrontendBuild {
  $index = Join-Path $ProjectRoot 'dist\index.html'
  if ((-not $Build) -and (Test-Path -LiteralPath $index -PathType Leaf)) {
    return
  }

  $npm = Get-Command npm.cmd -ErrorAction SilentlyContinue
  if (-not $npm) { $npm = Get-Command npm -ErrorAction SilentlyContinue }
  if (-not $npm) {
    throw 'Node.js/npm was not found. It is only needed when dist is missing or -Build is used.'
  }

  $nodeModules = Join-Path $ProjectRoot 'node_modules'
  if (-not (Test-Path -LiteralPath $nodeModules -PathType Container)) {
    Write-Host 'Installing frontend dependencies ...' -ForegroundColor Cyan
    & $npm.Source ci --no-audit --no-fund
    if ($LASTEXITCODE -ne 0) { throw "Frontend dependency installation failed. Exit code: $LASTEXITCODE" }
  }

  Write-Host 'Building frontend production files ...' -ForegroundColor Cyan
  & $npm.Source run build
  if ($LASTEXITCODE -ne 0) { throw "Frontend build failed. Exit code: $LASTEXITCODE" }
}

$envFile = Join-Path $ProjectRoot '.env'
if (-not (Test-Path -LiteralPath $envFile -PathType Leaf)) {
  Copy-Item -LiteralPath (Join-Path $ProjectRoot '.env.bundle.example') -Destination $envFile
  Write-Host 'Created local .env without secrets.' -ForegroundColor DarkCyan
}

Ensure-FrontendBuild
$Python = Ensure-Python

$env:LOCAL_SERVE_FRONTEND = 'true'
if ([string]::IsNullOrWhiteSpace($env:SERVER_HOST)) { $env:SERVER_HOST = '127.0.0.1' }
if ([string]::IsNullOrWhiteSpace($env:SERVER_PORT)) { $env:SERVER_PORT = '8765' }
if ([string]::IsNullOrWhiteSpace($env:WUZIDITU_RUNTIME_DIR)) { $env:WUZIDITU_RUNTIME_DIR = Join-Path $ProjectRoot 'runtime' }

$logDirectory = Join-Path $ProjectRoot 'runtime\logs'
New-Item -ItemType Directory -Path $logDirectory -Force | Out-Null
$stdoutLog = Join-Path $logDirectory 'bundle-backend.stdout.log'
$stderrLog = Join-Path $logDirectory 'bundle-backend.stderr.log'

Write-Host "Starting backend and static frontend: http://$($env:SERVER_HOST):$($env:SERVER_PORT)/" -ForegroundColor Green
$process = Start-Process `
  -FilePath $Python `
  -ArgumentList '-m server.main' `
  -WorkingDirectory $ProjectRoot `
  -RedirectStandardOutput $stdoutLog `
  -RedirectStandardError $stderrLog `
  -WindowStyle Hidden `
  -PassThru

$healthUrl = "http://127.0.0.1:$($env:SERVER_PORT)/api/health/live"
$healthy = $false
try {
  for ($attempt = 0; $attempt -lt 60; $attempt += 1) {
    if ($process.HasExited) { break }
    try {
      $response = Invoke-WebRequest -Uri $healthUrl -Method Get -TimeoutSec 2 -UseBasicParsing
      if ($response.StatusCode -eq 200) {
        $healthy = $true
        break
      }
    } catch {
      # The backend may still be importing dependencies or opening the snapshot.
    }
    Start-Sleep -Milliseconds 500
  }

  if (-not $healthy) {
    $diagnostic = ''
    if (Test-Path -LiteralPath $stderrLog) {
      $diagnostic = (Get-Content -LiteralPath $stderrLog -Tail 12 -ErrorAction SilentlyContinue) -join [Environment]::NewLine
    }
    throw "Backend did not become ready within 30 seconds. Log: $stderrLog`n$diagnostic"
  }

  Write-Host 'Project is ready and local database snapshots are available. Press Ctrl+C to stop.' -ForegroundColor Green
  if (-not $NoBrowser) {
    Start-Process "http://127.0.0.1:$($env:SERVER_PORT)/"
  }
  Wait-Process -Id $process.Id
} finally {
  if ($process) {
    $process.Refresh()
    if (-not $process.HasExited) {
      Stop-Process -Id $process.Id -Force -ErrorAction SilentlyContinue
    }
  }
}
