@echo off
setlocal
cd /d "%~dp0"
rem Bat giao dien web local: http://127.0.0.1:8765 (tat: nut Tat tren trang, UI_STOP.cmd hoac Ctrl+C)
python -B -X utf8 -m agentcontent ui %*
set "UI_EXIT=%errorlevel%"
if not "%UI_EXIT%"=="0" pause
exit /b %UI_EXIT%
