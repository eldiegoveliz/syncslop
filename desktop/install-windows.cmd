@echo off
powershell.exe -NoLogo -NoProfile -ExecutionPolicy Bypass -File "%~dp0desktop\install-windows-desktop.ps1" %*
if errorlevel 1 pause
