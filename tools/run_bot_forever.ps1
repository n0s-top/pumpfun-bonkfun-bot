# Watchdog: run the pump.fun smart-money-copy bot 24/7, auto-restarting on crash.
# Clears stale lock files and orphaned multiprocessing children before each start,
# so a hard crash never leaves the positions file locked. Logs to logs/watchdog.log.
#
# Usage (foreground):  powershell -ExecutionPolicy Bypass -File tools\run_bot_forever.ps1

$ErrorActionPreference = "Continue"
# Paper mode: no real funds move (both universal + copy-smw bots dry-run).
$env:PUMPBOT_DRY_RUN = "1"
$Repo = Split-Path -Parent $PSScriptRoot
Set-Location -LiteralPath $Repo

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
    $p = Start-Process -FilePath "python" -ArgumentList "src/bot_runner.py" -WorkingDirectory $Repo -PassThru -WindowStyle Hidden
    Write-Log "Bot pid=$($p.Id)"
    while (-not $p.HasExited) { Start-Sleep -Seconds 5 }
    Write-Log "Bot exited code=$($p.ExitCode); restarting in 10s"
    Start-Sleep -Seconds 10
}
