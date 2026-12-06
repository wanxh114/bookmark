@echo off
setlocal
chcp 65001 >nul 2>nul
cd /d "%~dp0"
set "PYTHONIOENCODING=utf-8"

rem ---------------------------------------------------------------
rem Starts the bookmark sync in the background (no window to keep
rem open) and then opens the page in your browser.
rem ---------------------------------------------------------------

set "PYW="
set "PY="

if exist "%~dp0pythonw.exe" set "PYW=%~dp0pythonw.exe"
if not defined PYW if exist "%LOCALAPPDATA%\Programs\Python\Python312\pythonw.exe" set "PYW=%LOCALAPPDATA%\Programs\Python\Python312\pythonw.exe"
if not defined PYW if exist "%LOCALAPPDATA%\Programs\Python\Python311\pythonw.exe" set "PYW=%LOCALAPPDATA%\Programs\Python\Python311\pythonw.exe"
if not defined PYW if exist "C:\Users\11415\.workbuddy\binaries\python\envs\default\Scripts\pythonw.exe" set "PYW=C:\Users\11415\.workbuddy\binaries\python\envs\default\Scripts\pythonw.exe"

if not defined PYW (
  if exist "%~dp0python.exe" set "PY=%~dp0python.exe"
  if not defined PY if exist "%LOCALAPPDATA%\Programs\Python\Python312\python.exe" set "PY=%LOCALAPPDATA%\Programs\Python\Python312\python.exe"
  if not defined PY if exist "%LOCALAPPDATA%\Programs\Python\Python311\python.exe" set "PY=%LOCALAPPDATA%\Programs\Python\Python311\python.exe"
  if not defined PY if exist "C:\Users\11415\.workbuddy\binaries\python\envs\default\Scripts\python.exe" set "PY=C:\Users\11415\.workbuddy\binaries\python\envs\default\Scripts\python.exe"
)

if defined PYW (
  start "" "%PYW%" "%~dp0bookmark_sync.py" --no-open --log sync.log
  goto wait
)
if defined PY (
  start "" /min "%PY%" "%~dp0bookmark_sync.py" --no-open --log sync.log
  goto wait
)
goto nopython

:wait
rem Give the service a moment to bind the port, then open the page.
ping -n 4 127.0.0.1 >nul 2>nul
start "" "http://127.0.0.1:8731/"
exit /b 0

:nopython
echo.
echo   Python 3 not found on this computer.
echo   Install it from https://www.python.org/downloads/
echo   and tick "Add python.exe to PATH", then run this file again.
echo.
pause
exit /b 1
