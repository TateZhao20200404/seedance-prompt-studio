param(
  [switch]$Once,
  [int]$IntervalSeconds = 30
)
$ErrorActionPreference = 'SilentlyContinue'
$root = $PSScriptRoot
if (-not $root) { $root = Split-Path -Parent $MyInvocation.MyCommand.Path }
$logDir = Join-Path $root 'logs'
New-Item -ItemType Directory -Force -Path $logDir | Out-Null
$watchLog = Join-Path $logDir 'watchdog.log'

function Write-Log([string]$msg) {
  $line = '[{0}] {1}' -f (Get-Date -Format 'yyyy-MM-dd HH:mm:ss'), $msg
  Add-Content -Path $watchLog -Value $line -Encoding UTF8
}

function Test-Health {
  for ($i = 0; $i -lt 3; $i++) {
    try {
      $r = Invoke-WebRequest -Uri 'http://127.0.0.1:8765/api/health' -UseBasicParsing -TimeoutSec 5
      if ($r.StatusCode -eq 200) { return $true }
    } catch { }
    Start-Sleep -Seconds 2
  }
  return $false
}

function Test-Port {
  try { return [bool](Get-NetTCPConnection -LocalPort 8765 -State Listen -ErrorAction Stop) } catch { return $false }
}

function Start-App {
  $env:SPS_NO_BROWSER = '1'
  $p = Start-Process -FilePath 'python' -ArgumentList 'app.py' -WorkingDirectory $root -WindowStyle Hidden `
    -RedirectStandardOutput (Join-Path $logDir 'server.out.log') `
    -RedirectStandardError (Join-Path $logDir 'server.err.log') -PassThru
  Write-Log ('started python app.py (pid {0})' -f $p.Id)
  for ($i = 0; $i -lt 20; $i++) {
    Start-Sleep -Seconds 2
    if (Test-Health) { Write-Log 'server is healthy'; return $true }
  }
  Write-Log 'server did not become healthy within 40s'
  return $false
}

function Invoke-Check {
  if (Test-Health) { return }
  $lock = New-Object System.Threading.Mutex($false, 'Global\SPSWatchdogStart')
  try { $got = $lock.WaitOne(0) } catch { $got = $true }
  if (-not $got) { return }
  try {
    if (Test-Health) { return }
    if (Test-Port) {
      Write-Log 'port 8765 is listening but health check failed; skipping restart to avoid a duplicate instance'
      return
    }
    Write-Log 'health check failed and port 8765 is free; restarting'
    Start-App | Out-Null
  } finally {
    $lock.ReleaseMutex()
  }
}

if ($Once) { Invoke-Check; exit 0 }

$mutex = New-Object System.Threading.Mutex($false, 'Global\SeedancePromptStudioWatchdog')
if (-not $mutex.WaitOne(0)) { exit 0 }

Write-Log 'watchdog loop started'
while ($true) {
  Invoke-Check
  Start-Sleep -Seconds $IntervalSeconds
}
