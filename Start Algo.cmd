@echo off
setlocal
cd /d "%~dp0"
title Trend Magic Live Algo
echo.
echo Starting Trend Magic Live Algo...
echo Do NOT close this window while trading - closing it can stop the engine.
echo.
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0scripts\start-local.ps1"
set EXITCODE=%ERRORLEVEL%
echo.
if %EXITCODE% NEQ 0 (
  echo Launcher exited with error code %EXITCODE%.
) else (
  echo Launcher finished.
)
echo.
pause
endlocal
exit /b %EXITCODE%
