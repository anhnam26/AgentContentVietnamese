@echo off
setlocal
cd /d "%~dp0"
rem Tat giao dien web. Them --force de tat ca khi agent dang chay.
python -B -X utf8 -m agentcontent ui --stop %*
set "UI_EXIT=%errorlevel%"
if not "%UI_EXIT%"=="0" pause
exit /b %UI_EXIT%
