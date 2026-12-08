# Build a portable EXE with PyInstaller.
param(
    [switch]$OneDir
)

$ErrorActionPreference = "Stop"
Set-Location $PSScriptRoot

if (-not (Test-Path ".venv\Scripts\python.exe")) {
    Write-Host "Run setup.bat first." -ForegroundColor Yellow
    exit 1
}

& ".venv\Scripts\python.exe" "tools\check_lock.py"
if ($LASTEXITCODE -ne 0) {
    Write-Host "Build stopped: dependencies differ from requirements.lock.txt." -ForegroundColor Red
    Write-Host "Run setup.bat or refresh the lock via tools.bat." -ForegroundColor Yellow
    exit $LASTEXITCODE
}

if (-not (Test-Path "assets\icon.ico")) {
    & ".venv\Scripts\python.exe" "tools\make_icon.py"
}

# Запущенный из dist EXE блокирует файл, и сборка падает в самом конце.
$distDir = Join-Path $PSScriptRoot "dist"
$running = @(Get-Process -Name "KiroshiPlayer" -ErrorAction SilentlyContinue |
    Where-Object {
        $_.Path -and $_.Path.StartsWith(
            $distDir, [System.StringComparison]::OrdinalIgnoreCase
        )
    })
if ($running.Count -gt 0) {
    $ids = ($running | ForEach-Object { $_.Id }) -join ", "
    Write-Host "Kiroshi Player уже запущен из dist (PID: $ids)." -ForegroundColor Red
    Write-Host "Закройте приложение и запустите сборку снова." -ForegroundColor Yellow
    exit 1
}

$mode = if ($OneDir) { "--onedir" } else { "--onefile" }
# Оставляем %LOCALAPPDATA% буквально: bootloader PyInstaller разворачивает
# переменные окружения уже на машине пользователя.
$runtimeTmp = '%LOCALAPPDATA%\KiroshiPlayer\runtime'

& ".venv\Scripts\python.exe" -m PyInstaller `
    --noconfirm --clean --windowed $mode `
    --noupx `
    --runtime-tmpdir "$runtimeTmp" `
    --name "KiroshiPlayer" `
    --icon "assets\icon.ico" `
    --add-data "assets\icon.ico;assets" `
    --add-data "third_party\bass;bass" `
    --hidden-import "Crypto.Cipher.AES" `
    --hidden-import "mutagen.id3" `
    --additional-hooks-dir "hooks" `
    --exclude-module "yandex_music.ynison" `
    "kiroshi_player.py"

$buildCode = $LASTEXITCODE
if ($buildCode -ne 0) {
    Write-Host "PyInstaller failed with code $buildCode." -ForegroundColor Red
    exit $buildCode
}

$exe = if ($OneDir) {
    "dist\KiroshiPlayer\KiroshiPlayer.exe"
} else {
    "dist\KiroshiPlayer.exe"
}

Write-Host ""
if (-not (Test-Path $exe)) {
    Write-Host "Build finished, but $exe was not found." -ForegroundColor Red
    exit 1
}

# SHA-256 для апдейтера GitHub считает сам (поле digest у ассета).
# Если хэш нужен вручную: Get-FileHash $exe -Algorithm SHA256
Write-Host "Done: $exe" -ForegroundColor Green
exit 0
