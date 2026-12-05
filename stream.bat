@echo off
setlocal
cd /d "%~dp0"
chcp 65001 >nul
set PYTHONUTF8=1
title PUMP.FUN Smart Money Copy - Live
if exist "%~dp0.venv\Scripts\python.exe" (
    "%~dp0.venv\Scripts\python.exe" stream.py %*
) else (
    python stream.py %*
)
echo.
pause
