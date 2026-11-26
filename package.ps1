<#
.SYNOPSIS
    Empacota o Jarvix num .zip para levar a outro PC.

.DESCRIPTION
    Deixa de fora o que NAO e portatil ou nao deve viajar:

      .venv/     tem caminhos absolutos da maquina de origem no pyvenv.cfg.
                 Copiada, ela nao funciona -- e ocupa ~2 GB a toa. O
                 install.ps1 recria em poucos minutos.
      voices/    sao dados biometricos da sua voz. Nao saem daqui sem
                 voce pedir explicitamente com -IncludeVoices.
      models/    ~10 GB nesta maquina (todos os modelos da avaliacao). Com
                 -IncludeModels vao SO os essenciais (~0,9 GB): whisper.cpp
                 large-v3-turbo q4_0 (GPU), small q8_0 e q5_0 (CPU) e a voz
                 Piper pt_BR-cadu-medium. O turbo q4_0 nao e publicado pelo
                 repositorio oficial: sem -IncludeModels o outro PC fica sem
                 ele e usa a CPU. -AllModels leva a pasta inteira.
      logs/, __pycache__/, *.pyc

.EXAMPLE
    .\package.ps1
    .\package.ps1 -IncludeModels           # leva os modelos junto
    .\package.ps1 -Output D:\jarvix.zip
#>
# Sem binding posicional de proposito. Com ele, esquecer o hifen em
# "-IncludeModels" faria a palavra virar o NOME DO ARQUIVO de saida,
# em silencio, e o switch continuaria desligado. Assim o PowerShell
# recusa o argumento e diz o que esta errado.
[CmdletBinding(PositionalBinding = $false)]
param(
    [string]$Output = "",
    [switch]$IncludeModels,
    [switch]$AllModels,
    # Instalacao sem internet: leva as dependencias Python (wheels) no pacote.
    [switch]$Offline,
    # Instalador oficial do Python 3.11 (python-3.11.x-amd64.exe) para levar junto.
    [string]$PythonInstaller = "",
    [switch]$IncludeVoices
)

$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $MyInvocation.MyCommand.Definition
if ($Output -eq "") {
    $Output = Join-Path (Split-Path -Parent $root) ("jarvix-" + (Get-Date -Format "yyyy-MM-dd") + ".zip")
}
if (-not $Output.ToLower().EndsWith(".zip")) { $Output = "$Output.zip" }
# So completa com o diretorio atual se o caminho for relativo. Fazer o
# Join-Path com um caminho ja absoluto geraria um caminho invalido, com
# duas letras de unidade emendadas.
if (-not [System.IO.Path]::IsPathRooted($Output)) {
    $Output = Join-Path (Get-Location).Path $Output
}

# O settings.local.yaml existe justamente para guardar o que e especifico
# desta maquina. Levar junto sabotaria a instalacao do outro lado.
# util.txt (anotacoes pessoais) e as pastas de editor tambem nao viajam.
$excluir = @(".venv", "logs", "__pycache__", ".git", "browser_profile", "util.txt", ".vscode", ".idea",
             "diagnostico_jarvix.json", "wheels", "installers", "MANIFEST.sha256", "requirements.lock")
$excluirArquivos = @("settings.local.yaml")
# models/ nunca vai inteira, exceto com -AllModels: os essenciais sao copiados abaixo.
if (-not $AllModels) { $excluir += "models" }
$modelosEssenciais = @(
    "whispercpp\ggml-large-v3-turbo-q4_0.bin",
    "whispercpp\ggml-small-q8_0.bin",
    "whispercpp\ggml-small-q5_0.bin",
    "piper\pt_BR-cadu-medium.onnx",
    "piper\pt_BR-cadu-medium.onnx.json",
    "piper\pt_BR-cadu-medium.MODEL_CARD.txt"
)
if (-not $IncludeVoices) { $excluir += "voices" }

Write-Host "`nEmpacotando o Jarvix" -ForegroundColor Cyan
Write-Host "  origem:  $root"
Write-Host "  destino: $Output"
Write-Host "  fora:    $($excluir -join ', ')" -ForegroundColor DarkGray

$staging = Join-Path $env:TEMP ("jarvix-pack-" + [guid]::NewGuid().ToString("N").Substring(0, 8))
New-Item -ItemType Directory -Path $staging | Out-Null

