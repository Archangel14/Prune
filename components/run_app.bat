@echo off
setlocal
echo Starting Prune (Console Debug Mode)...
cd /d "%~dp0"
if exist "..\.venv\Scripts\python.exe" (
    "..\.venv\Scripts\python.exe" prune_app.py
) else (
    python prune_app.py
)
pause
