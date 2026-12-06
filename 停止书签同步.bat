@echo off
setlocal
cd /d "%~dp0"
chcp 65001 >nul 2>nul

if not exist "sync.pid" goto notrun

set "PID="
set "PORT="
for /f "usebackq tokens=1,2 delims=," %%a in ("sync.pid") do (
  set "PID=%%a"
  set "PORT=%%b"
)

if not defined PID goto notrun

taskkill /PID %PID% /F >nul 2>nul
if errorlevel 1 (
  rem 进程已经不在了：清掉过期的记录，别让它挡住下次启动
  del "sync.pid" >nul 2>nul
  goto stale
)

del "sync.pid" >nul 2>nul
echo.
echo   Bookmark sync stopped. Port %PORT% is now free.
echo   It starts again automatically the next time you log in.
echo.
timeout /t 3 >nul
exit /b 0

:stale
echo.
echo   The sync service was not actually running.
echo   Removed the stale process record instead.
echo.
timeout /t 3 >nul
exit /b 0

:notrun
echo.
echo   Bookmark sync is not running right now.
echo.
timeout /t 3 >nul
exit /b 0

:failed
echo.
echo   Could not stop the process. End pythonw.exe in Task Manager instead.
echo.
pause
exit /b 1
