@echo off
rem Inicia o Jarvix na bandeja do sistema, sem janela de console.
cd /d "%~dp0"

if not exist ".venv\Scripts\pythonw.exe" (
    echo A .venv nao existe. Rode primeiro:  powershell -ExecutionPolicy Bypass -File install.ps1
    pause
    exit /b 1
)

start "" ".venv\Scripts\pythonw.exe" -m jarvix
