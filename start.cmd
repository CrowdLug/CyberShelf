@echo off
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0start.ps1" %*
set "status=%ERRORLEVEL%"
if not "%status%"=="0" pause
exit /b %status%
