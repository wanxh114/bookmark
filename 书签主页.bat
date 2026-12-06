@echo off
rem =====================================================================
rem  Open the local bookmark page.
rem  - service not running          -> start it quietly
rem  - service running but outdated -> restart it, then open
rem  - cannot start                 -> open the saved copy instead
rem =====================================================================
setlocal
cd /d "%~dp0"
set "URL=http://127.0.0.1:8731/"

call :probe
if errorlevel 2 goto restart
if not errorlevel 1 goto open
goto start

:restart
if exist "%~dp0sync.pid" (
  for /f "tokens=1 delims=," %%a in ('type "%~dp0sync.pid" 2^>nul') do taskkill /PID %%a /F >nul 2>nul
)
del "%~dp0sync.pid" >nul 2>nul
ping -n 2 127.0.0.1 >nul 2>nul

:start
set "PYW="
set "PY="
if exist "%LOCALAPPDATA%\Programs\Python\Python312\pythonw.exe" set "PYW=%LOCALAPPDATA%\Programs\Python\Python312\pythonw.exe"
if not defined PYW if exist "%LOCALAPPDATA%\Programs\Python\Python313\pythonw.exe" set "PYW=%LOCALAPPDATA%\Programs\Python\Python313\pythonw.exe"
if not defined PYW if exist "%LOCALAPPDATA%\Programs\Python\Python311\pythonw.exe" set "PYW=%LOCALAPPDATA%\Programs\Python\Python311\pythonw.exe"
if not defined PYW if exist "C:\Users\11415\.workbuddy\binaries\python\envs\default\Scripts\pythonw.exe" set "PYW=C:\Users\11415\.workbuddy\binaries\python\envs\default\Scripts\pythonw.exe"

if defined PYW (
  start "" "%PYW%" "%~dp0bookmark_sync.py" --no-open --log sync.log
) else (
  if exist "%LOCALAPPDATA%\Programs\Python\Python312\python.exe" set "PY=%LOCALAPPDATA%\Programs\Python\Python312\python.exe"
  if not defined PY if exist "%LOCALAPPDATA%\Programs\Python\Python311\python.exe" set "PY=%LOCALAPPDATA%\Programs\Python\Python311\python.exe"
  if not defined PY goto nopython
  start "" /min "%PY%" "%~dp0bookmark_sync.py" --no-open --log sync.log
)

set /a i=0
:wait
call :probe
if not errorlevel 1 goto open
set /a i+=1
if %i% geq 20 goto offline
ping -n 2 127.0.0.1 >nul 2>nul
goto wait

:open
start "" "%URL%"
exit /b 0

:offline
start "" "%~dp0bookmarks.html"
echo.
echo   The sync service did not start.
echo   Opened the last saved copy instead - browsing works,
echo   but Chrome changes will not show up until it is running.
echo.
timeout /t 6 >nul
exit /b 1

:nopython
echo.
echo   Python 3 was not found on this computer.
echo   It is needed to read Chrome bookmarks.
echo.
pause
exit /b 1

:probe
rem  0 = service ok and up to date
rem  1 = service not reachable
rem  2 = service running but outdated (no digest API) -> needs restart
curl -sf -o nul -m 1 "%URL%api/state" >nul 2>nul
if errorlevel 1 exit /b 1
curl -sf -o nul -m 1 "%URL%api/digests" >nul 2>nul
if errorlevel 1 exit /b 2
exit /b 0
