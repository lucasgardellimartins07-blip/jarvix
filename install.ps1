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
    [string]$Python = "",
    # Instala sem internet a partir de wheels\ (pacote gerado com package.ps1 -Offline).
    # Ligado sozinho se a pasta wheels\ existir.
    [switch]$Offline,
    # Pula a conferencia do MANIFEST.sha256 (nao recomendado).
    [switch]$SkipVerify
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

# ------------------------------------------------------------ integridade

$manifestFile = Join-Path $root "MANIFEST.sha256"
if ((Test-Path $manifestFile) -and -not $SkipVerify) {
    Write-Step "Conferindo a integridade do pacote"
    $bad = @()
    foreach ($line in [System.IO.File]::ReadAllLines($manifestFile)) {
        if ($line.Trim() -eq "") { continue }
        $hash, $rel = $line -split "  ", 2
        $file = Join-Path $root ($rel -replace "/", "\")
        if (-not (Test-Path -LiteralPath $file)) { $bad += "faltando: $rel"; continue }
        if ((Get-FileHash -LiteralPath $file -Algorithm SHA256).Hash.ToLower() -ne $hash) { $bad += "alterado: $rel" }
    }
    if ($bad.Count -gt 0) {
        $bad | Select-Object -First 10 | ForEach-Object { Write-Warn $_ }
        throw "O pacote esta incompleto ou corrompido ($($bad.Count) arquivo(s)). Baixe/extraia de novo."
    }
    Write-Ok "Todos os arquivos conferem com o MANIFEST.sha256."
}

$wheelDir = Join-Path $root "wheels"
if (Test-Path $wheelDir) { $Offline = $true }

# Caminhos longos: sem o suporte do Windows (desligado por padrao), nenhum
# caminho pode passar de 260 caracteres. O PyTorch tem arquivos com ~130
# caracteres dentro da .venv, entao a pasta do Jarvix tem de ser curta.
$longPaths = 0
try { $longPaths = (Get-ItemProperty "HKLM:\SYSTEM\CurrentControlSet\Control\FileSystem" -Name LongPathsEnabled -ErrorAction Stop).LongPathsEnabled } catch {}
$maxRoot = 100
if ($longPaths -ne 1 -and $root.Length -gt $maxRoot) {
    throw ("A pasta do Jarvix tem $($root.Length) caracteres ('$root'); sem o suporte a caminhos longos do " +
           "Windows o limite e $maxRoot. Extraia o pacote numa pasta curta, por exemplo C:\Jarvix, e rode de novo.")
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
    # Pacote com o instalador oficial do Python: instala so para este usuario
    # (sem administrador), sem mexer no PATH do sistema.
    $bundled = Get-ChildItem (Join-Path $root "installers") -Filter "python-3.11*-amd64.exe" -ErrorAction SilentlyContinue |
        Select-Object -First 1
    if ($bundled) {
        Write-Warn "Python nao encontrado; instalando o $($bundled.Name) que veio no pacote (so para este usuario)..."
        $proc = Start-Process $bundled.FullName -ArgumentList "/quiet InstallAllUsers=0 PrependPath=0 Include_launcher=0 Include_test=0" -Wait -PassThru
        if ($proc.ExitCode -ne 0) { throw "O instalador do Python falhou (codigo $($proc.ExitCode))." }
        $pyExe = Join-Path $env:LOCALAPPDATA "Programs\Python\Python311\python.exe"
    }
}
if ($null -eq $pyExe -or -not (Test-Path $pyExe)) {
    throw "Python nao encontrado. Instale com: winget install Python.Python.3.11 (ou use um pacote com installers\)."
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

# Offline: nada vem da internet, tudo de wheels\ (--no-index).
$pipSource = @()
if ($Offline) {
    if (-not (Test-Path $wheelDir)) { throw "-Offline pedido, mas a pasta wheels\ nao existe neste pacote." }
    $pipSource = @("--no-index", "--find-links", $wheelDir)
    Write-Ok "Instalacao offline: dependencias de $wheelDir"
}

Write-Step "Atualizando o pip"
& $venvPy -m pip install --upgrade pip setuptools wheel --quiet @pipSource
Assert-LastExit "Atualizacao do pip"
Write-Ok "pip atualizado."

# ------------------------------------------------------------ dependencias

Write-Step "Instalando o PyTorch (versao CPU)"
Write-Host "  A GPU desta maquina e AMD (sem CUDA). Usar o indice CPU evita" -ForegroundColor DarkGray
Write-Host "  baixar ~2.5 GB de pacotes NVIDIA que nunca seriam usados." -ForegroundColor DarkGray
if ($Offline) {
    $torchPins = @()
    if (Test-Path (Join-Path $root "requirements.lock")) {
        $torchPins = Get-Content (Join-Path $root "requirements.lock") | Where-Object { $_ -match "^(torch|torchaudio)==" }
    }
    if ($torchPins.Count -eq 0) { $torchPins = @("torch", "torchaudio") }
    & $venvPy -m pip install @torchPins @pipSource
} else {
    & $venvPy -m pip install torch torchaudio --index-url https://download.pytorch.org/whl/cpu
}
Assert-LastExit "Instalacao do PyTorch"
Write-Ok "PyTorch instalado."

Write-Step "Instalando as demais dependencias"
$lockFile = Join-Path $root "requirements.lock"
if (Test-Path $lockFile) {
    # Pacote gerado pelo package.ps1: as versoes exatas que foram testadas.
    & $venvPy -m pip install -r $lockFile @pipSource
} else {
    & $venvPy -m pip install -r (Join-Path $root "requirements.txt") @pipSource
}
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
    if ($Offline) {
        # Sem internet: so confere se os modelos que vieram no pacote bastam.
        & $venvPy (Join-Path $root "tools\warmup.py") --verificar
    } else {
        & $venvPy (Join-Path $root "tools\warmup.py")
    }
    Assert-LastExit "Preparacao dos modelos"
    Write-Ok "Modelos prontos."
}

# ------------------------------------------------------ hardware (voz/GPU)

# O reconhecimento nativo (whisper.cpp) vem pronto em jarvix\bin\whispercpp:
# nada de CMake, Visual Studio, Vulkan SDK ou CUDA nesta maquina. A GPU so e
# usada se o driver tiver Vulkan e ela for medida mais rapida que a CPU;
# senao fica a CPU, sem configuracao manual.
Write-Step "Verificando o hardware do reconhecimento de voz"
if (-not (Test-Path (Join-Path $root "jarvix\bin\whispercpp\jarvix_whisper.dll"))) {
    Write-Warn "jarvix\bin\whispercpp nao veio no pacote: o reconhecimento de voz NAO vai funcionar."
    Write-Warn "Use um pacote gerado pelo package.ps1 (ou rode native\build_whisper.ps1 no desenvolvimento)."
} else {
    & $venvPy (Join-Path $root "tools\hardware_check.py")
    if ($LASTEXITCODE -ne 0) {
        Write-Warn "Nao consegui verificar o hardware; o Jarvix decide sozinho ao iniciar."
    } else {
        Write-Ok "Hardware verificado (o resultado da medicao fica guardado em models\whispercpp)."
    }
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

  1. Conferir o microfone (o Jarvix usa o padrao do Windows):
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
