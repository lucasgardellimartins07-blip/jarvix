# Testa o instalador de ponta a ponta NESTE PC (instala, usa, atualiza,
# desinstala, reinstala). Usa uma pasta com espaco e acento.
#
#   powershell -ExecutionPolicy Bypass -File installer\testar_instalador.ps1
#
# Cria e depois remove %LOCALAPPDATA%\Jarvix (so se ele nao existia antes).

param(
    [string]$Setup = "",
    [string]$Dir = "C:\DEV\Teste Instala$([char]0x00E7)$([char]0x00E3)o\Jarvix Alpha"
)

$ErrorActionPreference = "Stop"
$installer = $PSScriptRoot
if (-not $Setup) { $Setup = Get-ChildItem (Join-Path $installer "_saida") -Filter "Jarvix-Setup-*.exe" | Sort-Object LastWriteTime | Select-Object -Last 1 -ExpandProperty FullName }
$data = Join-Path $env:LOCALAPPDATA "Jarvix"
$dataExisted = Test-Path $data
$results = New-Object System.Collections.ArrayList
$py = Join-Path $Dir "runtime\python.exe"

function Check($name, [bool]$ok, $detail = "") {
    $null = $results.Add([pscustomobject]@{ Teste = $name; Resultado = $(if ($ok) { "ok" } else { "FALHOU" }); Detalhe = $detail })
    Write-Host ("  [{0}] {1} {2}" -f $(if ($ok) { "ok" } else { "XX" }), $name, $detail) -ForegroundColor $(if ($ok) { "Green" } else { "Red" })
}

function Install-Jarvix() {
    $p = Start-Process $Setup -ArgumentList "/VERYSILENT", "/SUPPRESSMSGBOXES", "/NORESTART", "/CURRENTUSER", "/DIR=`"$Dir`"", "/TASKS=`"desktopicon`"" -Wait -PassThru
    return $p.ExitCode
}

function Uninstall-Jarvix() {
    $un = Join-Path $Dir "unins000.exe"
    if (-not (Test-Path $un)) { return -1 }
    $p = Start-Process $un -ArgumentList "/VERYSILENT", "/SUPPRESSMSGBOXES", "/NORESTART" -Wait -PassThru
    Start-Sleep -Seconds 3   # o desinstalador termina num processo filho
    return $p.ExitCode
}

function Run-Py($argsList) {
    # Python escreve no stderr (unittest, avisos); no PowerShell 5.1 isso viraria
    # exceção com ErrorActionPreference = Stop.
    $old = $ErrorActionPreference
    $ErrorActionPreference = "Continue"
    $out = & $py @argsList 2>&1 | ForEach-Object { "$_" } | Out-String
    $code = $LASTEXITCODE
    $ErrorActionPreference = $old
    return @{ Code = $code; Out = $out }
}

function Wait-Mutex([bool]$present, [int]$seconds) {
    for ($i = 0; $i -lt $seconds; $i++) {
        $r = (Run-Py @("-c", "from jarvix.single_instance import is_running; print(is_running())")).Out
        if (("$r".Trim() -eq "True") -eq $present) { return $true }
        Start-Sleep -Seconds 1
    }
    return $false
}

Write-Host "Instalador: $Setup ($([math]::Round((Get-Item $Setup).Length / 1MB)) MB)"
Write-Host "Pasta: $Dir ($($Dir.Length) caracteres)"

Write-Host "`n== 1. Instalacao silenciosa"
$t0 = Get-Date
$code = Install-Jarvix
Check "instalador terminou" ($code -eq 0) "codigo $code em $([int]((Get-Date) - $t0).TotalSeconds) s"
Check "Jarvix.exe instalado" (Test-Path (Join-Path $Dir "Jarvix.exe"))
Check "Python privado instalado" (Test-Path $py)
Check "modelos instalados" ((Get-ChildItem (Join-Path $Dir "models") -Recurse -File).Count -ge 6)
$menu = Join-Path ([Environment]::GetFolderPath("Programs")) "Jarvix"
Check "atalhos do menu Iniciar" ((Get-ChildItem $menu -Filter *.lnk -ErrorAction SilentlyContinue).Count -ge 4) $menu
Check "atalho na area de trabalho" (Test-Path (Join-Path ([Environment]::GetFolderPath("Desktop")) "Jarvix.lnk"))
$reg = Get-ChildItem "HKCU:\Software\Microsoft\Windows\CurrentVersion\Uninstall" | Get-ItemProperty | Where-Object { $_.DisplayName -like "Jarvix*" }
Check "registro de desinstalacao" ($null -ne $reg) "$($reg.DisplayName) $($reg.DisplayVersion)"
$sizeMb = [math]::Round((Get-ChildItem $Dir -Recurse -File | Measure-Object Length -Sum).Sum / 1MB)
Check "espaco ocupado" $true "$sizeMb MB"

