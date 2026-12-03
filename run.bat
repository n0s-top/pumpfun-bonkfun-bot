@echo off
setlocal
cd /d "%~dp0"

echo Checking for an already running bot ...
powershell -NoProfile -ExecutionPolicy Bypass -Command "if (Get-CimInstance Win32_Process | Where-Object { ($_.Name -eq 'powershell.exe' -and $_.CommandLine -like '*run_bot_forever.ps1*' -and $_.ProcessId -ne $PID) -or ($_.Name -eq 'python.exe' -and $_.CommandLine -like '*bot_runner.py*') }) { exit 1 } else { exit 0 }"
if errorlevel 1 (
    echo.
    echo The bot or its watchdog is already running.
    echo Run kill.bat first if you want to restart it.
    echo.
    pause
    exit /b 1
)

echo Starting bot 24/7. Press Ctrl+C to stop.
echo Logs: logs\watchdog.log and logs\bot-smart-money-copy_*.log
if /i "%~1"=="--stream" (
    echo Opening the live dashboard in a second window ...
    start "PUMP.FUN Smart Money Copy - Live" cmd /k "chcp 65001 >nul & python ""%~dp0stream.py"""
)
echo.
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0tools\run_bot_forever.ps1"

echo.
echo Watchdog stopped.
pause
