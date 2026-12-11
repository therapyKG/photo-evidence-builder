@echo off
rem Photo Evidence Builder launcher (Windows).
rem First run creates a private Python environment in .venv and installs the
rem dependencies; later runs start immediately.
setlocal
cd /d "%~dp0"

set "PY="
where py >nul 2>nul && set "PY=py -3"
if not defined PY (
  where python >nul 2>nul && set "PY=python"
)
if not defined PY (
  echo Python 3.9 or newer is required. Install it from https://www.python.org/downloads/
  echo During setup, tick "Add python.exe to PATH". Then run this file again.
  pause
  exit /b 1
)

if not exist ".venv\Scripts\python.exe" (
  echo First run: setting things up, about a minute...
  %PY% -m venv .venv || goto :fail
)
fc /b requirements.txt .venv\installed.txt >nul 2>nul
if errorlevel 1 (
  ".venv\Scripts\python.exe" -m pip install --disable-pip-version-check -q --upgrade pip
  ".venv\Scripts\python.exe" -m pip install --disable-pip-version-check -q -r requirements.txt || goto :fail
  copy /y requirements.txt .venv\installed.txt >nul
)

".venv\Scripts\python.exe" app.py %*
pause
exit /b 0

:fail
echo.
echo Setup failed. See the messages above.
pause
exit /b 1
