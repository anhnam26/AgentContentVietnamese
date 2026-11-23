@echo off
setlocal
cd /d "%~dp0"
"C:\Users\anhna\AppData\Local\Microsoft\WindowsApps\python3.13.exe" -B -X utf8 -m agentcontent run %*
set "RUN_EXIT=%errorlevel%"
if not "%RUN_EXIT%"=="0" pause
exit /b %RUN_EXIT%
