"""Просмотр версий yandex-music и установка выбранной."""

from __future__ import annotations

import json
import subprocess
import sys
import urllib.request
from collections.abc import Iterable
from importlib import metadata
from pathlib import Path

from packaging.version import InvalidVersion, Version

PACKAGE = "yandex-music"
PYPI_URL = f"https://pypi.org/pypi/{PACKAGE}/json"
TOOLS_DIR = Path(__file__).resolve().parent
KNOWN_GOOD_VERSION = Version("3.2.2")
UNSUPPORTED_MAJOR = Version("4")


def installed_version() -> Version | None:
    try:
        return Version(metadata.version(PACKAGE))
    except (metadata.PackageNotFoundError, InvalidVersion):
        return None


def stable_versions(raw_versions: Iterable[str]) -> list[Version]:
    result: set[Version] = set()
    for raw in raw_versions:
        try:
            version = Version(str(raw))
        except InvalidVersion:
            continue
        if version.is_prerelease or version.is_devrelease:
            continue
        result.add(version)
    return sorted(result, reverse=True)


def split_versions(
    versions: Iterable[Version],
    baseline: Version = KNOWN_GOOD_VERSION,
) -> tuple[list[Version], list[Version]]:
    """Делит версии по проверенной базе, а не по текущей установке.

    Так все версии выше 3.2.2 остаются в списке для проверки, даже если
    сейчас установлена одна из них.
    """
    ordered = sorted(
        (version for version in set(versions) if version >= baseline),
        reverse=True,
    )
    newer = [version for version in ordered if version > baseline]
    rest = [version for version in ordered if version == baseline]
    return newer, rest


def fetch_versions(timeout: float = 15.0) -> list[Version]:
    request = urllib.request.Request(
        PYPI_URL,
        headers={"User-Agent": "KiroshiPlayer/1.0"},
    )
    with urllib.request.urlopen(request, timeout=timeout) as response:
        data = json.load(response)
    releases = data.get("releases")
    if not isinstance(releases, dict):
        return []
    return stable_versions(releases)


def latest_supported_version(
    versions: Iterable[Version],
    limit: Version = UNSUPPORTED_MAJOR,
) -> Version | None:
    supported = [version for version in versions if version < limit]
    return max(supported, default=None)


def update_status() -> dict[str, object]:
    current = installed_version()
    versions = fetch_versions()
    latest = latest_supported_version(versions)
    needs_update = latest is not None and (
        current is None or latest > current
    )
    return {
        "current": str(current) if current is not None else "",
        "latest": str(latest) if latest is not None else "",
        "update": needs_update,
    }


def _confirm(prompt: str) -> bool:
    try:
        answer = input(prompt).strip().casefold()
    except EOFError:
        return False
    return answer in {"y", "yes", "д", "да"}


def _run(args: list[str]) -> int:
    return subprocess.call([sys.executable, *args])


def install_version(version: Version) -> int:
    if version >= UNSUPPORTED_MAJOR:
        print()
        print(
            "Внимание: проект проверен на yandex-music < 4. "
            "Более новая мажорная версия может быть несовместима."
        )
        if not _confirm("Всё равно установить? [y/N] "):
            print("Отменено.")
            return 0

    print()
    print(f"Устанавливаю {PACKAGE}=={version}...")
    code = _run(
        [
            "-m",
            "pip",
            "install",
            "--disable-pip-version-check",
            f"{PACKAGE}=={version}",
        ]
    )
    if code != 0:
        print("Установка не удалась.")
        return code

    code = _run(["-c", "import yandex_music"])
    if code != 0:
        print(
            "Версия установлена, но импорт yandex_music не работает. "
            "Вернитесь на проверенную версию через пункт 6."
        )
        return code

    print()
    print("Обновляю requirements.lock.txt...")
    code = _run([str(TOOLS_DIR / "make_lock.py")])
    if code != 0:
        print("Не удалось обновить lock.")
        return code
    code = _run([str(TOOLS_DIR / "check_lock.py")])
    if code != 0:
        print("Проверка lock не прошла.")
        return code

    print()
    print(f"Готово: установлена yandex-music {version}.")
    print("Проверьте приложение пунктом 8 и пересоберите EXE пунктом 9.")
    return 0


def main() -> int:
    if "--check" in sys.argv[1:]:
        try:
            status = update_status()
        except Exception as exc:  # noqa: BLE001
            print(json.dumps({"error": str(exc)}, ensure_ascii=False))
            return 1
        print(json.dumps(status, ensure_ascii=False))
        return 0

    current = installed_version()
    print(
        "Установленная версия yandex-music: "
        f"{current if current is not None else 'не установлена'}"
    )

    try:
        versions = fetch_versions()
    except Exception as exc:  # noqa: BLE001
        print(f"Не удалось получить версии с PyPI: {exc}")
        return 1

    if not versions:
        print("PyPI не вернул доступные версии.")
        return 1

    newer, rest = split_versions(versions)
    numbered: list[Version] = []
    print()
    if newer:
        print(f"Версии выше проверенной {KNOWN_GOOD_VERSION}:")
        for version in newer:
            numbered.append(version)
            mark = "  (установлена)" if version == current else ""
            print(f"  {len(numbered)}. {version}{mark}")
    else:
        print(f"Версий выше {KNOWN_GOOD_VERSION} нет.")

    if rest:
        print()
        print(f"Проверенная версия {KNOWN_GOOD_VERSION}:")
        for version in rest:
            numbered.append(version)
            mark = "  (установлена)" if version == current else ""
            print(f"  {len(numbered)}. {version}{mark}")

    print("  0. Отмена")
    try:
        choice = input("Номер версии для установки: ").strip()
    except EOFError:
        return 0
    if choice in {"", "0"}:
        print("Отменено.")
        return 0
    try:
        selected = numbered[int(choice) - 1]
    except (ValueError, IndexError):
        print("Неверный номер версии.")
        return 2

    if selected == current:
        print(f"Версия {selected} уже установлена.")
        return 0
    return install_version(selected)


if __name__ == "__main__":
    raise SystemExit(main())
