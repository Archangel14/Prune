@echo off
setlocal EnableExtensions
cd /d "%~dp0"
set "PRUNE_ROOT=%~dp0"
if "%PRUNE_ROOT:~-1%"=="\" set "PRUNE_ROOT=%PRUNE_ROOT:~0,-1%"

echo ========================================
echo Prune - Clean Uninstall ^& Reset
echo ========================================
echo.
echo Please close Prune before continuing.
echo.

set /p "rm_shortcuts=Remove Windows Start Menu and local 'Launch Prune' shortcuts? [Y/N]: "
if /i "%rm_shortcuts%"=="Y" (
    if exist "%APPDATA%\Microsoft\Windows\Start Menu\Programs\Prune.lnk" (
        del /f /q "%APPDATA%\Microsoft\Windows\Start Menu\Programs\Prune.lnk"
        echo   Removed Start Menu shortcut.
    )
    if exist "%PRUNE_ROOT%\Launch Prune.lnk" (
        del /f /q "%PRUNE_ROOT%\Launch Prune.lnk"
        echo   Removed Launch Prune.lnk.
    )
    if exist "%PRUNE_ROOT%\Launch App.vbs" (
        del /f /q "%PRUNE_ROOT%\Launch App.vbs"
        echo   Removed legacy Launch App.vbs.
    )
)

echo.
set /p "rm_venv=Remove local .venv Python environment folder (if present)? [Y/N]: "
if /i "%rm_venv%"=="Y" (
    if exist "%PRUNE_ROOT%\.venv" (
        rmdir /s /q "%PRUNE_ROOT%\.venv"
        if exist "%PRUNE_ROOT%\.venv" (
            echo   Warning: Could not fully delete .venv ^(close any running Python process and retry^).
        ) else (
            echo   Removed .venv folder.
        )
    ) else (
        echo   No .venv folder found.
    )
)

echo.
set /p "rm_data=Wipe saved Telegram session, .env API credentials, and audit logs? [Y/N]: "
if /i "%rm_data%"=="Y" (
    if exist "%PRUNE_ROOT%\components\.env" (
        del /f /q "%PRUNE_ROOT%\components\.env"
        echo   Removed components\.env.
    )
    if exist "%PRUNE_ROOT%\components\*.session*" (
        del /f /q "%PRUNE_ROOT%\components\*.session*"
        echo   Removed Telegram session files.
    )
    if exist "%PRUNE_ROOT%\components\logs" (
        rmdir /s /q "%PRUNE_ROOT%\components\logs"
        echo   Removed components\logs.
    )
)

echo.
echo ========================================
echo Cleanup complete. You can delete this project folder at any time.
echo ========================================
pause
