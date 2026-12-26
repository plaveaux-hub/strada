@echo off
rem AI Monitor: a tiny always-on-top window (CPU / RAM / GPU / VRAM / Ollama tokens and speed).
where pythonw >nul 2>nul && (start "" pythonw "%~dp0ai_monitor.pyw" & exit /b 0)
start "" python "%~dp0ai_monitor.pyw"
