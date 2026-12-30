@echo off
setlocal
set "APP_ROOT=%~dp0"
if not exist "%APP_ROOT%rkctl.py" set "APP_ROOT=%~dp0..\..\"
set "PY=python"
if exist "%APP_ROOT%.venv\Scripts\python.exe" set "PY=%APP_ROOT%.venv\Scripts\python.exe"
if exist "%APP_ROOT%.venv\bin\python.exe" set "PY=%APP_ROOT%.venv\bin\python.exe"
"%PY%" -X utf8 "%APP_ROOT%rkctl.py" %*
exit /b %errorlevel%
