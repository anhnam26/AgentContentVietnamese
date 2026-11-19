@echo off
setlocal
cd /d "%~dp0"
"C:\Users\anhna\AppData\Local\Microsoft\WindowsApps\python3.13.exe" -u -B -X utf8 scripts/distill_newsroom.py %*
set "DISTILL_EXIT=%errorlevel%"
if "%DISTILL_EXIT%"=="1" pause
exit /b %DISTILL_EXIT%
