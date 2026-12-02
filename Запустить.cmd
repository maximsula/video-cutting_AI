@echo off
setlocal
cd /d "%~dp0"
if not exist ".runtime\venv\Scripts\pythonw.exe" (
  echo Run setup.ps1 first to install the local runtime.
  pause
  exit /b 1
)
start "" ".runtime\venv\Scripts\pythonw.exe" "%~dp0app.py" %*
