@echo off
title Install PhotoClean
rem Installs PhotoClean for this Windows user, in %USERPROFILE%\.photoclean-venv.
rem Needs Python 3.11 or newer from python.org. Run it again to update after a change.
cd /d "%~dp0"
set "VENV=%USERPROFILE%\.photoclean-venv"
where py >nul 2>nul && (set "PY=py -3") || (set "PY=python")
if not exist "%VENV%\Scripts\python.exe" (
  %PY% -m venv "%VENV%" || goto failed
)
"%VENV%\Scripts\python.exe" -m pip install --upgrade pip || goto failed
"%VENV%\Scripts\python.exe" -m pip install "%~dp0backend" rawpy || goto failed
echo.
echo Done. Double-click "Start PhotoClean.bat" to start.
pause
exit /b 0
:failed
echo.
echo Installation failed. Is Python 3.11 or newer installed from python.org?
pause
exit /b 1
