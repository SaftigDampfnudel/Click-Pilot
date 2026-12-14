@echo off
setlocal
cd /d "%~dp0"
set "PY=py"
where py >nul 2>nul || set "PY=python"

echo [1/2] Baue ClickPilot.exe ...
%PY% -m pip install -r requirements.txt "pyinstaller>=6.16"
if errorlevel 1 goto fail
%PY% -m PyInstaller --noconfirm --clean --windowed --onefile --name ClickPilot --icon assets\icon.ico --add-data "assets;assets" main.py
if errorlevel 1 goto fail

echo [2/2] Baue Installer (Inno Setup) ...
set "ISCC="
for %%P in ("%LOCALAPPDATA%\Programs\Inno Setup 6\ISCC.exe" "%ProgramFiles(x86)%\Inno Setup 6\ISCC.exe" "%ProgramFiles%\Inno Setup 6\ISCC.exe") do (
  if exist %%P set "ISCC=%%~P"
)
if not defined ISCC (
  echo.
  echo Inno Setup wurde nicht gefunden. Installiere es einmalig mit:
  echo     winget install JRSoftware.InnoSetup
  echo oder von https://jrsoftware.org/isdl.php  und starte dieses Skript danach erneut.
  echo ^(Die fertige ClickPilot.exe liegt schon in desktop\dist\^)
  pause
  exit /b 1
)
"%ISCC%" installer\ClickPilot.iss
if errorlevel 1 goto fail
echo.
echo Fertig: desktop\dist\ClickPilot-Setup.exe  ^<-- diese Datei weitergeben / hochladen
pause
exit /b 0
:fail
echo.
echo Build fehlgeschlagen. Siehe Meldungen oben.
pause
exit /b 1
