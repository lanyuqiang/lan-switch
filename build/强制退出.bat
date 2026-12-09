@echo off
rem LanSwitch force quit - stops leftover background processes.
rem ASCII only + CRLF (cmd.exe safe). Use this when the config page cannot
rem be opened, the Exit button does nothing, or the folder is locked.
setlocal
cd /d "%~dp0"

echo Stopping LanSwitch background processes...
powershell -NoProfile -ExecutionPolicy Bypass -Command "$ps = Get-CimInstance Win32_Process | Where-Object { ($_.Name -eq 'pythonw.exe' -or $_.Name -eq 'python.exe') -and $_.CommandLine -and $_.CommandLine -match 'app[\\/]app\.py' -and $_.CommandLine -match '--tray' }; if ($ps) { $ps | ForEach-Object { Write-Host ('  stop PID ' + $_.ProcessId); Stop-Process -Id $_.ProcessId -Force } } else { Write-Host '  no LanSwitch process found' }"

echo.
echo Done. You can now delete or replace this folder.
timeout /t 3 >nul
exit /b 0
