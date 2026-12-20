# Сборка минимального по размеру YT-RU-Helper.exe
#   powershell -ExecutionPolicy Bypass -File build.ps1
#   powershell -ExecutionPolicy Bypass -File build.ps1 -NoUpx   (без сжатия UPX)
param([switch]$NoUpx)
$ErrorActionPreference = 'Stop'
Set-Location -LiteralPath $PSScriptRoot

# 1) PyInstaller
python -c "import PyInstaller" 2>$null
if ($LASTEXITCODE -ne 0) {
    Write-Output 'Устанавливаю PyInstaller…'
    python -m pip install --disable-pip-version-check --quiet pyinstaller
}

# 2) UPX (сжимает DLL внутри exe; скачивается один раз в build\tools\upx)
$upxDir = $null
if (-not $NoUpx) {
    $upxRoot = Join-Path $PSScriptRoot 'build\tools\upx'
    $upxExe = Get-ChildItem -LiteralPath $upxRoot -Recurse -Filter 'upx.exe' -ErrorAction SilentlyContinue |
        Select-Object -First 1
    if (-not $upxExe) {
        Write-Output 'Скачиваю UPX 5.3.1…'
        New-Item -ItemType Directory -Force -Path $upxRoot | Out-Null
        $zip = Join-Path $env:TEMP 'upx-5.3.1-win64.zip'
        try {
            Invoke-WebRequest -Uri 'https://github.com/upx/upx/releases/download/v5.3.1/upx-5.3.1-win64.zip' -OutFile $zip -TimeoutSec 120
            Expand-Archive -LiteralPath $zip -DestinationPath $upxRoot -Force
            $upxExe = Get-ChildItem -LiteralPath $upxRoot -Recurse -Filter 'upx.exe' | Select-Object -First 1
        } catch {
            Write-Output ("UPX не скачался (" + $_.Exception.Message + ") — собираю без сжатия")
        }
    }
    if ($upxExe) { $upxDir = $upxExe.DirectoryName }
}

# 3) Сборка
$pyArgs = @('-m', 'PyInstaller', '--noconfirm', '--clean', '--distpath', 'dist', '--workpath', 'build\pyi')
if ($upxDir) { $pyArgs += @('--upx-dir', $upxDir) }
$pyArgs += 'yt_ru_helper.spec'
# запускаем через cmd: PowerShell 5.1 иначе считает INFO-строки в stderr ошибками
$cmdLine = 'python ' + (($pyArgs | ForEach-Object { if ($_ -match '\s') { '"' + $_ + '"' } else { $_ } }) -join ' ') + ' 2>&1'
$out = cmd /c $cmdLine
$code = $LASTEXITCODE
if ($code -ne 0) {
    $out | Select-Object -Last 15
    Write-Output 'Сборка не удалась'
    exit 1
}

$exe = Join-Path $PSScriptRoot 'dist\YT-RU-Helper.exe'
if (-not (Test-Path $exe)) { Write-Output 'exe не найден'; exit 1 }
$mb = [math]::Round((Get-Item $exe).Length / 1MB, 2)
Write-Output ("Готово: " + $exe + "  (" + $mb + " МБ)")
