"""Проверяет, что .venv соответствует requirements.lock.txt."""

from __future__ import annotations

import re
import sys
from importlib import metadata
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
LOCK_PATH = ROOT / "requirements.lock.txt"
_PIN = re.compile(r"^([A-Za-z0-9_.-]+)==([^\s]+)$")
_PYTHON = re.compile(r"^# python-version:\s*(\d+\.\d+)$")


def verify_lock(path: Path = LOCK_PATH) -> list[str]:
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except OSError as exc:
        return [f"Не удалось прочитать {path.name}: {exc}"]
    problems: list[str] = []
    expected_python = ""
    for raw in lines:
        line = raw.strip()
        if not line:
            continue
        if line.startswith("#"):
            match = _PYTHON.match(line)
            if match:
                expected_python = match.group(1)
            continue
        match = _PIN.match(line)
        if match is None:
            problems.append(f"Некорректная строка lock: {line}")
            continue
        name, expected = match.groups()
        try:
            installed = metadata.version(name)
        except metadata.PackageNotFoundError:
            problems.append(f"{name}: не установлен (нужен {expected})")
            continue
        if installed != expected:
            problems.append(
                f"{name}: установлен {installed}, нужен {expected}"
            )
    if expected_python:
        current = f"{sys.version_info.major}.{sys.version_info.minor}"
        if current != expected_python:
            problems.append(
                f"Python: установлен {current}, нужен {expected_python}"
            )
    return problems


def verify_pyside_runtime() -> list[str]:
    """Ловит смешивание PySide6 и shiboken6 из разных установок."""
    problems: list[str] = []
    try:
        import PySide6
        import shiboken6
    except Exception as exc:  # noqa: BLE001
        return [f"PySide6/shiboken6 не импортируются: {exc}"]

    pyside = str(getattr(PySide6, "__version__", "") or "")
    shiboken = str(getattr(shiboken6, "__version__", "") or "")
    if pyside and shiboken and pyside != shiboken:
        problems.append(
            f"PySide6 {pyside} и shiboken6 {shiboken} не совпадают"
        )

    for dist, version in (
        ("PySide6-Essentials", pyside),
        ("PySide6-Addons", pyside),
        ("shiboken6", shiboken),
    ):
        if not version:
            continue
        try:
            installed = metadata.version(dist)
        except metadata.PackageNotFoundError:
            problems.append(f"{dist}: не установлен (модуль {version})")
            continue
        if installed != version:
            problems.append(
                f"{dist}: пакет {installed}, модуль {version}"
            )
    return problems


def main() -> int:
    problems = verify_lock()
    problems += verify_pyside_runtime()
    if not problems:
        print(f"{LOCK_PATH.name}: окружение совпадает")
        return 0
    print("Окружение не совпадает с requirements.lock.txt:", file=sys.stderr)
    for problem in problems:
        print(f"  - {problem}", file=sys.stderr)
    print(
        "Запустите setup.bat или обновите lock через tools.bat.",
        file=sys.stderr,
    )
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
