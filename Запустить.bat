@echo off
cd /d "%~dp0"
where pythonw >nul 2>nul
if not errorlevel 1 goto gui
where python >nul 2>nul
if not errorlevel 1 goto console
echo.
echo Python 3.10+ not found. Install it from python.org
echo and enable "Add python.exe to PATH" during setup.
echo.
pause
goto :eof

:gui
start "" pythonw "%~dp0yt_helper.py"
goto :eof

:console
python "%~dp0yt_helper.py"
if errorlevel 1 pause
goto :eof
