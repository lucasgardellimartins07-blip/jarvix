# Roda DENTRO do Windows Sandbox (jarvix.wsb), num Windows limpo, sem rede e
# sem GPU. Usa o instalador Jarvix-Setup-*.exe e o mesmo teste do
# installer\testar_instalador.ps1 (copie os dois para C:\JarvixPacote).
# Resultado em C:\JarvixTeste\ (copie para fora antes de fechar o Sandbox).

$ErrorActionPreference = "Continue"
New-Item -ItemType Directory -Force C:\JarvixTeste | Out-Null
Start-Transcript -Path C:\JarvixTeste\resultado_sandbox.txt -Force | Out-Null

Write-Host "== Ambiente (esperado: sem Python, sem VC++ Redistributable, sem rede)"
"Windows: " + (Get-CimInstance Win32_OperatingSystem).Caption + " " + [Environment]::OSVersion.Version
"Adaptadores de rede ativos: " + ((Get-NetAdapter -ErrorAction SilentlyContinue | Where-Object Status -eq "Up").Count)
"python no PATH: " + [bool](Get-Command python -ErrorAction SilentlyContinue | Where-Object Source -notlike "*WindowsApps*")
"msvcp140.dll no sistema: " + (Test-Path "C:\Windows\System32\msvcp140.dll")

$setup = Get-ChildItem C:\JarvixPacote -Filter "Jarvix-Setup-*.exe" | Select-Object -First 1
Copy-Item C:\JarvixPacote\testar_instalador.ps1 C:\JarvixTeste\ -Force
# Pasta com espaco e acento, curta o bastante para o limite sem caminhos longos.
powershell -ExecutionPolicy Bypass -File C:\JarvixTeste\testar_instalador.ps1 -Setup $setup.FullName -Dir "C:\Testes Instala$([char]0x00E7)$([char]0x00E3)o\Jarvix"
"testar_instalador codigo de saida (0 = tudo ok): $LASTEXITCODE"

Stop-Transcript | Out-Null
Write-Host "`nResultado em C:\JarvixTeste\resultado_sandbox.txt"
