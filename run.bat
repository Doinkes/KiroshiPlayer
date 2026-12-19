@echo off
cd /d "%~dp0"
if exist ".venv\Scripts\pythonw.exe" (
    start "" ".venv\Scripts\pythonw.exe" -m app %*
    exit /b 0
)

where python >nul 2>nul
if errorlevel 1 (
    echo Python not found. Run setup.bat first.
    pause
    exit /b 1
)

python -c "import yandex_music, mutagen, PySide6" >nul 2>nul
if errorlevel 1 (
    echo Dependencies are not installed. Run setup.bat first.
    pause
    exit /b 1
)

start "" pythonw -m app %*
