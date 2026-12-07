@echo off
REM Start Orchard and open it in the browser
cd /d "%~dp0"
python -m orchard %*
if errorlevel 1 pause
