"""Автозапуск приложения при входе в Windows."""

from __future__ import annotations

import sys
from pathlib import Path

RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
VALUE_NAME = "KiroshiPlayer"


def supported() -> bool:
    return sys.platform == "win32"


def current_command() -> str:
    """Команда запуска текущей сборки (EXE или python -m app)."""
    if getattr(sys, "frozen", False):
        exe = Path(sys.executable).resolve()
        return f'"{exe}" --minimized'
    interpreter = Path(sys.executable)
    pythonw = interpreter.with_name("pythonw.exe")
    if pythonw.exists():
        interpreter = pythonw
    script = Path(__file__).resolve().parent.parent / "kiroshi_player.py"
    return f'"{interpreter}" "{script}" --minimized'


def _current_value() -> str | None:
    if not supported():
        return None
    import winreg

    try:
        with winreg.OpenKey(
            winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_READ
        ) as key:
            value, _type = winreg.QueryValueEx(key, VALUE_NAME)
            return str(value)
    except FileNotFoundError:
        return None
    except OSError:
        return None


def is_enabled() -> bool:
    return _current_value() == current_command()


def is_registered() -> bool:
    return _current_value() is not None


def set_enabled(enabled: bool) -> bool:
    """Включает или выключает автозапуск. Возвращает успех."""
    if not supported():
        return False
    import winreg

    try:
        with winreg.CreateKeyEx(
            winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_WRITE
        ) as key:
            if enabled:
                winreg.SetValueEx(
                    key,
                    VALUE_NAME,
                    0,
                    winreg.REG_SZ,
                    current_command(),
                )
            else:
                try:
                    winreg.DeleteValue(key, VALUE_NAME)
                except FileNotFoundError:
                    pass
        return True
    except OSError:
        return False


def sync(enabled: bool) -> None:
    """Приводит запись реестра в соответствие с настройкой."""
    if not supported():
        return
    if enabled and not is_enabled():
        set_enabled(True)
    elif not enabled and is_registered():
        set_enabled(False)
