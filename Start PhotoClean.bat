@echo off
title PhotoClean
rem Starts PhotoClean on Windows. The browser opens by itself; keep this window open while you use it.
set "APP=%USERPROFILE%\.photoclean-venv\Scripts\photoclean.exe"
if not exist "%APP%" (
  echo PhotoClean is not installed yet. Double-click "Install PhotoClean.bat" first.
  pause
  exit /b 1
)
"%APP%"
if errorlevel 1 pause
