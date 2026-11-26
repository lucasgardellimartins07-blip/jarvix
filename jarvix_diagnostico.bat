@echo off
rem Diagnostico de hardware do Jarvix: CPU, GPU/Vulkan, modelo escolhido e
rem latencia real de um comando. Salva diagnostico_jarvix.json (sem nome de
rem usuario nem do computador) para enviar a quem estiver dando suporte.
chcp 65001 >nul
cd /d "%~dp0"

if not exist ".venv\Scripts\python.exe" (
    echo A .venv nao existe. Rode primeiro:  powershell -ExecutionPolicy Bypass -File install.ps1
    pause
    exit /b 1
)

".venv\Scripts\python.exe" tools\hardware_check.py --desempenho --json diagnostico_jarvix.json
pause
