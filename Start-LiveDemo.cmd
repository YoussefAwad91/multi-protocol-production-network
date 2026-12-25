@echo off
setlocal
cd /d "%~dp0"
powershell.exe -NoLogo -NoProfile -ExecutionPolicy Bypass -File "%~dp0Start-LiveDemo.ps1"
set "DEMO_EXIT=%ERRORLEVEL%"
echo.
if not "%DEMO_EXIT%"=="0" (
    echo Demo startup failed with exit code %DEMO_EXIT%.
)
pause
exit /b %DEMO_EXIT%
