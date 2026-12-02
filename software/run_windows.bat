@echo off
rem DIHM GUI (Windows, double-click). Copy the whole software folder anywhere.
rem First run creates .venv in this folder and downloads packages (needs internet).
setlocal
cd /d "%~dp0"
set "CHECK=import sys, tkinter; sys.exit(0 if sys.version_info >= (3, 10) else 1)"

if exist ".venv\Scripts\python.exe" (
  ".venv\Scripts\python.exe" -c "%CHECK%" >nul 2>&1 && goto venv_ok
)
set "PY="
py -3 -c "%CHECK%" >nul 2>&1
if not errorlevel 1 set "PY=py -3"
if not defined PY (
  python -c "%CHECK%" >nul 2>&1
  if not errorlevel 1 set "PY=python"
)
if not defined PY (
  echo Python 3.10 or newer with tkinter was not found.
  echo Install Python from https://www.python.org/downloads/windows/
  echo and keep "tcl/tk and IDLE" checked in the installer options.
  pause
  exit /b 1
)
echo Creating virtual environment .venv with: %PY%
if exist ".venv" rmdir /s /q ".venv"
%PY% -m venv .venv
if errorlevel 1 goto fail

:venv_ok
fc /b requirements.txt ".venv\installed.txt" >nul 2>&1
if errorlevel 1 (
  echo Installing packages - first run only, this can take a few minutes...
  ".venv\Scripts\python.exe" -m pip install --disable-pip-version-check -q -r requirements.txt
  if errorlevel 1 goto fail
  copy /y requirements.txt ".venv\installed.txt" >nul
)

if defined DIHM_SETUP_ONLY (
  echo Setup OK
  exit /b 0
)
echo Starting the GUI. Keep this window open while the GUI is running.
".venv\Scripts\python.exe" dihm_gui.py
if errorlevel 1 pause
exit /b 0

:fail
echo Setup failed. Check the messages above (internet connection, Python install).
pause
exit /b 1
