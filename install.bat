@echo off
setlocal
cd /d "%~dp0"
set "PY=py"
where py >nul 2>nul || set "PY=python"
where %PY% >nul 2>nul
if errorlevel 1 (
  echo Python wurde nicht gefunden. Bitte Python 3.15 von https://www.python.org/downloads/ installieren
  echo und beim Setup "Add Python to PATH" aktivieren.
  pause
  exit /b 1
)
echo Installing ClickPilot dependencies...
%PY% -m pip install --upgrade pip
%PY% -m pip install -r requirements.txt
if errorlevel 1 (
  echo.
  echo Installation failed. Make sure Python 3.15 is installed and added to PATH.
  pause
  exit /b 1
)
echo.
echo Creating Desktop and Start Menu shortcuts with the ClickPilot icon...
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0create_shortcut.ps1"
echo.
echo Fertig! Starte ClickPilot ueber die Verknuepfung "ClickPilot" auf dem Desktop oder im Startmenue.
pause
