@echo off
rem Roda o Jarvix ouvindo o microfone e mostra, em tempo real:
rem   - o que o Whisper escreveu do que voce falou
rem   - qual comando ele escolheu (e com que nota)
rem   - quais acoes executou e o que abriu
rem   - o que ele respondeu
rem Feche o Jarvix da bandeja antes (clique no icone > Sair): os dois
rem disputariam o microfone.
chcp 65001 >nul
cd /d "%~dp0"
title Jarvix - monitor

if not exist ".venv\Scripts\python.exe" (
    echo A .venv nao existe. Rode primeiro:  powershell -ExecutionPolicy Bypass -File install.ps1
    pause
    exit /b 1
)

".venv\Scripts\python.exe" -m jarvix --monitor
pause
