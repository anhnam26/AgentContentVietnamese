@echo off
setlocal
cd /d "%~dp0"
rem Tat giao dien web. Them --force de tat ca khi agent dang chay.
if not exist ".venv\Scripts\python.exe" echo Chua cai dat, hay chay UI.cmd truoc.& pause & exit /b 1
".venv\Scripts\python.exe" -B -X utf8 -m agentcontent ui --stop %*
if not errorlevel 1 exit /b 0
pause
exit /b 1
