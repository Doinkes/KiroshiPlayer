"""Правила раскладки скачанных треков по папкам.

Три режима:

* ``flat``  — «Мои звёзды» и одиночные треки лежат в корне, альбомы — в папке
  с названием альбома (прежнее поведение);
* ``album`` — ``Исполнитель/Год - Альбом/01. Название.mp3``;
* ``custom`` — произвольный шаблон из подстановок.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

MODE_FLAT = "flat"
MODE_ALBUM = "album"
MODE_CUSTOM = "custom"
MODES = (MODE_FLAT, MODE_ALBUM, MODE_CUSTOM)

DEFAULT_TEMPLATE = "{artist}/{year} - {album}/{num}. {title}"

PLACEHOLDERS = ("artist", "album", "year", "num", "title")
PLACEHOLDER_HINTS: dict[str, str] = {
    "artist": "исполнитель",
    "album": "название альбома",
    "year": "год выпуска",
    "num": "номер трека (01)",
    "title": "название трека",
}
SAMPLE_FIELDS: dict[str, str] = {
    "artist": "Исполнитель",
    "album": "Название альбома",
    "year": "2026",
    "num": "01",
    "title": "Название трека",
}

_UNSAFE_CHARS = re.compile(r'[<>:"/\\|?*\x00-\x1f]')
_SPACES = re.compile(r"\s+")
_EDGE = re.compile(r"^[\s._\-–—]+|[\s._\-–—]+$")
_UNKNOWN = re.compile(r"\{[a-zA-Z_]+\}")
_RESERVED = {
    "CON", "PRN", "AUX", "NUL",
    *(f"COM{i}" for i in range(1, 10)),
    *(f"LPT{i}" for i in range(1, 10)),
}


def sanitize(name: str, limit: int = 90) -> str:
    """Убирает символы, недопустимые в имени файла Windows."""
    text = _UNSAFE_CHARS.sub("", str(name or ""))
    text = _SPACES.sub(" ", text).strip(" .")
    if text.upper() in _RESERVED:
        text += "_"
    return (text[:limit].rstrip(" .") or "track")


def normalize_mode(value: str | None) -> str:
    return value if value in MODES else MODE_FLAT


def normalize_template(value: str | None) -> str:
    text = str(value or "").strip()
    return text or DEFAULT_TEMPLATE


def track_fields(
    artist: str = "",
    title: str = "",
    album: str = "",
    year: Any = 0,
    index: int = 0,
) -> dict[str, str]:
    try:
        year_value = int(year or 0)
    except (TypeError, ValueError):
        year_value = 0
    try:
        track_number = int(index or 0)
    except (TypeError, ValueError):
        track_number = 0
    return {
        "artist": str(artist or "").strip(),
        "title": str(title or "").strip(),
        "album": str(album or "").strip(),
        "year": str(year_value) if year_value > 0 else "",
        "num": f"{track_number:02d}" if track_number > 0 else "",
    }


def render_parts(template: str, fields: dict[str, str]) -> list[str]:
    """Разбивает шаблон на сегменты пути и подставляет значения."""
    raw = str(template or "").replace("\\", "/")
    if not raw.strip():
        raw = DEFAULT_TEMPLATE
    parts: list[str] = []
    for chunk in raw.split("/"):
        text = chunk
        for key in PLACEHOLDERS:
            text = text.replace("{" + key + "}", str(fields.get(key, "")))
        text = _UNKNOWN.sub("", text)
        text = _SPACES.sub(" ", text)
        text = _EDGE.sub("", text)
        if text:
            parts.append(sanitize(text))
    return parts or ["track"]


def build_path(base: Path, template: str, fields: dict[str, str]) -> Path:
    """Полный путь к файлу внутри корневой папки загрузок."""
    parts = render_parts(template, fields)
    name = parts[-1]
    if not name.lower().endswith((".mp3", ".flac")):
        name += ".mp3"
    return Path(base).joinpath(*parts[:-1], name)


def flat_path(base: Path, fields: dict[str, str], in_album: bool) -> Path:
    """Раскладка по умолчанию: «Исполнитель - Трек.mp3»."""
    stem = sanitize(
        f"{fields.get('artist', '')} - {fields.get('title', '')}".strip(" -"),
        limit=100,
    )
    album = fields.get("album", "")
    if in_album and album:
        return Path(base) / sanitize(album) / f"{stem}.mp3"
    return Path(base) / f"{stem}.mp3"


def relative_preview(
    mode: str,
    template: str,
    fields: dict[str, str] | None = None,
    in_album: bool = False,
) -> str:
    """Пример пути для окна настроек."""
    values = dict(fields or SAMPLE_FIELDS)
    mode = normalize_mode(mode)
    if mode == MODE_FLAT:
        path = flat_path(Path("."), values, in_album=in_album)
        return str(path).replace("\\", "/").lstrip("./")
    path = build_path(Path("."), normalize_template(template), values)
    return str(path).replace("\\", "/").lstrip("./")
