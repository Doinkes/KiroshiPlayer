"""Защита токена на диске средствами Windows DPAPI.

DPAPI шифрует данные ключом текущей учётной записи Windows: другой
пользователь или другая машина расшифровать файл не смогут. Если
шифрование недоступно, вызывающий код откатывается на обычное хранение,
чтобы приложение продолжало работать.
"""

from __future__ import annotations

import base64
import ctypes
import sys
from ctypes import wintypes

PREFIX = "dpapi:"
_ENTROPY = b"KiroshiPlayer token v1"
_CRYPTPROTECT_UI_FORBIDDEN = 0x1


class _DataBlob(ctypes.Structure):
    _fields_ = [
        ("cbData", wintypes.DWORD),
        ("pbData", ctypes.POINTER(ctypes.c_char)),
    ]


def is_available() -> bool:
    return sys.platform == "win32"


def _blob(data: bytes) -> tuple[_DataBlob, ctypes.Array]:
    buffer = ctypes.create_string_buffer(data, len(data))
    blob = _DataBlob(
        len(data), ctypes.cast(buffer, ctypes.POINTER(ctypes.c_char))
    )
    return blob, buffer


def _take(blob: _DataBlob) -> bytes:
    try:
        return ctypes.string_at(blob.pbData, blob.cbData)
    finally:
        ctypes.windll.kernel32.LocalFree(
            ctypes.cast(blob.pbData, ctypes.c_void_p)
        )


def protect(value: str) -> str | None:
    """Шифрует строку. None — Windows DPAPI недоступен."""
    if not value or not is_available():
        return None
    try:
        data_in, _buffer_in = _blob(value.encode("utf-8"))
        entropy, _buffer_entropy = _blob(_ENTROPY)
        data_out = _DataBlob()
        ok = ctypes.windll.crypt32.CryptProtectData(
            ctypes.byref(data_in),
            None,
            ctypes.byref(entropy),
            None,
            None,
            _CRYPTPROTECT_UI_FORBIDDEN,
            ctypes.byref(data_out),
        )
        if not ok:
            return None
        return PREFIX + base64.b64encode(_take(data_out)).decode("ascii")
    except Exception:  # noqa: BLE001
        return None


def unprotect(value: str) -> str | None:
    """Расшифровывает строку с префиксом dpapi:."""
    if not value.startswith(PREFIX) or not is_available():
        return None
    try:
        raw = base64.b64decode(value[len(PREFIX):], validate=True)
        data_in, _buffer_in = _blob(raw)
        entropy, _buffer_entropy = _blob(_ENTROPY)
        data_out = _DataBlob()
        ok = ctypes.windll.crypt32.CryptUnprotectData(
            ctypes.byref(data_in),
            None,
            ctypes.byref(entropy),
            None,
            None,
            _CRYPTPROTECT_UI_FORBIDDEN,
            ctypes.byref(data_out),
        )
        if not ok:
            return None
        return _take(data_out).decode("utf-8")
    except Exception:  # noqa: BLE001
        return None


def is_sealed(value: object) -> bool:
    return isinstance(value, str) and value.startswith(PREFIX)
