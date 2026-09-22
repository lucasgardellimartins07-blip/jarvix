@echo off
rem ---------------------------------------------------------------------------
rem Exemplo da ideia original: toda a logica pesada num .bat, o Python so chama.
rem
rem Para usar este arquivo em vez das acoes nativas, troque no commands.yaml:
rem
rem   - id: modo_trabalho
rem     phrases: [ativar modo trabalho]
rem     reply: "Ok, ativando o modo trabalho."
rem     actions:
rem       - { type: batch, path: scripts/modo_trabalho.bat, console: true }
rem
rem O 'console: true' NAO e opcional aqui: o CLI do VS Code roda como Electron
rem em modo node e, sem um console de verdade, ele sai com codigo 0 sem abrir
rem janela nenhuma. A acao nativa 'vscode' do jarvix nao tem esse problema.
rem ---------------------------------------------------------------------------

setlocal
set XAMPP=C:\xampp

echo Subindo o Apache...
tasklist /NH /FI "IMAGENAME eq httpd.exe" | find /I "httpd.exe" >nul
if errorlevel 1 (
    start "" /B /MIN "%XAMPP%\apache\bin\httpd.exe"
) else (
    echo   ja estava rodando.
)

echo Subindo o MySQL...
tasklist /NH /FI "IMAGENAME eq mysqld.exe" | find /I "mysqld.exe" >nul
if errorlevel 1 (
    start "" /B /MIN "%XAMPP%\mysql\bin\mysqld.exe" --defaults-file="%XAMPP%\mysql\bin\my.ini" --standalone
) else (
    echo   ja estava rodando.
)

echo Abrindo os projetos no VS Code...
call code -n "C:\DEV\api_lingueto"
timeout /t 1 /nobreak >nul
call code -n "C:\DEV\app_inglesh"

echo Modo trabalho pronto.
endlocal
