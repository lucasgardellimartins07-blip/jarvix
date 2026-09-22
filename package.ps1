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
      models/    ~700 MB que o install.ps1 rebaixa em ~30s. Use
                 -IncludeModels se o outro PC tiver internet ruim.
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
$excluir = @(".venv", "logs", "__pycache__", ".git")
$excluirArquivos = @("settings.local.yaml")
if (-not $IncludeModels) { $excluir += "models" }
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

    # __pycache__ e .pyc espalhados pelas subpastas
    Get-ChildItem $staging -Recurse -Force -Directory -Filter "__pycache__" -ErrorAction SilentlyContinue |
        Remove-Item -Recurse -Force
    Get-ChildItem $staging -Recurse -Force -File -Filter "*.pyc" -ErrorAction SilentlyContinue |
        Remove-Item -Force

    foreach ($arquivo in $excluirArquivos) {
        Get-ChildItem $staging -Recurse -Force -File -Filter $arquivo -ErrorAction SilentlyContinue |
            Remove-Item -Force
    }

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
       - config\settings.yaml  -> audio.input_device (o microfone de la)
       - config\commands.yaml  -> caminhos do XAMPP e das pastas do VS Code
       - .venv\Scripts\python tools\enroll.py --name seu-nome
"@
} finally {
    Remove-Item $staging -Recurse -Force -ErrorAction SilentlyContinue
}
