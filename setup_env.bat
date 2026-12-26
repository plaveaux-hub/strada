@echo off
echo ============================================
echo   STRADA - Environment Setup
echo ============================================
echo.

REM Check Python availability
python --version >nul 2>&1
if %errorlevel% neq 0 (
    echo [ERROR] Python not found. Please install Python 3.11+ and add it to PATH.
    echo         https://www.python.org/downloads/
    pause
    exit /b 1
)

echo [INFO] Python found:
python --version
echo.

REM Create virtual environment if it doesn't exist
if not exist ".venv\" (
    echo [INFO] Creating virtual environment...
    python -m venv .venv
) else (
    echo [INFO] Virtual environment already exists.
)

REM Activate and install dependencies
echo [INFO] Activating virtual environment...
call .venv\Scripts\activate.bat

echo [INFO] Installing dependencies...
pip install --upgrade pip -q
pip install -r requirements.txt

echo.
echo ============================================
echo   Setup complete!
echo   To run the application:
echo     .venv\Scripts\activate.bat
echo     python run.py
echo   Then open http://localhost:8000
echo ============================================
pause
