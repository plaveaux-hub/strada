@echo off
title GIT PUSH STRADA
chcp 65001 >nul 2>&1

REM Ajouter Git et PowerShell au PATH
REM The pre-commit hook is a Python script: put the project virtualenv first on PATH
REM (otherwise Windows answers with the Microsoft Store "python not found" alias and the commit is refused).
cd /d "%~dp0"
set PATH=%~dp0.venv\Scripts;C:\Program Files\Git\bin;C:\Windows\System32\WindowsPowerShell\v1.0;%PATH%

echo.
echo   ========================================
echo     STRADA - Push vers GitHub
echo   ========================================
echo.

REM Verifier qu'il y a quelque chose a committer
git status --porcelain > "%TEMP%\git_status.tmp"
for %%A in ("%TEMP%\git_status.tmp") do if %%~zA==0 (
    echo   Rien a committer - depot deja a jour.
    echo.
    goto :push_only
)

REM Afficher ce qui va etre commite
echo   Fichiers modifies :
git status --short
echo.

REM Demander une description
set /p MSG="  Description du commit : "
if "%MSG%"=="" set MSG=Mise a jour sans description

REM Horodatage via PowerShell
for /f "delims=" %%T in ('powershell -NoProfile -Command "Get-Date -Format \"yyyy-MM-dd HH:mm\""') do set TIMESTAMP=%%T

REM Commit avec message structure
git add .
git commit -m "%MSG% [%TIMESTAMP%]"
if errorlevel 1 (
    echo.
    echo   COMMIT REFUSE - rien n'a ete envoye vers GitHub.
    echo   Voir les messages ci-dessus ^(controles du pre-commit^).
    echo.
    pause
    exit /b 1
)

:push_only
echo.
echo   Envoi vers GitHub...
git pull origin main --rebase >nul 2>&1
git push
echo.
echo   ========================================
echo     Termine.
echo   ========================================
echo.
pause
