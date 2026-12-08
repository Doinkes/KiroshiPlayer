# Меню обслуживания Kiroshi Player: зависимости, запуск, сборка, проверки.
# Запуск: tools.bat (или powershell -ExecutionPolicy Bypass -File tools\dev_menu.ps1)

[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
$OutputEncoding = [System.Text.Encoding]::UTF8
$env:PYTHONIOENCODING = "utf-8"

function Set-LargeConsoleFont {
    try {
        if (-not ("KiroshiConsoleFont" -as [type])) {
            Add-Type -TypeDefinition @"
using System;
using System.Runtime.InteropServices;

public static class KiroshiConsoleFont
{
    [StructLayout(LayoutKind.Sequential, CharSet = CharSet.Unicode)]
    private struct CONSOLE_FONT_INFO_EX
    {
        public uint cbSize;
        public uint nFont;
        public short dwFontSizeX;
        public short dwFontSizeY;
        public uint FontFamily;
        public uint FontWeight;
        [MarshalAs(UnmanagedType.ByValTStr, SizeConst = 32)]
        public string FaceName;
    }

    [DllImport("kernel32.dll", SetLastError = true)]
    private static extern IntPtr GetStdHandle(int nStdHandle);

    [DllImport("kernel32.dll", SetLastError = true)]
    private static extern bool SetCurrentConsoleFontEx(
        IntPtr hConsoleOutput,
        bool bMaximumWindow,
        ref CONSOLE_FONT_INFO_EX lpConsoleCurrentFontEx);

    public static bool Apply(string faceName, short size)
    {
        IntPtr handle = GetStdHandle(-11);
        if (handle == IntPtr.Zero || handle == new IntPtr(-1))
        {
            return false;
        }
        var info = new CONSOLE_FONT_INFO_EX();
        info.cbSize = (uint)Marshal.SizeOf(typeof(CONSOLE_FONT_INFO_EX));
        info.nFont = 0;
        info.dwFontSizeX = 0;
        info.dwFontSizeY = size;
        info.FontFamily = 54;
        info.FontWeight = 400;
        info.FaceName = faceName;
        return SetCurrentConsoleFontEx(handle, false, ref info);
    }
}
"@
        }
        [KiroshiConsoleFont]::Apply("Consolas", [short]20) | Out-Null
    } catch {
        # В Windows Terminal шрифт может задаваться настройками терминала.
    }
}

Set-LargeConsoleFont

$Root = Split-Path -Parent $PSScriptRoot
$Python = Join-Path $Root ".venv\Scripts\python.exe"
$DevRequirements = Join-Path $Root "requirements-dev.txt"
$KnownGood = "3.2.2"

$AppVersion = "?"
$configPath = Join-Path $Root "app\config.py"
if (Test-Path $configPath) {
    $line = Select-String -Path $configPath -Pattern 'APP_VERSION\s*=\s*"([^"]+)"' |
        Select-Object -First 1
    if ($line) { $AppVersion = $line.Matches[0].Groups[1].Value }
}

$YmVersion = "?"
if (Test-Path $Python) {
    $info = @(& $Python -m pip show yandex-music 2>$null |
        Select-String '^Version:')
    if ($info.Count -gt 0) {
        $YmVersion = ($info[0].Line -replace '^Version:\s*', '')
    }
}

# ------------------------------------------------------------------ утилиты

function Pause-Menu {
    Write-Host ""
    Write-Host "  Нажмите Enter, чтобы вернуться в меню..." -ForegroundColor DarkGray
    Read-Host | Out-Null
}

function Test-Venv {
    if (Test-Path $Python) { return $true }

    Write-Host "Виртуальное окружение не найдено." -ForegroundColor Yellow
    Write-Host "Обычно помогает setup.bat в корне проекта."
    $answer = Read-Host "Запустить setup.bat сейчас? [Y/n]"
    if ($answer -match '^(n|no|нет|н)$') { return $false }

    & cmd.exe /c "`"$Root\setup.bat`""
    if (-not (Test-Path $Python)) {
        Write-Host "Не удалось создать .venv." -ForegroundColor Red
        Write-Host "Проверьте, что установлен Python 3.12 и python доступен в PATH."
        Write-Host "Ожидаемый файл: $Python"
        return $false
    }
    return $true
}

function Test-Import {
    $code = "import yandex_music; print('Импорт yandex_music: OK, версия', " +
        "getattr(yandex_music, '__version__', 'неизвестна'))"
    & $Python -c $code
    return ($LASTEXITCODE -eq 0)
}

function Update-Lock {
    Write-Host "Обновляю requirements.lock.txt..." -ForegroundColor Cyan
    & $Python (Join-Path $Root "tools\make_lock.py")
    if ($LASTEXITCODE -ne 0) {
        Write-Host "Не удалось создать lock." -ForegroundColor Red
        return $false
    }
    & $Python (Join-Path $Root "tools\check_lock.py")
    if ($LASTEXITCODE -ne 0) {
        Write-Host "Проверка lock не прошла." -ForegroundColor Red
        return $false
    }
    Write-Host "Lock обновлён. Его нужно закоммитить вместе с изменениями." -ForegroundColor Green
    return $true
}

function Install-KnownGood {
    Write-Host "Возвращаю yandex-music $KnownGood..." -ForegroundColor Cyan
    & $Python -m pip install --disable-pip-version-check "yandex-music==$KnownGood"
    if ($LASTEXITCODE -eq 0) {
        Write-Host "Готово: установлена $KnownGood." -ForegroundColor Green
        if (Test-Import) {
            Update-Lock | Out-Null
        }
    } else {
        Write-Host "Откат не удался." -ForegroundColor Red
    }
}

function Show-Versions {
    Write-Host "Установленные пакеты:" -ForegroundColor Cyan
    & $Python -m pip show yandex-music PySide6-Essentials `
        PySide6-Addons shiboken6 pycryptodome mutagen pyinstaller ruff |
        Select-String '^(Name|Version|Location):'
}

function Show-Outdated {
    Write-Host "Пакеты, для которых есть версии новее:" -ForegroundColor Cyan
    & $Python -m pip list --outdated
    Write-Host ""
    Write-Host "Обновить всё — пункт 5." -ForegroundColor DarkGray
}

function Manage-YmVersions {
    & $Python (Join-Path $Root "tools\yandex_music_versions.py")
    if ($LASTEXITCODE -ne 0) {
        Write-Host ""
        Write-Host "Не удалось установить выбранную версию." -ForegroundColor Yellow
    }
}

function Update-YandexMusic {
    $statusJson = & $Python (Join-Path $Root "tools\yandex_music_versions.py") --check
    if ($LASTEXITCODE -ne 0) {
        Write-Host "Не удалось узнать последнюю версию yandex-music." -ForegroundColor Red
        return
    }
    try {
        $status = $statusJson | ConvertFrom-Json
    } catch {
        Write-Host "Не удалось разобрать ответ PyPI." -ForegroundColor Red
        return
    }
    if ($status.PSObject.Properties.Name -contains "error") {
        Write-Host ("Ошибка PyPI: {0}" -f $status.error) -ForegroundColor Red
        return
    }

    if (-not $status.update) {
        if ($status.current -and $status.current -eq $status.latest) {
            Write-Host ("Уже установлена последняя версия yandex-music {0}. Обновление не требуется." -f $status.current) -ForegroundColor Green
        } elseif ($status.current -and $status.latest) {
            Write-Host ("Установленная версия {0} не требует обновления. Последняя поддерживаемая: {1}." -f $status.current, $status.latest) -ForegroundColor Green
        } else {
            Write-Host "Новых версий yandex-music в пределах >=3.2,<4 нет." -ForegroundColor Green
        }
        return
    }

    Write-Host ("Текущая версия: {0}" -f $status.current) -ForegroundColor DarkGray
    Write-Host ("Доступна: {0}" -f $status.latest) -ForegroundColor Cyan
    Write-Host ""
    Write-Host "Обновляю в пределах >=3.2,<4..." -ForegroundColor Cyan
    & $Python -m pip install --disable-pip-version-check --upgrade "yandex-music>=3.2,<4"
    if ($LASTEXITCODE -ne 0) {
        Write-Host "Обновление не удалось." -ForegroundColor Red
        return
    }

    if (Test-Import) {
        Update-Lock | Out-Null
        Write-Host ""
        Write-Host "Проверьте приложение: вход, «Моя орбита», «Мои звёзды», скачивание." -ForegroundColor Green
        Write-Host "Затем соберите EXE — старый файл библиотеку не получит." -ForegroundColor DarkGray
    } else {
        Write-Host ""
        Write-Host "После обновления библиотека не импортируется." -ForegroundColor Red
        $answer = Read-Host "Откатить на $KnownGood? [Y/n]"
        if ($answer -notmatch '^(n|no|нет|н)$') { Install-KnownGood }
    }
}

function Update-All {
    Write-Host "Обновляю зависимости из requirements-dev.txt..." -ForegroundColor Cyan
    & $Python -m pip install --disable-pip-version-check --upgrade -r $DevRequirements
    if ($LASTEXITCODE -ne 0) {
        Write-Host "Обновление не удалось." -ForegroundColor Red
        return
    }
    if (Test-Import) {
        Update-Lock | Out-Null
        Write-Host "Зависимости обновлены. Проверьте приложение и пересоберите EXE." -ForegroundColor Green
    } else {
        Write-Host "После обновления yandex_music не импортируется. Откатите пунктом 6." -ForegroundColor Red
    }
}

function Rollback-YandexMusic {
    Write-Host "Текущая версия:" -ForegroundColor DarkGray
    & $Python -m pip show yandex-music | Select-String '^Version:'
    Install-KnownGood
}

function Open-Changelog {
    Start-Process "https://github.com/MarshalX/yandex-music-api/releases"
    Write-Host "Открыл changelog в браузере." -ForegroundColor Green
}

function Run-App {
    Write-Host "Запуск из исходников. Закройте приложение, чтобы вернуться." -ForegroundColor Cyan
    & $Python -m app
    if ($LASTEXITCODE -ne 0) {
        Write-Host "Приложение завершилось с кодом $LASTEXITCODE." -ForegroundColor Yellow
    }
}

function Build-Exe {
    Write-Host "Сборка EXE (PyInstaller)..." -ForegroundColor Cyan
    & powershell.exe -NoProfile -ExecutionPolicy Bypass `
        -File (Join-Path $Root "build.ps1")
    if ($LASTEXITCODE -ne 0) {
        Write-Host "Сборка завершилась с ошибкой." -ForegroundColor Red
        return
    }

    $exe = Join-Path $Root "dist\KiroshiPlayer.exe"
    if (Test-Path $exe) {
        $item = Get-Item $exe
        Write-Host ""
        Write-Host ("Готово: {0}" -f $item.FullName) -ForegroundColor Green
        Write-Host ("Размер: {0:N1} МБ, время: {1:yyyy-MM-dd HH:mm:ss}" -f `
            ($item.Length / 1MB), $item.LastWriteTime)
    } else {
        Write-Host "EXE не найден в dist." -ForegroundColor Yellow
    }
}

