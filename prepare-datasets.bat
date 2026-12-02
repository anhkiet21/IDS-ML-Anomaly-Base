@echo off
setlocal
cd /d "%~dp0"
if errorlevel 1 exit /b 1
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0scripts\setup-ml.ps1"
if errorlevel 1 (
    pause
    exit /b 1
)
"%~dp0.venv\Scripts\python.exe" -X utf8 -u "%~dp0scripts\run_controlled_notebooks.py" prepare
set "DATA_EXIT_CODE=%ERRORLEVEL%"
if "%DATA_EXIT_CODE%"=="0" (
    echo Fresh baseline preparation completed. Active run: outputs\active_baseline.json
    echo Notebook: notebooks\01_data_preparation.ipynb
) else (
    echo Preparation failed. Check notebook 01 and the current outputs\baseline_runs\baseline_XX\notebook_run.json.
)
pause
exit /b %DATA_EXIT_CODE%
