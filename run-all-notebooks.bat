@echo off
setlocal
cd /d "%~dp0"
if errorlevel 1 exit /b 1
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0scripts\setup-ml.ps1"
if errorlevel 1 (
    pause
    exit /b 1
)
"%~dp0.venv\Scripts\python.exe" -X utf8 -u "%~dp0scripts\run_controlled_notebooks.py" all
set "RUN_EXIT_CODE=%ERRORLEVEL%"
pause
exit /b %RUN_EXIT_CODE%
