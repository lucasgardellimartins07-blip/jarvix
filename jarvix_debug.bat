@echo off
rem Roda o Jarvix no console mostrando tudo que ele ouve e transcreve.
rem Use este para calibrar a palavra de ativacao e o reconhecimento de voz.
chcp 65001 >nul
cd /d "%~dp0"

if not exist ".venv\Scripts\python.exe" (
    echo A .venv nao existe. Rode primeiro:  powershell -ExecutionPolicy Bypass -File install.ps1
    pause
    exit /b 1
)

".venv\Scripts\python.exe" -m jarvix --console --debug
pause
