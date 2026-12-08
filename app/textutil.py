"""Проверка текста на «кракозябры» после неверной раскодировки тегов."""

from __future__ import annotations

import re

_MOJIBAKE_MARKERS = ("Ð", "Ñ", "Ã", "Â", "â€", "â€™", "â€œ", "â€")
_LATIN_EXTENDED = range(0x80, 0x250)


def _has_raw_bytes(text: str) -> bool:
    if any(0x80 <= ord(char) <= 0x9F for char in text):
        return True
    suspicious = sum(1 for char in text if 0x80 <= ord(char) <= 0xFF)
    return suspicious >= 2


def looks_broken_tag(text: str) -> bool:
    """Тег потерял текст: кракозябры или почти одни вопросительные знаки."""
    text = str(text or "").strip()
    if not text:
        return False
    if looks_mojibake(text):
        return True
    questions = text.count("?")
    visible = sum(1 for char in text if not char.isspace())
    return questions >= 3 and questions / max(1, visible) >= 0.5


def parse_filename_tags(
    stem: str,
) -> tuple[str, str, str, int]:
    """Разбирает «исполнитель - альбом - 04. название» из имени файла."""
    parts = [
        part.replace("_", " ").strip()
        for part in re.split(r"\s+-\s+", str(stem or ""))
        if part.strip()
    ]
    artist = ""
    album = ""
    title = ""
    number = 0
    if len(parts) >= 3:
        artist = parts[0]
        album = " - ".join(parts[1:-1])
        leaf = parts[-1]
        match = re.match(
            r"^(\d{1,3})\s*[.)]?\s*(.*)$", leaf
        )
        if match is not None:
            number = int(match.group(1))
            title = match.group(2).strip()
        if not title:
            title = leaf
    elif len(parts) == 2:
        artist, title = parts
    else:
        title = parts[0] if parts else str(stem or "").strip()
        match = re.match(
            r"^(\d{1,3})\s*[.)]\s*(.+)$", title
        )
        if match is not None:
            number = int(match.group(1))
            title = match.group(2).strip()
    return artist, album, title, number


def repair_mojibake(text: str) -> str:
    """Пробует восстановить теги, прочитанные не в той кодировке."""
    text = str(text or "")
    if not text or not _has_raw_bytes(text):
        return text
    raw: bytes | None = None
    for encoding in ("latin-1", "cp1252"):
        try:
            raw = text.encode(encoding)
            break
        except UnicodeEncodeError:
            continue
    if raw is None:
        return text
    for encoding in ("utf-8", "cp932", "shift_jis", "cp1251", "gbk"):
        try:
            candidate = raw.decode(encoding)
        except (UnicodeDecodeError, LookupError):
            continue
        if not candidate or "\ufffd" in candidate:
            continue
        if any(0x80 <= ord(char) <= 0x9F for char in candidate):
            continue
        if looks_mojibake(candidate):
            continue
        return candidate
    return text


def looks_mojibake(text: str) -> bool:
    """Похоже ли название на UTF-8, прочитанный как Latin-1/CP1252."""
    text = str(text or "").strip()
    if not text:
        return False
    if "\ufffd" in text:
        return True
    markers = sum(1 for marker in _MOJIBAKE_MARKERS if marker in text)
    extended = sum(1 for char in text if ord(char) in _LATIN_EXTENDED)
    letters = sum(1 for char in text if char.isalpha())
    if markers >= 2 and markers / max(1, len(text)) >= 0.12:
        return True
    cyrillic_markers = text.count("Р") + text.count("С")
    if (
        cyrillic_markers >= 3
        and cyrillic_markers / max(1, len(text)) >= 0.3
    ):
        return True
    # Латиница расширенных блоков почти целиком в названии — признак
    # неверно раскодированных кириллических тегов.
    return extended >= 3 and extended / max(1, letters) >= 0.4
