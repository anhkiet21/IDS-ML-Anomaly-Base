@echo off
setlocal
cd /d "%~dp0"
if errorlevel 1 exit /b 1
set "ML_PYTHON=%~dp0.venv\Scripts\python.exe"
set "ML_NOTEBOOK=%~dp0notebooks\01_data_preparation.ipynb"
if "%~1"=="02" set "ML_NOTEBOOK=%~dp0notebooks\02a_if_model_development.ipynb"
if "%~1"=="02a" set "ML_NOTEBOOK=%~dp0notebooks\02a_if_model_development.ipynb"
if "%~1"=="02b" set "ML_NOTEBOOK=%~dp0notebooks\02b_ae_architecture_search.ipynb"
if "%~1"=="03" set "ML_NOTEBOOK=%~dp0notebooks\03_test_evaluation.ipynb"
if "%~1"=="04" set "ML_NOTEBOOK=%~dp0notebooks\04_result_analysis.ipynb"
if not exist "%ML_NOTEBOOK%" (
    echo Notebook not found: "%ML_NOTEBOOK%"
    pause
    exit /b 1
)
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0scripts\setup-ml.ps1"
if errorlevel 1 (
    pause
    exit /b 1
)
echo Opening the notebook in JupyterLab. Keep this window open.
echo Press Ctrl+C in this window to stop JupyterLab.
"%ML_PYTHON%" -m jupyterlab --ServerApp.root_dir="%CD%" "%ML_NOTEBOOK%"
set "NOTEBOOK_EXIT_CODE=%ERRORLEVEL%"
if not "%NOTEBOOK_EXIT_CODE%"=="0" pause
exit /b %NOTEBOOK_EXIT_CODE%
