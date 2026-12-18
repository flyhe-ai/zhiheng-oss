@echo off
setlocal
cd /d "%~dp0"
set "PYTHONUTF8=1"
set "PYTHONNOUSERSITE=1"
set "PYTHONPATH="
if exist ".venv\Scripts\python.exe" (
  ".venv\Scripts\python.exe" -I tools\start_demo.py %*
) else (
  where py >nul 2>&1
  if errorlevel 1 (
    python -I tools\start_demo.py %*
  ) else (
    py -3.12 -I tools\start_demo.py %*
  )
)
if errorlevel 1 (
  echo Demo failed. See README.md for prerequisites.
  pause
  exit /b 1
)
