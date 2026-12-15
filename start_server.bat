@echo off
title Diamond Sync Server v1.0.0
cd /d "%~dp0"
if not exist ".venv\Scripts\python.exe" (
    echo [ERRORE] Ambiente virtuale .venv non trovato. Esegui:
    echo   python -m venv .venv
    echo   .venv\Scripts\pip install -r requirements.txt
    pause
    exit /b 1
)
".venv\Scripts\python.exe" run.py %*
pause
