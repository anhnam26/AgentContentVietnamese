@echo off
cd /d "%~dp0"
"C:\Users\anhna\AppData\Local\Microsoft\WindowsApps\python3.13.exe" -B -X utf8 -m unittest discover -s tests -p "test_*.py" -v
if errorlevel 1 exit /b 1
"C:\Users\anhna\AppData\Local\Microsoft\WindowsApps\python3.13.exe" -B -X utf8 -m unittest discover -s scripts -p "test_*.py"
pause
