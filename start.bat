@echo off
title STRADA - Startup
chcp 65001 >nul 2>&1

echo.
echo   ========================================
echo     STRADA - Starting...
echo   ========================================
echo.
echo   Stack : FastAPI + Jinja2 + SQLite WAL
echo   AI    : Anthropic API / Ollama / Mock
echo.

cd /d "%~dp0"

REM Local development - disables secure cookie and HSTS
REM Remove this line before deploying to HTTPS
set STRADA_INSECURE_COOKIES=1

REM ---------------------------------------------------------------
REM Step 1/3 : Ollama (optional - skip if not installed)
REM Ollama installs to %LOCALAPPDATA%\Programs\Ollama\ollama.exe
REM Add that path so cmd.exe finds it even if PATH was not refreshed
REM ---------------------------------------------------------------
echo [1/3] Checking Ollama...

REM Extend PATH with common Ollama install location (harmless if absent)
set PATH=%PATH%;%LOCALAPPDATA%\Programs\Ollama

REM Try to locate ollama executable
set OLLAMA_EXE=
for %%I in (ollama.exe) do set OLLAMA_EXE=%%~$PATH:I

if "%OLLAMA_EXE%"=="" (
    echo       Ollama not found - skipping. AI backend will use Anthropic API.
    goto skip_ollama
)

REM Ollama found - check if already running
curl -s --max-time 2 http://localhost:11434 1>nul 2>nul
if not errorlevel 1 (
    echo       Ollama already running on port 11434 - OK.
    goto skip_ollama
)

REM Ollama performance settings
REM OLLAMA_NUM_PARALLEL : number of simultaneous inferences
REM   !! Keep at 1 for 4 Go GPU with phi3 !!
REM   phi3 (3.8B q4_0) ~2.3 Go + KV-cache num_ctx=16384 ~130 Mo = ~2.6 Go total.
REM   parallel=4 would require ~4.5 Go -> OOM. Do not increase on 4 Go GPU.
REM OLLAMA_MAX_LOADED_MODELS : keep only one model in VRAM
REM OLLAMA_FLASH_ATTENTION   : reduces VRAM usage for attention computation
REM OLLAMA_GPU_OVERHEAD      : bytes reserved for CUDA overhead (default ~500 MiB)
REM   Reducing to 200 MiB allows more phi3 layers to fit on GPU (Quadro P2000).
REM   With num_ctx=8192: model(850)+KV(357)+compute(162)+overhead(200)=~1569 MiB
REM   GPU has ~3370 MiB free -> all 33 layers should fit on GPU.
REM   If OOM occurs during run, increase back to 419430400 (400 MiB).
set OLLAMA_NUM_PARALLEL=1
set OLLAMA_MAX_LOADED_MODELS=1
set OLLAMA_FLASH_ATTENTION=1
REM   Reduced to 100 MiB (104857600) to attempt full GPU offload (33/33 layers).
REM   If OOM: set back to 209715200 (200 MiB) for stable 21/33 layers.
set OLLAMA_GPU_OVERHEAD=104857600

REM Ollama installed but not running - start in background
echo       Starting Ollama in background...
REM Output to server.log, as the Ollama tray app does, so tools\ai_monitor can read the timings
if not exist "%LOCALAPPDATA%\Ollama" mkdir "%LOCALAPPDATA%\Ollama"
start "" /b cmd /c ""%OLLAMA_EXE%" serve >> "%LOCALAPPDATA%\Ollama\server.log" 2>&1"
timeout /t 2 /nobreak >nul

curl -s --max-time 3 http://localhost:11434 1>nul 2>nul
if not errorlevel 1 (
    echo       Ollama started successfully.
) else (
    echo       [WARN] Ollama may not have started - STRADA will continue anyway.
)

:skip_ollama
echo.

REM ---------------------------------------------------------------
REM Step 2/3 : Activate virtual environment
REM ---------------------------------------------------------------
echo [2/3] Activating virtual environment...
if exist ".venv\Scripts\activate.bat" (
    call .venv\Scripts\activate.bat
) else (
    if exist "venv\Scripts\activate.bat" (
        call venv\Scripts\activate.bat
    ) else (
        echo [WARN] .venv not found - run setup_env.bat first
    )
)

REM AI activity monitor (tools\ai_monitor): small always-on-top window, one instance only.
REM Set STRADA_NO_MONITOR=1 to start without it.
if not "%STRADA_NO_MONITOR%"=="1" if exist "tools\ai_monitor\ai_monitor.pyw" (
    echo       Starting the AI activity monitor...
    where pythonw >nul 2>nul && (start "" pythonw "%~dp0tools\ai_monitor\ai_monitor.pyw") || (start "" /min python "%~dp0tools\ai_monitor\ai_monitor.pyw")
)

REM ---------------------------------------------------------------
REM Step 3/3 : Start STRADA
REM ---------------------------------------------------------------
echo [3/3] Starting STRADA on http://localhost:8000 ...
echo.
python run.py

echo.
echo   Server stopped.
echo.
pause
