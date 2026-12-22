@echo off
cd /d "%~dp0"
set PY=python
where py >nul 2>nul && set PY=py -3
%PY% --version >nul 2>nul || (
  echo Instala Python 3.10 o superior desde https://www.python.org/downloads/ y vuelve a intentarlo.
  pause
  exit /b 1
)
%PY% start.py
if errorlevel 1 pause
