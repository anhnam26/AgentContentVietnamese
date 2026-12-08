@echo off
cd /d "%~dp0"
python -B -X utf8 -m unittest discover -s tests -t . -v
exit /b %errorlevel%
