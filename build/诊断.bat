@echo off
rem LanSwitch diagnostics - ASCII only + CRLF (cmd.exe safe)
title LanSwitch - Diagnose
cd /d "%~dp0"
set "PYTHONIOENCODING=utf-8"
set "OUT=%~dp0diagnose.txt"

echo LanSwitch - diagnostics > "%OUT%"
echo Time: %date% %time% >> "%OUT%"
echo Dir: %~dp0 >> "%OUT%"
echo. >> "%OUT%"

if not exist "python\python.exe" (
  echo Please extract the whole zip first.
  echo [ERROR] python\python.exe not found. >> "%OUT%"
  goto done
)

echo Collecting info, please wait...
echo [1] Python version >> "%OUT%"
"python\python.exe" --version >> "%OUT%" 2>&1
echo. >> "%OUT%"
echo [2] Dependencies >> "%OUT%"
"python\python.exe" -c "import sys,json,socket,http.server,webbrowser; print('stdlib OK'); import PIL,pystray,win32api,win32con; print('deps OK'); print(sys.version)" >> "%OUT%" 2>&1
echo. >> "%OUT%"
echo [3] Program modules >> "%OUT%"
"python\python.exe" -c "import sys; sys.path.insert(0,'app'); import app as a, webui, paths, protocol, netpeer, keymap, tray; print('modules OK'); print('config:', paths.config_path())" >> "%OUT%" 2>&1
echo. >> "%OUT%"
echo [4] Windows input backend >> "%OUT%"
"python\python.exe" -c "import sys; sys.path.insert(0,'app'); from platforms.windows import WinBackend; b=WinBackend({'hotkey':'ctrl+alt+f12','display':{'command_to_peer':''}}, lambda e:None, lambda:None); print('WinBackend OK')" >> "%OUT%" 2>&1
echo. >> "%OUT%"
echo [5] Current config >> "%OUT%"
if exist "%APPDATA%\lan-switch\config.json" (type "%APPDATA%\lan-switch\config.json" >> "%OUT%") else (echo no config yet >> "%OUT%")
echo. >> "%OUT%"
echo [6] Last startup log >> "%OUT%"
if exist "%~dp0start.log" (type "%~dp0start.log" >> "%OUT%") else (echo no startup log >> "%OUT%")

:done
echo.
echo ============================================
echo   Done! Please send diagnose.txt to me.
echo   File: %OUT%
echo ============================================
pause
