@echo off
setlocal EnableExtensions
cd /d "%~dp0"
set "PRUNE_ROOT=%~dp0"
if "%PRUNE_ROOT:~-1%"=="\" set "PRUNE_ROOT=%PRUNE_ROOT:~0,-1%"

echo ========================================
echo Prune - Setup ^& Installer
echo ========================================
echo.
echo Please choose your Python environment:
echo [L] Local  (Recommended - creates an isolated .venv folder)
echo [G] Global (Installs packages into your system Python)
echo.
set /p "choice=Enter L or G: "

if /i "%choice%"=="L" goto local
if /i "%choice%"=="G" goto global

echo.
echo Invalid choice. Exiting.
pause
exit /b 1

:global
echo.
echo Installing dependencies globally...
python -m pip install -r "%PRUNE_ROOT%\components\requirements.txt"
if errorlevel 1 (
    echo.
    echo Error during installation! Please verify Python is installed and added to PATH.
    pause
    exit /b 1
)
set "PRUNE_PYTHONW="
for /f "usebackq delims=" %%I in (`python -c "import sys, os; p = os.path.join(os.path.dirname(sys.executable), 'pythonw.exe'); print(p if os.path.exists(p) else sys.executable)"`) do set "PRUNE_PYTHONW=%%I"
if not defined PRUNE_PYTHONW set "PRUNE_PYTHONW=pythonw.exe"
goto shortcuts

:local
echo.
if not exist "%PRUNE_ROOT%\.venv\Scripts\python.exe" (
    echo Creating virtual environment in .venv...
    python -m venv "%PRUNE_ROOT%\.venv"
    if errorlevel 1 (
        echo.
        echo Error creating virtual environment! Please ensure Python 3.8+ is installed.
        pause
        exit /b 1
    )
) else (
    echo Reusing existing .venv virtual environment...
)
echo Installing dependencies locally...
"%PRUNE_ROOT%\.venv\Scripts\python.exe" -m pip install -r "%PRUNE_ROOT%\components\requirements.txt"
if errorlevel 1 (
    echo.
    echo Error during installation!
    pause
    exit /b 1
)
set "PRUNE_PYTHONW=%PRUNE_ROOT%\.venv\Scripts\pythonw.exe"
if not exist "%PRUNE_PYTHONW%" set "PRUNE_PYTHONW=%PRUNE_ROOT%\.venv\Scripts\python.exe"
goto shortcuts

:shortcuts
echo.
echo Creating "Launch Prune" shortcut...
if exist "%PRUNE_ROOT%\Launch App.vbs" del /f /q "%PRUNE_ROOT%\Launch App.vbs" >nul 2>&1

call :create_shortcut "%PRUNE_ROOT%\Launch Prune.lnk"
if errorlevel 1 (
    echo Warning: Could not create local shortcut. You can still use components\run_app.bat.
)

echo.
set /p "startmenu=Add 'Prune' to Windows Start Menu for quick Search & Click launch? [Y/N]: "
if /i "%startmenu%"=="Y" call :add_start_menu

echo.
echo ========================================
echo Setup Complete!
echo Double-click "Launch Prune" (or search "Prune" in Start Menu) to begin.
echo ========================================
pause
exit /b 0

:add_start_menu
call :create_shortcut "%APPDATA%\Microsoft\Windows\Start Menu\Programs\Prune.lnk"
if errorlevel 1 (
    echo Warning: Could not create Start Menu shortcut.
) else (
    echo Start Menu shortcut created! Press Win and type "Prune" to launch.
)
exit /b 0

:create_shortcut
set "PRUNE_LNK=%~1"
powershell -NoProfile -ExecutionPolicy Bypass -Command "$q = [char]34; $s = (New-Object -ComObject WScript.Shell).CreateShortcut($env:PRUNE_LNK); $s.TargetPath = $env:PRUNE_PYTHONW; $s.Arguments = $q + $env:PRUNE_ROOT + '\components\prune_app.py' + $q; $s.WorkingDirectory = $env:PRUNE_ROOT + '\components'; $ico = $env:PRUNE_ROOT + '\components\assets\prune.ico'; if (Test-Path $ico) { $s.IconLocation = $ico + ',0' }; $s.Description = 'Prune - Bulk Leave Manager for Telegram'; $s.Save()"
exit /b %errorlevel%
