@echo off
setlocal
set "OUT=%~dp0monitor_probe.txt"
set "LIST=%~dp0monitors_list.txt"
echo LanSwitch Monitor Probe v2 > "%OUT%"
echo Date: %date% %time% >> "%OUT%"
echo. >> "%OUT%"
echo === Looking for ControlMyMonitor.exe === >> "%OUT%"
echo READ ONLY: this script never changes the monitor input source. >> "%OUT%"
echo. >> "%OUT%"
set "EXE="
call :check "%~dp0ControlMyMonitor.exe"
call :check "%~dp0ControlMyMonitor\ControlMyMonitor.exe"
call :check "%USERPROFILE%\Desktop\ControlMyMonitor.exe"
call :check "%USERPROFILE%\Desktop\ControlMyMonitor\ControlMyMonitor.exe"
call :check "%USERPROFILE%\Downloads\ControlMyMonitor.exe"
call :check "C:\Users\1\Desktop\ControlMyMonitor.exe"
call :check "C:\Tools\ControlMyMonitor.exe"
call :check "C:\Tools\ControlMyMonitor\ControlMyMonitor.exe"
call :check "D:\lan-switch\ControlMyMonitor.exe"
if defined EXE goto found
echo Not in common folders. Running a wider search, please wait... >> "%OUT%"
for %%D in ("%USERPROFILE%" "C:\Users\1" "C:\Tools" "D:\lan-switch" "D:\" "C:\") do (
  if not defined EXE (
    for /f "delims=" %%F in ('dir /s /b "%%~D\*ControlMyMonitor*.exe" 2^>nul') do if not defined EXE set "EXE=%%F"
  )
)
if defined EXE goto found
echo NOT FOUND. Common folders and a wide search did not find it. >> "%OUT%"
echo. >> "%OUT%"
echo ControlMyMonitor.exe is probably not downloaded yet. >> "%OUT%"
echo Download the free tool from the link below: >> "%OUT%"
echo   https://www.nirsoft.net/utils/control_my_monitor.html >> "%OUT%"
echo Extract ControlMyMonitor.exe into D:\lan-switch\ next to start.bat, >> "%OUT%"
echo or put it next to this bat file, then run this bat again. >> "%OUT%"
goto done

:check
if not defined EXE if exist %1 set "EXE=%~1"
exit /b

:found
echo EXE: %EXE% >> "%OUT%"
echo. >> "%OUT%"
echo === /stext monitor list === >> "%OUT%"
"%EXE%" /stext "%LIST%" >nul 2>&1
if exist "%LIST%" type "%LIST%" >> "%OUT%" 2>&1
echo. >> "%OUT%"
echo === /GetValue Primary 60 - current input source === >> "%OUT%"
"%EXE%" /GetValue Primary 60 >> "%OUT%" 2>&1
echo. >> "%OUT%"
echo === /GetValue DISPLAY1 Monitor0 60 === >> "%OUT%"
"%EXE%" /GetValue "\\.\DISPLAY1\Monitor0" 60 >> "%OUT%" 2>&1
echo. >> "%OUT%"
echo === NOTE === >> "%OUT%"
echo All commands above are READ ONLY. Use the monitor OSD button to show Mac, >> "%OUT%"
echo run this bat again, and compare the two /GetValue numbers. >> "%OUT%"

:done
echo. >> "%OUT%"
echo Done. Please send monitor_probe.txt back. >> "%OUT%"
echo Done. Please send monitor_probe.txt back.
pause