Write-Host "`n== 2. Validacao com o Python instalado"
Push-Location (Join-Path $Dir "app")
$env:PYTHONIOENCODING = "utf-8"
$r = Run-Py @("tools\warmup.py", "--verificar"); Check "modelos conferem (SHA-256)" ($r.Code -eq 0) ($r.Out -split "`n" | Select-String "FALTA|corromp" | Out-String).Trim()
$r = Run-Py @("tools\offline_check.py"); Check "offline_check GPU/auto" ($r.Out -match "TUDO OK") ((($r.Out -split "`n") | Select-String "Perfil") -join "").Trim()
$r = Run-Py @("tools\offline_check.py", "--device", "cpu"); Check "offline_check CPU" ($r.Out -match "TUDO OK")
$r = Run-Py @("-m", "unittest", "discover", "-s", "tests"); Check "testes automatizados" ($r.Out -match "(?m)^OK") (($r.Out -split "`n" | Select-String "^Ran|^OK|FAILED") -join " ").Trim()
Check "dados do usuario em LOCALAPPDATA" (Test-Path (Join-Path $data "config\commands.yaml")) $data
Pop-Location

Write-Host "`n== 3. Inicio pelo atalho e encerramento"
Start-Process (Join-Path $Dir "Jarvix.exe") -WorkingDirectory $Dir
Check "assistente abriu (instancia unica ativa)" (Wait-Mutex $true 30)
$logFile = Join-Path $data "logs\jarvix.log"
$ready = $false
for ($i = 0; $i -lt 90 -and -not $ready; $i++) {
    if ((Test-Path $logFile) -and (Select-String -Path $logFile -Pattern "ouvindo|Tudo pronto" -Quiet)) { $ready = $true } else { Start-Sleep -Seconds 1 }
}
Check "modelos carregados e ouvindo (log)" $ready
$backend = if (Test-Path $logFile) { (Select-String -Path $logFile -Pattern "Reconhecimento: whisper.cpp" | Select-Object -Last 1).Line } else { "" }
Check "backend registrado no log" ([bool]$backend) "$backend".Trim()
$null = Run-Py @("-c", "from jarvix.single_instance import request_stop; print(request_stop())")
Check "encerrou pelo pedido de parada" (Wait-Mutex $false 20)

Write-Host "`n== 4. Atualizacao preservando a configuracao"
$local = Join-Path $data "config\settings.local.yaml"
Set-Content -Path $local -Value "activation:`n  word: Orion`nstt:`n  performance: economico`n" -Encoding UTF8
$modelFile = Join-Path $Dir "models\whispercpp\ggml-small-q8_0.bin"
$before = (Get-Item $modelFile).LastWriteTimeUtc
$code = Install-Jarvix
Check "reinstalacao por cima" ($code -eq 0) "codigo $code"
Check "settings.local.yaml preservado" ((Get-Content $local -Raw) -match "Orion")
Check "modelos nao regravados" ((Get-Item $modelFile).LastWriteTimeUtc -eq $before)
Push-Location (Join-Path $Dir "app")
$w = (Run-Py @("-c", "from jarvix.config import load_settings; s = load_settings(); print(s.activation.word, s.stt.performance)")).Out
Pop-Location
Check "configuracao valida depois da atualizacao" ("$w".Trim() -eq "Orion economico") "$w".Trim()

Write-Host "`n== 5. Desinstalacao"
$code = Uninstall-Jarvix
Check "desinstalador terminou" ($code -eq 0) "codigo $code"
Check "programa removido" (-not (Test-Path (Join-Path $Dir "runtime")) -and -not (Test-Path (Join-Path $Dir "Jarvix.exe")))
Check "atalhos removidos" (-not (Test-Path $menu))
Check "dados do usuario preservados" (Test-Path $local)

Write-Host "`n== 6. Reinstalacao"
$code = Install-Jarvix
Check "reinstalou" ($code -eq 0)
Push-Location (Join-Path $Dir "app")
$w = (Run-Py @("-c", "from jarvix.config import load_settings; print(load_settings().activation.word)")).Out
Pop-Location
Check "reaproveitou a configuracao anterior" ("$w".Trim() -eq "Orion")
$code = Uninstall-Jarvix
Check "desinstalou de novo" ($code -eq 0)

if (-not $dataExisted) { Remove-Item $data -Recurse -Force -ErrorAction SilentlyContinue }
if (Test-Path $Dir) { Remove-Item $Dir -Recurse -Force -ErrorAction SilentlyContinue }
$parent = Split-Path $Dir; if ((Test-Path $parent) -and -not (Get-ChildItem $parent)) { Remove-Item $parent }

$fail = ($results | Where-Object Resultado -ne "ok").Count
$report = Join-Path $installer "_saida\resultado_teste_instalador.txt"
$results | Format-Table -AutoSize | Out-String -Width 220 | Set-Content -Encoding UTF8 $report
Write-Host "`n$($results.Count - $fail)/$($results.Count) verificacoes ok. Relatorio: $report"
exit $fail
