@echo off
setlocal
cd /d "%~dp0"
rem Bat giao dien web local: http://127.0.0.1:8765 (tat: nut Tat tren trang, UI_STOP.cmd hoac Ctrl+C)
if exist ".venv\agentcontent-ready" ".venv\Scripts\python.exe" -c "import httpx" >nul 2>nul && goto start
echo Lan dau chay tren may nay: cai dat truoc.
call "%~dp0SETUP.cmd" --no-pause
if errorlevel 1 goto failed

:start
set "PATH=%PATH%;%LOCALAPPDATA%\Programs\Ollama"
".venv\Scripts\python.exe" -B -X utf8 -m agentcontent ui %*
if errorlevel 1 goto failed
exit /b 0

:failed
pause
exit /b 1
