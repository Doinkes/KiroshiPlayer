@echo off
setlocal
cd /d "%~dp0"
echo === Kiroshi Player: installing dependencies ===
where python >nul 2>nul
if errorlevel 1 (
    echo Python 3.12 not found. Install it from python.org
    echo and enable "Add Python to PATH".
    pause
    exit /b 1
)
if not exist ".venv\Scripts\python.exe" (
    echo Creating virtual environment...
    python -m venv .venv
)
if not exist ".venv\Scripts\python.exe" (
    echo Failed to create virtual environment.
    echo Check that Python 3.12 is installed and available as "python".
    pause
    exit /b 1
)
echo Installing locked packages...
if exist "requirements.lock.txt" (
    ".venv\Scripts\python.exe" -m pip install -r requirements.lock.txt
) else (
    ".venv\Scripts\python.exe" -m pip install -r requirements-dev.txt
)
if errorlevel 1 (
    echo Failed to install dependencies.
    pause
    exit /b 1
)
".venv\Scripts\python.exe" tools\check_lock.py
if errorlevel 1 (
    echo Installed environment does not match requirements.lock.txt.
    pause
    exit /b 1
)
echo.
echo Done. Run run.bat
pause
