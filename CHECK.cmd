@echo off
cd /d "%~dp0"
"C:\Users\anhna\AppData\Local\Microsoft\WindowsApps\python3.13.exe" -B -X utf8 -m unittest discover -s tests -t . -v
exit /b %errorlevel%
