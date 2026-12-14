@echo off
setlocal
cd /d "%~dp0"
set "PYW=pyw"
where pyw >nul 2>nul || set "PYW=pythonw"
start "" %PYW% main.py
