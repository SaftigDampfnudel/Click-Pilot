@echo off
rem Startet ClickPilot MIT Konsolenfenster, damit Fehlermeldungen sichtbar sind.
setlocal
cd /d "%~dp0"
set "PY=py"
where py >nul 2>nul || set "PY=python"
%PY% main.py
pause
