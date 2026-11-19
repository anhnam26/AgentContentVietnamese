@echo off
cd /d "%~dp0"
"C:\Users\anhna\AppData\Local\Microsoft\WindowsApps\python3.13.exe" -B -X utf8 scripts/distill_newsroom.py %*
if errorlevel 1 (
  echo.
  echo Distillation khong hoan tat. Xem report trong runs\newsroom\distillation.
  pause
  exit /b 1
)
echo.
echo Distillation da hoan tat.
pause
