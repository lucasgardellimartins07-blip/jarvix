@echo off
rem So mostra o que o Whisper transcreve do microfone. Nao executa comando nenhum.
rem Cada frase e salva como .wav em logs\transcricoes\ para comparar com outras
rem ferramentas. Opcoes: .venv\Scripts\python tools\transcribe.py --help
chcp 65001 >nul
cd /d "%~dp0"
title Jarvix - transcricao

if not exist ".venv\Scripts\python.exe" (
    echo A .venv nao existe. Rode primeiro:  powershell -ExecutionPolicy Bypass -File install.ps1
    pause
    exit /b 1
)

".venv\Scripts\python.exe" tools\transcribe.py %*
pause
