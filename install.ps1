<#
.SYNOPSIS
    Instala o Jarvix: cria a .venv, instala as dependências e baixa os modelos.

.EXAMPLE
    .\install.ps1
    .\install.ps1 -Autostart          # e ainda liga junto com o Windows
    .\install.ps1 -SkipModels         # sem baixar os ~700 MB de modelos agora
    .\install.ps1 -RemoveAutostart    # tira do inicializar
#>
param(
    [switch]$Autostart,
    [switch]$RemoveAutostart,
    [switch]$SkipModels,
    [switch]$Shortcuts,
    [string]$Python = ""
)

$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $MyInvocation.MyCommand.Definition
$venvPy = Join-Path $root ".venv\Scripts\python.exe"
$venvPyw = Join-Path $root ".venv\Scripts\pythonw.exe"
$startupLink = Join-Path ([Environment]::GetFolderPath('Startup')) "Jarvix.lnk"
$iconPath = Join-Path $root "assets\jarvix.ico"

function New-JarvixShortcut($linkPath, $description) {
    $shell = New-Object -ComObject WScript.Shell
    $sc = $shell.CreateShortcut($linkPath)
    $sc.TargetPath = $venvPyw
    $sc.Arguments = "-m jarvix"
    $sc.WorkingDirectory = $root
    $sc.Description = $description
    if (Test-Path $iconPath) { $sc.IconLocation = "$iconPath,0" }
    $sc.Save()
}

function Write-Step($text) { Write-Host "`n=== $text ===" -ForegroundColor Cyan }
function Write-Ok($text) { Write-Host "  $text" -ForegroundColor Green }
function Write-Warn($text) { Write-Host "  $text" -ForegroundColor Yellow }

function Assert-LastExit($what) {
    if ($LASTEXITCODE -ne 0) { throw "$what falhou (codigo $LASTEXITCODE)." }
}

# --------------------------------------------------------------- autostart

if ($RemoveAutostart) {
    if (Test-Path $startupLink) {
        Remove-Item $startupLink -Force
        Write-Ok "Removido do inicializar do Windows."
    } else {
        Write-Warn "Nao estava no inicializar."
    }
    exit 0
}

# ------------------------------------------------------------------ python

Write-Step "Procurando o Python"

$candidates = @()
if ($Python -ne "") { $candidates += $Python }
$candidates += Join-Path $env:LOCALAPPDATA "Programs\Python\Python311\python.exe"
$candidates += "C:\Program Files\Python311\python.exe"
$candidates += Join-Path $env:LOCALAPPDATA "Programs\Python\Python312\python.exe"

$pyExe = $null
foreach ($candidate in $candidates) {
    if (Test-Path $candidate) { $pyExe = $candidate; break }
}
if ($null -eq $pyExe) {
    $cmd = Get-Command python -ErrorAction SilentlyContinue
    # O stub da Microsoft Store se chama python.exe mas nao e um Python de verdade.
    if ($cmd -and $cmd.Source -notlike "*WindowsApps*") { $pyExe = $cmd.Source }
}
if ($null -eq $pyExe) {
    throw "Python nao encontrado. Instale com: winget install Python.Python.3.11"
}

$version = & $pyExe -c "import sys; print('%d.%d' % sys.version_info[:2])"
Assert-LastExit "Consulta da versao do Python"
Write-Ok "Python $version em $pyExe"
if ($version -notin @("3.10", "3.11", "3.12")) {
    Write-Warn "Testado no 3.11. Em outras versoes alguma dependencia pode nao ter wheel pronto."
}

# -------------------------------------------------------------------- venv

Write-Step "Criando o ambiente virtual"

# Existir o python.exe nao basta. Uma .venv copiada de outro PC (pendrive,
# zip, backup) traz o executavel, mas o pyvenv.cfg aponta para o Python da
# maquina de origem -- com o nome de usuario dela. Aqui isso nao existe, e a
# .venv esta morta. Testar de verdade evita um erro confuso la no pip.
$venvOk = $false
if (Test-Path $venvPy) {
    try {
        & $venvPy -c "import sys" 2>$null | Out-Null
        $venvOk = ($LASTEXITCODE -eq 0)
    } catch {
        $venvOk = $false
    }
    if (-not $venvOk) {
        Write-Warn "A .venv encontrada nao funciona nesta maquina (veio de outro PC?)."
        Write-Warn "Apagando e recriando do zero."
        Remove-Item (Join-Path $root ".venv") -Recurse -Force
    }
}

