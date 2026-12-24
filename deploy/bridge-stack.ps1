<#
.SYNOPSIS
  Keep the MT5 terminal and the local ORQEVA MT5 bridge alive on this VPS.

.DESCRIPTION
  The backend and the bridge run on the SAME machine, so the bridge is reached
  at http://127.0.0.1:8100 - no Cloudflare tunnel and no Railway sync needed.
  This watchdog:
    * starts MT5 / the uvicorn bridge when they are missing,
    * restarts the bridge if its health check fails,
    * writes heartbeat logs under logs/.

  Run it from a Scheduled Task at logon (see install-bridge-task.ps1).
#>
[CmdletBinding()]
param(
    [string]$RepoRoot = "",
    [int]$CheckSeconds = 30,
    [int]$HeartbeatSeconds = 600,
    [switch]$Once
)

$ErrorActionPreference = "Continue"
if (-not $RepoRoot) {
    $base = if ($PSScriptRoot) { $PSScriptRoot } else { Split-Path -Parent $MyInvocation.MyCommand.Path }
    $RepoRoot = (Resolve-Path (Join-Path $base "..")).Path
}
$logs = Join-Path $RepoRoot "logs"
New-Item -ItemType Directory -Force -Path $logs | Out-Null
$watchLog = Join-Path $logs "bridge-watchdog.log"
$statePath = Join-Path $logs "bridge-stack.json"
$mt5Path = "C:\Program Files\MetaTrader 5\terminal64.exe"

$mutex = New-Object System.Threading.Mutex($false, "Global\ORQEVA-Bridge-Stack")
if (-not $mutex.WaitOne(0)) {
    Write-Host "another bridge watchdog is already running"
    exit 0
}

$script:lastHeartbeat = [datetime]::MinValue

function Log([string]$message) {
    $line = "$(Get-Date -Format o) $message"
    Write-Host $line
    Add-Content -Path $watchLog -Value $line -Encoding UTF8
}

function Write-Heartbeat([string]$status) {
    if (((Get-Date) - $script:lastHeartbeat).TotalSeconds -lt $HeartbeatSeconds) { return }
    $script:lastHeartbeat = Get-Date
    @{ status = $status; at = (Get-Date).ToString("o") } | ConvertTo-Json | Set-Content $statePath
    Log "heartbeat $status"
}

function Test-Bridge {
    try {
        $r = Invoke-RestMethod -Uri "http://127.0.0.1:8100/health" -TimeoutSec 10
        return [bool]($r.status -eq "ok")
    } catch {
        return $false
    }
}

function Start-Mt5 {
    if (Get-Process terminal64 -ErrorAction SilentlyContinue) { return }
    if (-not (Test-Path $mt5Path)) { Log "MT5 not installed at $mt5Path"; return }
    # Launch with a startup config so Algo Trading is ON on every start:
    # without /config, MT5 restarts with trade_allowed=false and the broker
    # rejects every order with [10027] "AutoTrading disabled by client".
    $startupIni = Join-Path $RepoRoot "deploy\mt5-startup.ini"
    if (-not (Test-Path $startupIni)) {
        Set-Content -Path $startupIni -Value "[Experts]`r`nEnabled=1`r`nAccount=1`r`nProfile=1`r`n" -Encoding ASCII
    }
    Log "starting MT5 terminal (algo trading via startup config)"
    Start-Process -FilePath $mt5Path -ArgumentList "/config:`"$startupIni`"" | Out-Null
    Start-Sleep -Seconds 10
}

function Start-Bridge {
    if (Test-Bridge) { return $true }
    $stale = Get-CimInstance Win32_Process -Filter "Name='python.exe'" |
        Where-Object { $_.CommandLine -match 'bridge\.mt5_bridge' }
    foreach ($p in $stale) {
        Log "stopping unresponsive bridge process $($p.ProcessId)"
        Stop-Process -Id $p.ProcessId -Force -ErrorAction SilentlyContinue
    }
    Log "starting bridge"
    Start-Process -FilePath "cmd.exe" `
        -ArgumentList "/c", "`"$RepoRoot\bridge\run_bridge.bat`"" `
        -WorkingDirectory $RepoRoot -WindowStyle Hidden `
        -RedirectStandardOutput (Join-Path $logs "bridge.out.log") `
        -RedirectStandardError (Join-Path $logs "bridge.err.log") | Out-Null
    for ($i = 0; $i -lt 30; $i++) {
        Start-Sleep -Seconds 1
        if (Test-Bridge) { Log "bridge healthy"; return $true }
    }
    Log "bridge did not become healthy"
    return $false
}

try {
    Log "watchdog starting (repo=$RepoRoot)"
    Start-Mt5
    $bridgeOk = Start-Bridge
    Write-Heartbeat "bridge=$bridgeOk"

    if ($Once) { Log "single pass complete"; exit 0 }

    # A MT5 login can block the bridge for up to ~30s; only restart it after
    # several consecutive failed health checks so a slow login is not killed.
    $failures = 0
    while ($true) {
        Start-Sleep -Seconds $CheckSeconds
        $bridgeOk = Test-Bridge
        if (-not $bridgeOk) {
            $failures++
            Log "bridge health check failed ($failures/3)"
            if ($failures -ge 3) {
                Start-Mt5
                $bridgeOk = Start-Bridge
                $failures = 0
            }
        } else {
            $failures = 0
        }
        Write-Heartbeat "bridge=$bridgeOk"
    }
} finally {
    $mutex.ReleaseMutex()
    $mutex.Dispose()
}