try {
    Get-ChildItem $root -Force | Where-Object { $excluir -notcontains $_.Name } | ForEach-Object {
        Copy-Item $_.FullName -Destination $staging -Recurse -Force
    }

    if ($IncludeModels -and -not $AllModels) {
        foreach ($rel in $modelosEssenciais) {
            $src = Join-Path (Join-Path $root "models") $rel
            if (-not (Test-Path $src)) { Write-Warning "Modelo essencial ausente: models\$rel"; continue }
            $dst = Join-Path (Join-Path $staging "models") $rel
            New-Item -ItemType Directory -Force (Split-Path -Parent $dst) | Out-Null
            Copy-Item $src $dst -Force
        }
    }

    # Codigo-fonte e build intermediario do whisper.cpp: so o desenvolvimento
    # precisa. As DLLs prontas ficam em jarvix\bin\whispercpp e vao no pacote.
    foreach ($dev in @("native\_build", "native\_src")) {
        $path = Join-Path $staging $dev
        if (Test-Path $path) { Remove-Item $path -Recurse -Force }
    }
    # Gravacoes do conjunto de testes: sao a SUA voz (dado biometrico).
    # Nunca vao no pacote; o roteiro (bench/roteiros) vai.
    Get-ChildItem (Join-Path $staging "bench") -Directory -Filter "dataset*" -ErrorAction SilentlyContinue |
        Remove-Item -Recurse -Force
    if (-not (Test-Path (Join-Path $staging "jarvix\bin\whispercpp\jarvix_whisper.dll"))) {
        Write-Warning "jarvix\bin\whispercpp ausente: gere com native\build_whisper.ps1 antes de empacotar."
    }

    # __pycache__ e .pyc espalhados pelas subpastas
    Get-ChildItem $staging -Recurse -Force -Directory -Filter "__pycache__" -ErrorAction SilentlyContinue |
        Remove-Item -Recurse -Force
    Get-ChildItem $staging -Recurse -Force -File -Filter "*.pyc" -ErrorAction SilentlyContinue |
        Remove-Item -Force

    foreach ($arquivo in $excluirArquivos) {
        Get-ChildItem $staging -Recurse -Force -File -Filter $arquivo -ErrorAction SilentlyContinue |
            Remove-Item -Force
    }

    if ($Offline) {
        # Wheels para Windows x64 / CPython 3.11, baixados AGORA (no PC de
        # desenvolvimento). O torch vem do indice CPU (sem pacotes NVIDIA).
        $wheels = Join-Path $staging "wheels"
        New-Item -ItemType Directory -Force $wheels | Out-Null
        $venvPy = Join-Path $root ".venv\Scripts\python.exe"
        # Versoes EXATAS da .venv validada (requirements.lock), nao as mais
        # novas do indice: o pacote instala o que foi testado.
        $lock = Join-Path $staging "requirements.lock"
        # pip list --format=freeze: nome==versao ate para o que foi instalado de
        # um arquivo local (o pip freeze escreveria "piper-tts @ file:///...").
        $frozen = & $venvPy -m pip list --format=freeze --exclude-editable --exclude pip --exclude setuptools --exclude wheel
        if ($LASTEXITCODE -ne 0) { throw "pip freeze falhou." }
        [System.IO.File]::WriteAllLines($lock, ($frozen | Where-Object { $_ -match "==" }))
        $torchLines = $frozen | Where-Object { $_ -match "^(torch|torchaudio)==" }
        $otherLock = Join-Path $env:TEMP ("jarvix-lock-" + [guid]::NewGuid().ToString("N") + ".txt")
        [System.IO.File]::WriteAllLines($otherLock, ($frozen | Where-Object { $_ -match "==" -and $_ -notmatch "^(torch|torchaudio)==" }))
        # A .venv de desenvolvimento e Windows x64 / CPython 3.11, a mesma plataforma
        # do alvo. "pip wheel" pega os wheels publicados e, para versoes que so
        # existem como codigo-fonte (ex.: soupsieve 4.0.1), gera o wheel aqui.
        $common = @("--no-deps", "-w", $wheels, "--quiet")
        & $venvPy -m pip wheel @torchLines --index-url https://download.pytorch.org/whl/cpu @common
        if ($LASTEXITCODE -ne 0) { throw "pip wheel (torch) falhou." }
        # pip/setuptools/wheel tambem nas versoes da .venv validada.
        $tools = & $venvPy -m pip list --format=freeze | Where-Object { $_ -match "^(pip|setuptools|wheel)==" }
        & $venvPy -m pip wheel -r $otherLock @tools @common
        if ($LASTEXITCODE -ne 0) { throw "pip wheel (requirements.lock) falhou." }
        Remove-Item $otherLock -Force
        Write-Host "  wheels: $((Get-ChildItem $wheels).Count) arquivos" -ForegroundColor DarkGray
    }
    if ($PythonInstaller -ne "") {
        if (-not (Test-Path $PythonInstaller)) { throw "Instalador do Python nao encontrado: $PythonInstaller" }
        $inst = Join-Path $staging "installers"
        New-Item -ItemType Directory -Force $inst | Out-Null
        Copy-Item $PythonInstaller $inst -Force
    }

    # Integridade: SHA-256 de cada arquivo (o install.ps1 confere antes de instalar).
    $manifest = Join-Path $staging "MANIFEST.sha256"
    $lines = Get-ChildItem $staging -Recurse -File | Where-Object { $_.FullName -ne $manifest } | ForEach-Object {
        $rel = $_.FullName.Substring($staging.Length + 1).Replace("\", "/")
        "{0}  {1}" -f (Get-FileHash $_.FullName -Algorithm SHA256).Hash.ToLower(), $rel
    }
    [System.IO.File]::WriteAllLines($manifest, $lines)

    if (Test-Path $Output) { Remove-Item $Output -Force }
    Compress-Archive -Path (Join-Path $staging "*") -DestinationPath $Output -CompressionLevel Optimal

    $mb = [math]::Round((Get-Item $Output).Length / 1MB, 1)
    Write-Host "`n  Pronto: $Output ($mb MB)" -ForegroundColor Green
    Write-Host @"

No outro PC:

  1. Instale o Python 3.11 (se ainda nao tiver):
       winget install Python.Python.3.11

  2. Extraia o zip e, DE DENTRO da pasta extraida:
       powershell -ExecutionPolicy Bypass -File install.ps1 -Autostart -Shortcuts

  3. Reconfigure o que e especifico daquela maquina:
       - Configuracoes do Windows -> Som > Entrada (o microfone padrao de la)
       - config\commands.yaml  -> caminhos do XAMPP e das pastas do VS Code
       - .venv\Scripts\python tools\enroll.py --name seu-nome
"@
} finally {
    Remove-Item $staging -Recurse -Force -ErrorAction SilentlyContinue
}
