@echo off
rem LanSwitch installer - ASCII only + CRLF (cmd.exe safe)
title LanSwitch - Install
setlocal EnableExtensions
set "SRC=%~dp0"
set "ROOT=%LOCALAPPDATA%\lan-switch-app"

echo ============================================
echo   LanSwitch - Install
echo   (portable runtime, copy files only)
echo ============================================
echo.
echo Copying files to %ROOT% ...
if not exist "%ROOT%" mkdir "%ROOT%"
if not exist "%ROOT%\python" mkdir "%ROOT%\python"
if not exist "%ROOT%\app" mkdir "%ROOT%\app"

xcopy /E /Y /Q "%SRC%python\*" "%ROOT%\python\" >nul
if errorlevel 1 goto fail
xcopy /E /Y /Q "%SRC%app\*" "%ROOT%\app\" >nul
if errorlevel 1 goto fail
copy /Y "%SRC%start.bat" "%ROOT%\start.bat" >nul
copy /Y "%SRC%diagnose.bat" "%ROOT%\diagnose.bat" >nul
copy /Y "%SRC%force_quit.bat" "%ROOT%\force_quit.bat" >nul
copy /Y "%SRC%Launcher.exe" "%ROOT%\Launcher.exe" >nul
copy /Y "%SRC%README.txt" "%ROOT%\README.txt" >nul

powershell -NoProfile -Command "$s=(New-Object -ComObject WScript.Shell).CreateShortcut([Environment]::GetFolderPath('Desktop')+'\LanSwitch.lnk');$s.TargetPath='%ROOT%\Launcher.exe';$s.WorkingDirectory='%ROOT%';$s.IconLocation='%ROOT%\python\python.exe,0';$s.Save()" >nul 2>&1

echo.
echo Installed: %ROOT%
echo Starting, browser will open the config page...
start "" "%ROOT%\Launcher.exe"
echo.
echo If the page did not open, run %ROOT%\diagnose.bat and send diagnose.txt.
echo.
echo You can close this window.
exit /b 0

:fail
echo.
echo [ERROR] Copy failed. Check disk space and antivirus.
echo You can also use the portable ZIP: extract and run start.bat.
pause
exit /b 1
