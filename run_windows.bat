@echo off
REM TopstepX MNQ bot launcher for Windows.
REM Usage:  run_windows.bat --check     (verify credentials, list accounts, find MNQ)
REM         run_windows.bat             (run the bot; DRY_RUN comes from .env)
setlocal
cd /d "%~dp0"

if not exist ".venv\Scripts\python.exe" (
    echo Creating virtual environment...
    py -3 -m venv .venv 2>nul || python -m venv .venv
)
if not exist ".venv\Scripts\python.exe" (
    echo Could not create .venv. Install Python 3.10 or newer from https://www.python.org/downloads/
    echo and tick "Add python.exe to PATH" during install.
    pause
    exit /b 1
)

call ".venv\Scripts\activate.bat"
python -m pip install --upgrade pip >nul
python -m pip install -r requirements.txt
if errorlevel 1 (
    echo Failed to install requirements.
    pause
    exit /b 1
)

if not exist ".env" (
    echo.
    echo No .env file found. Copy .env.example to .env and add your username and API key.
    pause
    exit /b 1
)

python -m bot.main %*
echo.
pause
endlocal