function Run-Checks {
    Write-Host "ruff..." -ForegroundColor Cyan
    & $Python -m ruff --version 2>$null | Out-Null
    if ($LASTEXITCODE -ne 0) {
        Write-Host "ruff не установлен: $Python -m pip install ruff" -ForegroundColor Yellow
    } else {
        $targets = @("app", "tools")
        if (Test-Path (Join-Path $Root "tests")) {
            $targets += "tests"
        }
        & $Python -m ruff check @targets
    }

    Write-Host ""
    Write-Host "compileall..." -ForegroundColor Cyan
    & $Python -m compileall -q app
    if ($LASTEXITCODE -eq 0) {
        Write-Host "Синтаксис в порядке." -ForegroundColor Green
    }

    $smoke = Join-Path $Root "tests\smoke_ui.py"
    if (-not (Test-Path $smoke)) {
        Write-Host ""
        Write-Host "Smoke-тест не найден — пропускаю." -ForegroundColor Yellow
        return
    }

    Write-Host ""
    Write-Host "Дымовой тест интерфейса (offscreen, ~10-20 с)..." -ForegroundColor Cyan
    $oldPlatform = $env:QT_QPA_PLATFORM
    $env:QT_QPA_PLATFORM = "offscreen"
    try {
        & $Python $smoke
        if ($LASTEXITCODE -eq 0) {
            Write-Host "Smoke-тест пройден." -ForegroundColor Green
        } else {
            Write-Host "Smoke-тест завершился с ошибкой." -ForegroundColor Red
        }
    } finally {
        $env:QT_QPA_PLATFORM = $oldPlatform
    }
}

