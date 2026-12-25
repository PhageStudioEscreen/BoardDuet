@echo off
rem RK 固件烧录图形化工具启动器
cd /d "%~dp0"
where pythonw >nul 2>nul
if %errorlevel%==0 (
    start "" pythonw "%~dp0flash_gui.py"
) else (
    python "%~dp0flash_gui.py"
)