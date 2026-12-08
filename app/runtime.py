"""Служебные каталоги PyInstaller и диагностика окружения."""

from __future__ import annotations

import shutil
import sys
import time
from pathlib import Path

MEI_PREFIX = "_MEI"
RUNTIME_MAX_AGE = 24 * 60 * 60


def current_meipass() -> Path | None:
    raw = str(getattr(sys, "_MEIPASS", "") or "")
    if not raw:
        return None
    try:
        return Path(raw).resolve()
    except OSError:
        return Path(raw)


def cleanup_runtime_dirs(
    runtime_dir: Path,
    max_age: float = RUNTIME_MAX_AGE,
) -> int:
    """Удаляет старые распаковки PyInstaller только из нашего runtime-каталога.

    Каталог задаётся через ``runtime_tmpdir`` при сборке, поэтому чужие
    one-file приложения здесь не появляются. Текущую распаковку процесса
    не трогаем, а переименование перед удалением защищает от частичного
    удаления каталога, который всё ещё используется другим процессом.
    """
    runtime_dir = Path(runtime_dir)
    try:
        runtime_dir.mkdir(parents=True, exist_ok=True)
    except OSError:
        return 0

    current = current_meipass()
    now = time.time()
    removed = 0
    try:
        entries = list(runtime_dir.iterdir())
    except OSError:
        return 0

    for entry in entries:
        if not entry.name.startswith(MEI_PREFIX):
            continue
        try:
            if not entry.is_dir():
                continue
            if current is not None and entry.resolve() == current:
                continue
            if now - entry.stat().st_mtime < max_age:
                continue
            if ".old-" in entry.name:
                shutil.rmtree(entry, ignore_errors=True)
                removed += 1
                continue
            # На Windows открытые DLL не дают переименовать каталог.
            # Если переименовать не удалось — распаковка ещё используется.
            trash = entry.with_name(
                f"{entry.name}.old-{int(now)}"
            )
            try:
                entry.rename(trash)
            except OSError:
                continue
            shutil.rmtree(trash, ignore_errors=True)
            removed += 1
        except OSError:
            continue
    return removed
