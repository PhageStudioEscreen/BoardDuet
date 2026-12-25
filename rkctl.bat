@echo off
setlocal
set "PY=python"
if exist "%~dp0.venv\Scripts\python.exe" set "PY=%~dp0.venv\Scripts\python.exe"
if exist "%~dp0.venv\bin\python.exe" set "PY=%~dp0.venv\bin\python.exe"
"%PY%" -X utf8 "%~dp0rkctl.py" %*
exit /b %errorlevel%