if ($venvOk) {
    Write-Ok ".venv ja existe e funciona, reaproveitando."
} else {
    & $pyExe -m venv (Join-Path $root ".venv")
    Assert-LastExit "Criacao da .venv"
    Write-Ok ".venv criada."
}

Write-Step "Atualizando o pip"
& $venvPy -m pip install --upgrade pip setuptools wheel --quiet
Assert-LastExit "Atualizacao do pip"
Write-Ok "pip atualizado."

# ------------------------------------------------------------ dependencias

Write-Step "Instalando o PyTorch (versao CPU)"
Write-Host "  A GPU desta maquina e AMD (sem CUDA). Usar o indice CPU evita" -ForegroundColor DarkGray
Write-Host "  baixar ~2.5 GB de pacotes NVIDIA que nunca seriam usados." -ForegroundColor DarkGray
& $venvPy -m pip install torch torchaudio --index-url https://download.pytorch.org/whl/cpu
Assert-LastExit "Instalacao do PyTorch"
Write-Ok "PyTorch instalado."

Write-Step "Instalando as demais dependencias"
& $venvPy -m pip install -r (Join-Path $root "requirements.txt")
Assert-LastExit "Instalacao das dependencias"
Write-Ok "Dependencias instaladas."

foreach ($dir in @("logs", "voices", "models")) {
    $path = Join-Path $root $dir
    if (-not (Test-Path $path)) { New-Item -ItemType Directory -Path $path | Out-Null }
}

# ----------------------------------------------------------------- modelos

if ($SkipModels) {
    Write-Warn "Modelos nao baixados (-SkipModels). O primeiro comando vai demorar."
} else {
    Write-Step "Baixando os modelos (~700 MB, so na primeira vez)"
    & $venvPy (Join-Path $root "tools\warmup.py")
    Assert-LastExit "Download dos modelos"
    Write-Ok "Modelos prontos."
}

# --------------------------------------------------------------- autostart

Write-Step "Gerando o icone"
& $venvPy (Join-Path $root "tools\make_icon.py")
Assert-LastExit "Geracao do icone"

if ($Autostart) {
    Write-Step "Configurando o inicializar do Windows"
    New-JarvixShortcut $startupLink "Jarvix - assistente de voz"
    Write-Ok "Vai iniciar junto com o Windows (pythonw = sem janela de console)."
}

if ($Shortcuts) {
    Write-Step "Criando o atalho do Menu Iniciar"
    $startMenu = Join-Path ([Environment]::GetFolderPath('Programs')) "Jarvix.lnk"
    New-JarvixShortcut $startMenu "Jarvix - assistente de voz"
    Write-Ok "Procure por 'Jarvix' no Menu Iniciar."
    Write-Host "  Para fixar na barra de tarefas ou mandar para a area de" -ForegroundColor DarkGray
    Write-Host "  trabalho, clique com o botao direito nele no Menu Iniciar." -ForegroundColor DarkGray
}

# ------------------------------------------------------------------- final

Write-Host "`n============================================================" -ForegroundColor Green
Write-Host " Jarvix instalado." -ForegroundColor Green
Write-Host "============================================================" -ForegroundColor Green
Write-Host @"

Proximos passos:

  1. Escolher o microfone:
       .venv\Scripts\python tools\list_devices.py

  2. Escolher a voz:
       .venv\Scripts\python tools\list_voices.py

  3. Cadastrar a sua voz:
       .venv\Scripts\python tools\enroll.py --name seu-nome

  4. Testar sem microfone:
       .venv\Scripts\python -m jarvix --simulate "que horas sao"

  5. Rodar vendo tudo que ele ouve:
       jarvix_debug.bat

  Para rodar na bandeja do sistema: start_jarvix.bat
"@
