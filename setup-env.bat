@echo off
setlocal
cd /d "%~dp0"
if errorlevel 1 exit /b 1
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0scripts\setup-ml.ps1" %*
set "SETUP_EXIT_CODE=%ERRORLEVEL%"
if not "%SETUP_EXIT_CODE%"=="0" (
    echo Environment setup failed. Read the message above.
    pause
)
exit /b %SETUP_EXIT_CODE%
