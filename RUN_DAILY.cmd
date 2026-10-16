@echo off
cd /d "%~dp0"
"C:\Users\anhna\AppData\Local\Microsoft\WindowsApps\python3.13.exe" -B -X utf8 -m newsroom.lifecycle start
if errorlevel 1 exit /b 1
"C:\Users\anhna\AppData\Local\Microsoft\WindowsApps\python3.13.exe" -u -B -X utf8 scripts/newsroom_daily.py %*
pause
