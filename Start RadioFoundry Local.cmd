@echo off
setlocal
cd /d "%~dp0"
where python >nul 2>nul
if not errorlevel 1 goto run_python
where py >nul 2>nul
if not errorlevel 1 goto run_py
echo Python 3 is required to start RadioFoundry Local.
echo Install Python from https://www.python.org/downloads/windows/ and try again.
pause
exit /b 1

:run_python
python -B launch.py
goto finished

:run_py
py -3 -B launch.py

:finished
if errorlevel 1 pause
