@echo off
setlocal
cd /d "%~dp0"
if exist "NCU-LibSeat.exe" (
  start "" "NCU-LibSeat.exe"
  exit /b 0
)
where py >nul 2>nul
if errorlevel 1 (
  python -I server.py
) else (
  py -I server.py
)
if errorlevel 1 pause
