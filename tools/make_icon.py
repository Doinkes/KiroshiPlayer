"""Генерирует assets/icon.ico и assets/icon.png из кода приложения."""

from __future__ import annotations

import struct
import sys
from pathlib import Path

from PySide6.QtCore import QBuffer, QIODevice
from PySide6.QtGui import QGuiApplication

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app.icon import build_pixmap  # noqa: E402


def main() -> int:
    app = QGuiApplication(sys.argv)  # noqa: F841

    assets = ROOT / "assets"
    assets.mkdir(parents=True, exist_ok=True)

    pixmap = build_pixmap(256)
    pixmap.save(str(assets / "icon.png"), "PNG")

    buffer = QBuffer()
    buffer.open(QIODevice.OpenModeFlag.WriteOnly)
    pixmap.save(buffer, "PNG")
    png = bytes(buffer.data())

    # ICO с одной PNG-картинкой 256x256.
    header = struct.pack("<HHH", 0, 1, 1)
    entry = struct.pack("<BBBBHHII", 0, 0, 0, 0, 1, 32, len(png), 22)
    (assets / "icon.ico").write_bytes(header + entry + png)

    print(f"Icon written: {assets / 'icon.ico'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
