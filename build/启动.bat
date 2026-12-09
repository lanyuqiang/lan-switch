@echo off
rem LanSwitch portable launcher - ASCII only + CRLF (cmd.exe safe)
rem Starts a TRAY service: no console window stays open, app lives in the
rem system tray (bottom-right). Use the tray icon to quit.
setlocal
cd /d "%~dp0"
set "PYTHONIOENCODING=utf-8"
set "LOG=%~dp0start.log"

echo ============================================ > "%LOG%"
echo LanSwitch tray launcher >> "%LOG%"
echo Time: %date% %time% >> "%LOG%"
echo Dir: %~dp0 >> "%LOG%"
echo ============================================ >> "%LOG%"

if not exist "python\pythonw.exe" (
  echo [ERROR] python\pythonw.exe not found.
  echo [ERROR] python\pythonw.exe not found. >> "%LOG%"
  echo.
  echo Please EXTRACT THE WHOLE ZIP, not a single file.
  echo.
  pause
  exit /b 1
)

rem The GUI launcher starts pythonw.exe with DETACHED_PROCESS, so not even
rem a console window appears. Only Launcher.exe is used here on purpose:
rem a wildcard would also match the installer exe sitting next to it.
if exist "Launcher.exe" (
  echo [RUN] Launcher.exe >> "%LOG%"
  start "" "%~dp0Launcher.exe"
  exit /b 0
)

echo.
echo   LanSwitch is starting in TRAY mode.
echo   A config page will open in your browser.
echo   If not, open http://127.0.0.1:47801/ manually.
echo.
echo   The app runs in the system tray (bottom-right corner).
echo   To quit: right-click the tray icon and choose Exit.
echo   This window will now close - that is normal.
echo.

echo [RUN] pythonw.exe app\app.py --tray --port 47801 >> "%LOG%"
start "" "python\pythonw.exe" "app\app.py" --tray --port 47801
set "RC=%errorlevel%"
echo [LAUNCH] exit code: %RC% >> "%LOG%"
exit /b %RC%
