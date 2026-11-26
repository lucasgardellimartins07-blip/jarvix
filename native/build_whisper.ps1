# Compila o reconhecimento de voz nativo do Jarvix (whisper.cpp + jarvix_whisper).
#
# SO NO AMBIENTE DE DESENVOLVIMENTO. Precisa de: git, CMake, Visual Studio
# Build Tools 2022 (C++ + Windows SDK) e, para a GPU, o Vulkan SDK.
# O usuario final NAO precisa de nada disso: recebe as DLLs prontas em
# jarvix\bin\whispercpp\ (o package.ps1 inclui a pasta).
#
# Build distribuivel (roda em qualquer PC x64 com Windows 10/11):
#   - GGML_NATIVE=OFF + GGML_CPU_ALL_VARIANTS: varias DLLs de CPU (SSE4.2, AVX,
#     AVX2, AVX-512...); o ggml escolhe a melhor para a CPU de quem executa.
#   - GGML_BACKEND_DL: cada backend e uma DLL carregada em tempo de execucao.
#     Sem driver Vulkan, a ggml-vulkan.dll simplesmente nao carrega e fica a CPU.
#
#   powershell -ExecutionPolicy Bypass -File native\build_whisper.ps1
#   powershell -ExecutionPolicy Bypass -File native\build_whisper.ps1 -NoVulkan
#   powershell -ExecutionPolicy Bypass -File native\build_whisper.ps1 -Cuda   (experimental, exige CUDA Toolkit)

param(
    [string]$Tag = "v1.9.6",
    [string]$Commit = "96ec4d9823e9d0211944172da35f9f29134af990",
    [string]$SourceDir = "",
    [switch]$NoVulkan,
    [switch]$Cuda
)

$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
$native = $PSScriptRoot
if (-not $SourceDir) { $SourceDir = Join-Path $native "_src\whisper.cpp" }
$buildDir = Join-Path $native "_build"
$outDir = Join-Path $root "jarvix\bin\whispercpp"

function Find-CMake {
    $cmd = Get-Command cmake -ErrorAction SilentlyContinue
    if ($cmd) { return $cmd.Source }
    $pkg = Join-Path $env:LOCALAPPDATA "Microsoft\WinGet\Packages"
    $found = Get-ChildItem $pkg -Recurse -Filter cmake.exe -ErrorAction SilentlyContinue | Select-Object -First 1
    if ($found) { return $found.FullName }
    throw "CMake nao encontrado. Instale com: winget install Kitware.CMake"
}

# 1. Codigo-fonte oficial, na tag e no commit fixados (reprodutivel).
if (-not (Test-Path (Join-Path $SourceDir "CMakeLists.txt"))) {
    Write-Host "Baixando whisper.cpp $Tag do repositorio oficial (ggml-org)..."
    git clone --depth 1 --branch $Tag https://github.com/ggml-org/whisper.cpp.git $SourceDir
}
$head = (git -C $SourceDir rev-parse HEAD).Trim()
if ($head -ne $Commit) {
    throw "whisper.cpp em $SourceDir esta no commit $head; esperado $Commit ($Tag)."
}

# 2. Configuracao.
$cmake = Find-CMake
$flags = @(
    "-DWHISPER_CPP_DIR=$SourceDir",
    "-DBUILD_SHARED_LIBS=ON",
    "-DGGML_NATIVE=OFF",
    "-DGGML_BACKEND_DL=ON",
    "-DGGML_CPU_ALL_VARIANTS=ON"
)
if (-not $NoVulkan) {
    if (-not $env:VULKAN_SDK) {
        $sdk = Get-ChildItem "C:\VulkanSDK" -Directory -ErrorAction SilentlyContinue | Sort-Object Name | Select-Object -Last 1
        if (-not $sdk) { throw "Vulkan SDK nao encontrado. Instale com: winget install KhronosGroup.VulkanSDK (ou use -NoVulkan)" }
        $env:VULKAN_SDK = $sdk.FullName
    }
    $env:PATH = "$env:VULKAN_SDK\Bin;$env:PATH"
    $flags += "-DGGML_VULKAN=ON"
}
if ($Cuda) { $flags += "-DGGML_CUDA=ON" }

Write-Host "Configurando ($($flags -join ' '))..."
& $cmake -S (Join-Path $native "whisper") -B $buildDir -G "Visual Studio 17 2022" -A x64 @flags
if ($LASTEXITCODE -ne 0) { throw "cmake (configuracao) falhou." }

Write-Host "Compilando (Release)..."
& $cmake --build $buildDir --config Release -j $env:NUMBER_OF_PROCESSORS
if ($LASTEXITCODE -ne 0) { throw "cmake (build) falhou." }

# 3. So as DLLs de execucao vao para o Jarvix.
if (Test-Path $outDir) { Remove-Item -Recurse -Force $outDir }
New-Item -ItemType Directory -Force $outDir | Out-Null
# parakeet.dll e outro modelo de ASR que o whisper.cpp compila junto; o Jarvix nao usa.
$dlls = Get-ChildItem $buildDir -Recurse -Filter *.dll |
    Where-Object { $_.FullName -match "\\Release\\" -and $_.Name -ne "parakeet.dll" }
foreach ($dll in $dlls) { Copy-Item $dll.FullName $outDir -Force }
Copy-Item (Join-Path $SourceDir "LICENSE") (Join-Path $outDir "LICENSE-whisper.cpp.txt") -Force

# Runtime do Visual C++ "app-local" (MSVCP140, VCRUNTIME140, VCOMP140 do OpenMP):
# a Microsoft permite distribuir estes arquivos da pasta VC\Redist junto com o
# aplicativo, e assim o usuario nao precisa instalar o VC++ Redistributable.
$vs = & "${env:ProgramFiles(x86)}\Microsoft Visual Studio\Installer\vswhere.exe" -products * -latest -property installationPath
$redist = Get-ChildItem (Join-Path $vs "VC\Redist\MSVC") -Directory | Where-Object { $_.Name -match "^\d" } |
    Sort-Object Name | Select-Object -Last 1
$runtime = @()
foreach ($sub in @("Microsoft.VC143.CRT", "Microsoft.VC143.OpenMP")) {
    $dir = Join-Path $redist.FullName "x64\$sub"
    if (-not (Test-Path $dir)) { throw "Runtime do VC++ nao encontrado em $dir" }
    Get-ChildItem $dir -Filter *.dll | Where-Object { $_.Name -match "^(msvcp140|vcruntime140|vcruntime140_1|vcomp140)\.dll$" } |
        ForEach-Object { Copy-Item $_.FullName $outDir -Force; $runtime += $_.Name }
}
Write-Host "Runtime VC++ app-local ($($redist.Name)): $($runtime -join ', ')"

$info = [ordered]@{
    whisper_cpp_tag = $Tag
    whisper_cpp_commit = $Commit
    flags = $flags
    vulkan_sdk = $env:VULKAN_SDK
    built_at = (Get-Date).ToString("s")
    vc_runtime = "$($redist.Name): $($runtime -join ', ')"
    dlls = ($dlls | ForEach-Object Name | Sort-Object -Unique)
}
$info | ConvertTo-Json | Set-Content -Encoding utf8 (Join-Path $outDir "build_info.json")
Write-Host "Pronto: $outDir"
Get-ChildItem $outDir | ForEach-Object { "  {0,-40} {1,8:N0} KB" -f $_.Name, ($_.Length / 1KB) }
