@echo off
setlocal
cd /d "%~dp0"
if not exist "boardduet\__main__.py" cd /d "%~dp0..\.."
if not "%~1"=="" (
  call "%~dp0rkctl.bat" serve --open %*
) else (
  set "PY=python"
  if exist ".venv\Scripts\python.exe" set "PY=.venv\Scripts\python.exe"
  call :desktop
)
if errorlevel 1 pause
exit /b
:desktop
"%PY%" -X utf8 -m boardduet
exit /b %errorlevel%
