@echo off
setlocal
cd /d "%~dp0"
set "PY=py"
where py >nul 2>nul || set "PY=python"
%PY% -m pip install -r requirements.txt "pyinstaller>=6.16"
if errorlevel 1 goto fail
%PY% -m PyInstaller --noconfirm --clean --windowed --onefile --name ClickPilot --icon assets\icon.ico --add-data "assets;assets" main.py
if errorlevel 1 goto fail
echo.
echo Fertig: desktop\dist\ClickPilot.exe
pause
exit /b 0
:fail
echo.
echo Build fehlgeschlagen. Siehe Meldungen oben.
pause
exit /b 1
