@echo off
powershell -ExecutionPolicy Bypass -File "%~dp0launch_sam.ps1" %*
exit /b %ERRORLEVEL%
