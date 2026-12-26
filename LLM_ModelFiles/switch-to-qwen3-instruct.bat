@echo off
cd /d "%~dp0"
echo Downloading qwen3:4b-instruct-2507-q4_K_M ...
ollama pull qwen3:4b-instruct-2507-q4_K_M
if errorlevel 1 goto :err
echo Rebuilding qwen3-strada ...
ollama create qwen3-strada -f qwen3-strada.txt
if errorlevel 1 goto :err
ollama show qwen3-strada
echo.
echo Done. Restart STRADA.
pause
exit /b 0
:err
echo FAILED - see the message above.
pause
exit /b 1
