@echo off
setlocal
cd /d "%~dp0"
chcp 65001 >nul
set PYTHONUTF8=1
title PUMP.FUN Smart Money Copy - Live
python stream.py %*
echo.
pause
