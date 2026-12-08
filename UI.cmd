@echo off
setlocal
cd /d "%~dp0"
rem Giao dien web local: http://127.0.0.1:8765 (Ctrl+C de dung)
python -B -X utf8 -m agentcontent ui %*
set "UI_EXIT=%errorlevel%"
if not "%UI_EXIT%"=="0" pause
exit /b %UI_EXIT%
