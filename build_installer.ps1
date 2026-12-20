# Сборка установщика YT-RU-Helper (Inno Setup): установка в Program Files,
# ярлыки на рабочем столе и в меню «Пуск», деинсталлятор.
#   powershell -ExecutionPolicy Bypass -File build_installer.ps1
# Нужен dist\YT-RU-Helper.exe (сначала build.ps1) и ISCC.exe из Inno Setup 6.
param([string]$Iscc = '')
$ErrorActionPreference = 'Stop'
Set-Location -LiteralPath $PSScriptRoot

if (-not (Test-Path 'dist\YT-RU-Helper.exe')) {
    Write-Output 'Нет dist\YT-RU-Helper.exe — сначала запустите build.ps1'
    exit 1
}

if (-not $Iscc) {
    $cands = @(
        (Join-Path ${env:ProgramFiles(x86)} 'Inno Setup 6\ISCC.exe'),
        (Join-Path $env:ProgramFiles 'Inno Setup 6\ISCC.exe'),
        (Join-Path $env:LOCALAPPDATA 'Programs\Inno Setup 6\ISCC.exe')
    )
    $Iscc = $cands | Where-Object { $_ -and (Test-Path -LiteralPath $_) } | Select-Object -First 1
}
if (-not $Iscc -or -not (Test-Path -LiteralPath $Iscc)) {
    Write-Output 'ISCC.exe (Inno Setup 6) не найден. Установите: winget install JRSoftware.InnoSetup'
    exit 1
}

# ensure UTF-8 BOM? iss already has BOM; nothing to do
& $Iscc (Join-Path $PSScriptRoot 'installer.iss')
if ($LASTEXITCODE -ne 0) { Write-Output 'ISCC завершился с ошибкой'; exit 1 }

$setup = Get-ChildItem (Join-Path $PSScriptRoot 'dist') -Filter 'YT-RU-Helper-Setup-*.exe' |
    Sort-Object LastWriteTime -Descending | Select-Object -First 1
if ($setup) {
    Write-Output ("Готово: " + $setup.FullName + "  (" + [math]::Round($setup.Length / 1MB, 2) + " МБ)")
} else {
    Write-Output 'Установщик не найден в dist'
    exit 1
}
