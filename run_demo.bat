@echo off
cd /d "%~dp0"
uv run freefall run --dry-run --provider fake:demo --text "demo"
pause
