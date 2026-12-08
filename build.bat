@echo off
setlocal
cd /d "%~dp0"

if not exist ".venv\Scripts\python.exe" (
    echo Virtual environment not found. Run setup.bat first.
    pause
    exit /b 1
)

powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0build.ps1" %*
set "code=%ERRORLEVEL%"
echo.
if not "%code%"=="0" (
    echo Build failed with code %code%.
    pause
    exit /b %code%
)
pause
exit /b 0