# -------------------------------------------------------------------- меню

function Write-MenuSection {
    param(
        [string]$Title,
        [ConsoleColor]$Color = [ConsoleColor]::DarkGray
    )
    Write-Host ""
    Write-Host ("  ── {0} " -f $Title) -NoNewline -ForegroundColor $Color
    Write-Host ("─" * [Math]::Max(0, 48 - $Title.Length)) -ForegroundColor DarkGray
}

function Write-MenuItem {
    param(
        [string]$Number,
        [string]$Text,
        [ConsoleColor]$Color = [ConsoleColor]::Yellow
    )
    Write-Host ("    {0,2}   " -f $Number) -NoNewline -ForegroundColor $Color
    Write-Host $Text -ForegroundColor White
}

function Show-Header {
    Clear-Host
    $line = "═" * 58
    Write-Host ""
    Write-Host ("  ╔" + $line + "╗") -ForegroundColor DarkCyan
    Write-Host ("  ║" + "KIROSHI PLAYER  ·  ОБСЛУЖИВАНИЕ".PadLeft(39).PadRight(58) + "║") -ForegroundColor Cyan
    Write-Host ("  ╚" + $line + "╝") -ForegroundColor DarkCyan
    Write-Host ""
    Write-Host "  Приложение:   " -NoNewline -ForegroundColor DarkGray
    Write-Host ("v{0}" -f $AppVersion) -ForegroundColor White
    Write-Host "  yandex-music: " -NoNewline -ForegroundColor DarkGray
    Write-Host $YmVersion -ForegroundColor Green

    Write-MenuSection "ИНФОРМАЦИЯ" Cyan
    Write-MenuItem "1" "Версии библиотек"
    Write-MenuItem "2" "Устаревшие пакеты"
    Write-MenuItem "3" "Версии yandex-music и установка выбранной"

    Write-MenuSection "ОБНОВЛЕНИЕ API" Magenta
    Write-MenuItem "4" "Обновить yandex-music (в пределах <4)"
    Write-MenuItem "5" "Обновить все зависимости"
    Write-MenuItem "6" "Откатить yandex-music на $KnownGood"
    Write-MenuItem "7" "Открыть changelog библиотеки"

    Write-MenuSection "ЗАПУСК И СБОРКА" Green
    Write-MenuItem "8" "Запустить приложение из исходников" Green
    Write-MenuItem "9" "Собрать EXE" Green

    Write-MenuSection "ПРОВЕРКИ И ЗАВИСИМОСТИ" DarkCyan
    Write-MenuItem "10" "Проверки (ruff + compileall + smoke)" Cyan
    Write-MenuItem "11" "Пересоздать requirements.lock.txt" Cyan

    Write-MenuSection "ВЫХОД" DarkRed
    Write-MenuItem "0" "Выход" Red
    Write-Host ""
}

while ($true) {
    Show-Header
    Write-Host ""
    Write-Host "  Выберите пункт: " -NoNewline -ForegroundColor Yellow
    $choice = Read-Host
    if ($null -eq $choice) { break }
    $choice = $choice.Trim()
    if ($choice -in @("0", "q", "exit", "выход")) { break }
    if ($choice -notin @("1", "2", "3", "4", "5", "6", "7", "8", "9", "10", "11")) {
        continue
    }

    if (-not (Test-Venv)) {
        Pause-Menu
        continue
    }

    Write-Host ""
    switch ($choice) {
        "1"  { Show-Versions }
        "2"  { Show-Outdated }
        "3"  { Manage-YmVersions }
        "4"  { Update-YandexMusic }
        "5"  { Update-All }
        "6"  { Rollback-YandexMusic }
        "7"  { Open-Changelog }
        "8"  { Run-App }
        "9"  { Build-Exe }
        "10" { Run-Checks }
        "11" { Update-Lock | Out-Null }
    }
    Pause-Menu
}

exit 0
