# Watchdog: run the pump.fun smart-money-copy bot 24/7, auto-restarting on crash.
# Clears stale lock files and orphaned multiprocessing children before each start,
# so a hard crash never leaves the positions file locked. Logs to logs/watchdog.log.
#
# Usage (foreground):  powershell -ExecutionPolicy Bypass -File tools\run_bot_forever.ps1

$ErrorActionPreference = "Continue"
# LIVE mode: real funds move. Set to "1" to go back to paper trading.
$env:PUMPBOT_DRY_RUN = "0"
$Repo = Split-Path -Parent $PSScriptRoot
Set-Location -LiteralPath $Repo

# Prefer the project venv's interpreter: it carries the pinned deps
# (base58, solders, solana, ...). A bare "python" on PATH may be a system
# install without them, which fails at import before any log is written.
$VenvPython = Join-Path $Repo ".venv\Scripts\python.exe"
$Python = if (Test-Path -LiteralPath $VenvPython) { $VenvPython } else { "python" }

$LogDir = Join-Path $Repo "logs"
if (-not (Test-Path -LiteralPath $LogDir)) { New-Item -ItemType Directory -Path $LogDir | Out-Null }
$Log = Join-Path $LogDir "watchdog.log"

function Write-Log([string]$msg) {
    $line = "$(Get-Date -Format 'yyyy-MM-dd HH:mm:ss') - $msg"
    Add-Content -LiteralPath $Log -Value $line -Encoding UTF8
    Write-Host $line
}

function Clear-Locks {
    Get-CimInstance Win32_Process -Filter "Name='python.exe'" -ErrorAction SilentlyContinue |
        Where-Object { $_.CommandLine -like '*bot_runner.py*' -or $_.CommandLine -like '*multiprocessing-fork*' } |
        ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }
    Start-Sleep -Seconds 2
    Get-ChildItem -Path (Join-Path $Repo "positions") -Filter *.lock -ErrorAction SilentlyContinue |
        Remove-Item -Force -ErrorAction SilentlyContinue
}

Write-Log "Watchdog starting (repo=$Repo)"
$attempt = 0
while ($true) {
    $attempt++
    Clear-Locks
    Write-Log "Starting bot (attempt $attempt)"
    $p = Start-Process -FilePath $Python -ArgumentList "src/bot_runner.py" -WorkingDirectory $Repo -PassThru -NoNewWindow
    Write-Log "Bot pid=$($p.Id)"
    while (-not $p.HasExited) { Start-Sleep -Seconds 5 }
    Write-Log "Bot exited code=$($p.ExitCode); restarting in 10s"
    Start-Sleep -Seconds 10
}
