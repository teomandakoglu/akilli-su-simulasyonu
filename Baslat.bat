@echo off
rem Double-click to start the simulation. Installs what is needed on the first start.
cd /d "%~dp0"
if exist .venv\ready.txt goto start
echo First start: installing packages, this needs the internet...
py -3 -m venv .venv
if errorlevel 1 python -m venv .venv
if errorlevel 1 goto failed
.venv\Scripts\python.exe -m pip install -q -r sunucu\requirements.txt
if errorlevel 1 goto failed
echo ok> .venv\ready.txt
:start
.venv\Scripts\python.exe demo.py
pause
exit /b
:failed
echo Python 3.10 or newer is needed: https://www.python.org/downloads/
pause
