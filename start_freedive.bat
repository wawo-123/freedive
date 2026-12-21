@echo off
chcp 65001 >nul
cd /d "%~dp0"

:: The Qt application activates the existing window on repeated launches.
if exist ".venv\Scripts\pythonw.exe" (
    start "" ".venv\Scripts\pythonw.exe" -m freedive.winapp.main
) else if exist ".venv\Scripts\python.exe" (
    start "" ".venv\Scripts\python.exe" -m freedive.winapp.main
) else (
    uv run freedive-app
)
