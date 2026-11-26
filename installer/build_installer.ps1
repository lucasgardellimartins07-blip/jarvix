# Gera o instalador do Jarvix: installer\_saida\Jarvix-Setup-<versao>-x64.exe
#
# SO NO PC DE DESENVOLVIMENTO. Precisa de:
#   - .venv do Jarvix funcionando (as versoes dela sao as que vao no instalador)
#   - jarvix\bin\whispercpp (native\build_whisper.ps1) e os modelos em models\
#   - Visual Studio Build Tools 2022 (C++), para o Jarvix.exe e o runtime VC++
#   - Inno Setup 6 (winget install JRSoftware.InnoSetup)
#   - internet so na 1a vez (Python embeddable e wheels vao para installer\_cache)
#
#   powershell -ExecutionPolicy Bypass -File installer\build_installer.ps1
#   powershell -ExecutionPolicy Bypass -File installer\build_installer.ps1 -SkipPrepare   (so recompila o .exe)
#
# A versao vem de jarvix\__init__.py (__version__).

param(
    [switch]$SkipPrepare
)

$ErrorActionPreference = "Stop"
$installer = $PSScriptRoot
$root = Split-Path -Parent $installer
$build = Join-Path $installer "_build\Jarvix"
$venvPy = Join-Path $root ".venv\Scripts\python.exe"

function Step($t) { Write-Host "`n=== $t ===" -ForegroundColor Cyan }

# ---------------------------------------------------------------- versao
$version = (& $venvPy -c "import sys; sys.path.insert(0, r'$root'); import jarvix; print(jarvix.__version__)").Trim()
if ($version -notmatch '^(\d+)\.(\d+)\.(\d+)') { throw "Versao invalida em jarvix\__init__.py: $version" }
$numeric = "$($Matches[1]).$($Matches[2]).$($Matches[3]).0"
Write-Host "Jarvix $version ($numeric)"

# ----------------------------------------------------------- ferramentas
$vswhere = "${env:ProgramFiles(x86)}\Microsoft Visual Studio\Installer\vswhere.exe"
$vs = & $vswhere -products * -latest -requires Microsoft.VisualStudio.Component.VC.Tools.x86.x64 -property installationPath
if (-not $vs) { throw "Visual Studio Build Tools com C++ nao encontrado." }
$vcvars = Join-Path $vs "VC\Auxiliary\Build\vcvars64.bat"
# O vcvars64.bat procura o vswhere.exe no PATH (sem isto ele avisa, mas compila).
$env:PATH = "${env:ProgramFiles(x86)}\Microsoft Visual Studio\Installer;$env:PATH"
$redist = (Get-ChildItem (Join-Path $vs "VC\Redist\MSVC") -Directory | Where-Object Name -match "^\d" |
    Sort-Object Name | Select-Object -Last 1).FullName + "\x64"
$iscc = @("$env:LOCALAPPDATA\Programs\Inno Setup 6\ISCC.exe", "${env:ProgramFiles(x86)}\Inno Setup 6\ISCC.exe") |
    Where-Object { Test-Path $_ } | Select-Object -First 1
if (-not $iscc) { throw "Inno Setup 6 nao encontrado (winget install JRSoftware.InnoSetup)." }

# --------------------------------------------------------------- arvore
if (-not $SkipPrepare) {
    Step "Montando a arvore de instalacao"
    $env:PYTHONIOENCODING = "utf-8"
    $env:PIP_DISABLE_PIP_VERSION_CHECK = "1"
    & $venvPy (Join-Path $installer "prepare_build.py") --vs-redist $redist --version $version
    if ($LASTEXITCODE -ne 0) { throw "prepare_build.py falhou." }
}

# ------------------------------------------------------------- Jarvix.exe
Step "Compilando o Jarvix.exe"
$launcher = Join-Path $installer "launcher"
$ico = Join-Path $root "assets\jarvix.ico"
if (-not (Test-Path $ico)) { & $venvPy (Join-Path $root "tools\make_icon.py") }
Copy-Item $ico (Join-Path $launcher "jarvix.ico") -Force
$obj = Join-Path $installer "_build\launcher"
New-Item -ItemType Directory -Force $obj | Out-Null
$cmd = "call `"$vcvars`" >nul && cd /d `"$launcher`" && rc /nologo /fo `"$obj\launcher.res`" launcher.rc && " +
       "cl /nologo /O2 /MT /W3 /DUNICODE /D_UNICODE /Fo`"$obj\\`" launcher.c `"$obj\launcher.res`" user32.lib shell32.lib " +
       "/link /SUBSYSTEM:WINDOWS /OUT:`"$build\Jarvix.exe`""
cmd /c $cmd
if ($LASTEXITCODE -ne 0 -or -not (Test-Path "$build\Jarvix.exe")) { throw "Compilacao do Jarvix.exe falhou." }

# ------------------------------------------------------------- instalador
Step "Gerando o instalador (Inno Setup; a compressao leva alguns minutos)"
$out = Join-Path $installer "_saida"
& $iscc /Q "/DAppVersion=$version" "/DAppVersionNumeric=$numeric" "/DSourceDir=$build" "/DOutputDir=$out" (Join-Path $installer "jarvix.iss")
if ($LASTEXITCODE -ne 0) { throw "ISCC falhou." }
$exe = Join-Path $out "Jarvix-Setup-$version-x64.exe"
$hash = (Get-FileHash $exe -Algorithm SHA256).Hash.ToLower()
"$hash  $(Split-Path -Leaf $exe)" | Set-Content -Encoding ascii "$exe.sha256"
Write-Host ("`nPronto: {0} ({1:N0} MB)`nSHA-256: {2}" -f $exe, ((Get-Item $exe).Length / 1MB), $hash) -ForegroundColor Green
