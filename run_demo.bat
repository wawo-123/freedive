@echo off
cd /d "%~dp0"
uv run freedive run --dry-run --provider fake:demo --text "demo"
pause
