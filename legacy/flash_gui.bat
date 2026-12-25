@echo off
rem RK 固件烧录图形化工具启动器
cd /d "%~dp0.."
where pythonw >nul 2>nul
if %errorlevel%==0 (
    start "" pythonw -m legacy.flash_gui
) else (
    python -m legacy.flash_gui
)