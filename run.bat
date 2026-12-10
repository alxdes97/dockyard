@echo off
rem Start Dockyard. Creates the virtual environment and installs requirements on first run
rem (and again whenever requirements.txt changes).
rem
rem   run.bat              start without a console window
rem   run.bat --console    keep this console open and show the log
rem   run.bat --debug      verbose logging (combine with --console to watch it)

setlocal EnableExtensions
cd /d "%~dp0"

set "VENV=.venv"
set "STAMP=%VENV%\requirements.installed"
set "CONSOLE="
set "ARGS="
:parse
if "%~1"=="" goto parsed
if /i "%~1"=="--console" (set "CONSOLE=1") else set "ARGS=%ARGS% %1"
shift
goto parse
:parsed

if exist "%VENV%\Scripts\python.exe" goto deps

echo Creating virtual environment in %VENV% ...
set "PY="
where py >nul 2>nul && py -3 -c "import sys; sys.exit(sys.version_info < (3, 11))" >nul 2>nul && set "PY=py -3"
if not defined PY (
    where python >nul 2>nul && python -c "import sys; sys.exit(sys.version_info < (3, 11))" >nul 2>nul && set "PY=python"
)
if not defined PY (
    echo Python 3.11 or newer was not found. Install it from https://www.python.org/downloads/ and try again.
    goto fail
)
%PY% -m venv "%VENV%" || goto fail

:deps
fc /b requirements.txt "%STAMP%" >nul 2>nul && goto launch
echo Installing requirements ...
"%VENV%\Scripts\python.exe" -m pip install --disable-pip-version-check -q --upgrade pip || goto fail
"%VENV%\Scripts\python.exe" -m pip install --disable-pip-version-check -r requirements.txt || goto fail
copy /y requirements.txt "%STAMP%" >nul

:launch
if defined CONSOLE (
    "%VENV%\Scripts\python.exe" main.py%ARGS%
    exit /b %ERRORLEVEL%
)
start "" "%VENV%\Scripts\pythonw.exe" main.py%ARGS%
exit /b 0

:fail
echo.
echo Dockyard could not be started.
pause
exit /b 1
