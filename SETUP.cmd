@echo off
setlocal EnableExtensions DisableDelayedExpansion
cd /d "%~dp0"
rem Cai dat mot lan: Python, moi truong .venv, thu vien, Ollama va model. Chay lai bao nhieu lan cung duoc.
if not exist "requirements.txt" goto not_extracted

echo [1/4] Tim Python 3.11 tro len...
call :find_python
if defined PY goto have_python
echo Chua co Python phu hop.
where winget >nul 2>nul
if errorlevel 1 goto no_python
choice /c YN /m "Cai Python 3.13 bang winget"
if errorlevel 2 goto no_python
winget install -e --id Python.Python.3.13 --scope user
call :find_python
if not defined PY goto no_python

:have_python
echo       %PY%
echo [2/4] Cai thu vien vao thu muc .venv, can Internet...
if exist ".venv\agentcontent-ready" del ".venv\agentcontent-ready"
rem .venv chep tu may khac khong chay duoc: tao lai
if exist ".venv" ".venv\Scripts\python.exe" -c "import sys" >nul 2>nul || call %PY% -m venv --clear .venv
if not exist ".venv\Scripts\python.exe" call %PY% -m venv .venv
if not exist ".venv\Scripts\python.exe" goto failed
".venv\Scripts\python.exe" -m pip install --disable-pip-version-check -q -r requirements.txt
if errorlevel 1 goto failed

echo [3/4] Tu kiem tra chuong trinh...
".venv\Scripts\python.exe" -B -X utf8 -m unittest discover -b -s tests -t .
if errorlevel 1 goto failed
echo ok> ".venv\agentcontent-ready"

echo [4/4] Chuan bi Ollama va model, lan dau tai khoang 2.5 GB...
set "PATH=%PATH%;%LOCALAPPDATA%\Programs\Ollama"
where ollama >nul 2>nul
if not errorlevel 1 goto have_ollama
echo Chua co Ollama.
where winget >nul 2>nul
if errorlevel 1 goto no_model
choice /c YN /m "Cai Ollama bang winget"
if errorlevel 2 goto no_model
winget install -e --id Ollama.Ollama
where ollama >nul 2>nul
if errorlevel 1 goto no_model

:have_ollama
".venv\Scripts\python.exe" -B -X utf8 -c "from agentcontent.config import load_agent_config; from agentcontent.llm import create_model; create_model(load_agent_config().model).ensure_ready()"
if errorlevel 1 goto no_model
echo.
echo CAI DAT XONG. Mo UI.cmd de dung.
goto done

:no_model
echo.
echo Da cai xong chuong trinh, nhung CHUA co model nen agent chua chay duoc.
echo Van mo UI.cmd de xem cac ket qua mau duoc. De chay agent: cai Ollama tu
echo https://ollama.com/download roi chay lai SETUP.cmd.
goto done

:done
if /i not "%~1"=="--no-pause" pause
exit /b 0

:not_extracted
echo Hay giai nen toan bo file zip truoc, roi chay SETUP.cmd trong thu muc da giai nen.
goto stop

:no_python
echo Hay cai Python 3.11 tro len tu https://www.python.org/downloads/ roi chay lai SETUP.cmd.
goto stop

:failed
echo.
echo CAI DAT LOI. Xem thong bao o tren, kiem tra Internet roi chay lai SETUP.cmd.

:stop
if /i not "%~1"=="--no-pause" pause
exit /b 1

:find_python
set "PY="
for %%C in ("py -3.13" "py -3.12" "py -3.11" "python" "py -3") do if not defined PY call :try_python %%~C
if not defined PY for %%V in (313 312 311) do if not defined PY if exist "%LOCALAPPDATA%\Programs\Python\Python%%V\python.exe" set PY="%LOCALAPPDATA%\Programs\Python\Python%%V\python.exe"
exit /b 0

:try_python
rem call: python co the la file .bat, vi du pyenv-win
call %* -c "import sys, venv; sys.exit(sys.version_info < (3, 11))" >nul 2>nul
if not errorlevel 1 set "PY=%*"
exit /b 0
