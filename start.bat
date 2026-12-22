@echo off
setlocal enableextensions
cd /d "%~dp0"
title sea-work-window
set PYTHONUTF8=1

rem installed.txt is written last, so without it the environment is incomplete and is made again.
if not exist ".venv\installed.txt" goto :create
".venv\Scripts\python.exe" -c "" >nul 2>nul
if errorlevel 1 goto :create
fc /b requirements.txt ".venv\installed.txt" >nul 2>nul
if errorlevel 1 goto :install
goto :run

:create
call :find_python
if not defined PY (
  echo.
  echo   Python 3.11 or newer is needed.
  echo   https://www.python.org/downloads/
  echo.
  pause
  exit /b 1
)
echo [1/3] Preparing Python environment ...
%PY% -m venv --clear .venv
if errorlevel 1 goto :failed

:install
echo [2/3] Installing packages. This happens only once ...
".venv\Scripts\python.exe" -m pip install --quiet --disable-pip-version-check -r requirements.txt
if errorlevel 1 goto :failed
copy /y requirements.txt ".venv\installed.txt" >nul

:run
echo [3/3] Starting ...
".venv\Scripts\python.exe" -m seawindow run %*
if errorlevel 1 goto :failed
exit /b 0

:failed
echo.
echo   Something went wrong. The message above tells the reason.
echo.
pause
exit /b 1

:find_python
set "PY="
for %%P in ("C:\Python314\python.exe" "py -3" "python") do if not defined PY call :try_python %%~P
exit /b 0

:try_python
%* -c "import sys; sys.exit(sys.version_info < (3, 11))" >nul 2>nul
if not errorlevel 1 set "PY=%*"
exit /b 0
