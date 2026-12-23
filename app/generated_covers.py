"""Случайные обложки-болванки для треков без обложки.

Вариант выбирается один раз и закрепляется за треком в
``generated_covers.json``, чтобы после перезапуска обложка осталась той же.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import random
import re
import threading
from pathlib import Path
from typing import Any
from urllib.parse import quote, unquote

from app.config import CONFIG_DIR

logger = logging.getLogger("kiroshi.covers")

GENERATED_COVER_PREFIX = "generated-cover:"
COVER_COUNT = 7
STATE_PATH = CONFIG_DIR / "generated_covers.json"
_DIGEST_RE = re.compile(r"^[0-9a-f]{12}$")
_STATE_LOCK = threading.RLock()
_STATE_CACHE: tuple[Path, dict[str, int]] | None = None


def generated_cover_url(seed: str, label: str = "") -> str:
    """Стабильный URL обложки-болванки для seed с подписью-названием."""
    digest = hashlib.md5(  # noqa: S324
        str(seed or "").casefold().encode("utf-8", "replace")
    ).hexdigest()[:12]
    title = " ".join(str(label or "").split())
    return f"{GENERATED_COVER_PREFIX}{digest}|{quote(title, safe='')}"


def parse_generated_cover_url(url: str) -> tuple[str, str]:
    payload = str(url or "")
    if payload.startswith(GENERATED_COVER_PREFIX):
        payload = payload[len(GENERATED_COVER_PREFIX) :]
    digest, _sep, encoded_title = payload.partition("|")
    title = unquote(encoded_title) if encoded_title else ""
    return digest, title


def _read_state(path: Path) -> dict[str, int]:
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    if not isinstance(raw, dict):
        return {}
    state: dict[str, int] = {}
    for key, value in raw.items():
        if (
            isinstance(key, str)
            and _DIGEST_RE.fullmatch(key)
            and isinstance(value, int)
            and not isinstance(value, bool)
            and 0 <= value < COVER_COUNT
        ):
            state[key] = value
    return state


def _write_state(path: Path, state: dict[str, int]) -> None:
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        temp = path.with_name(
            f"{path.name}.{os.getpid()}.{threading.get_ident()}.tmp"
        )
        temp.write_text(
            json.dumps(
                state,
                ensure_ascii=False,
                separators=(",", ":"),
                sort_keys=True,
            ),
            encoding="utf-8",
        )
        os.replace(temp, path)
    except OSError:
        logger.warning("Не удалось сохранить привязку обложек", exc_info=True)


def cover_variant_for_digest(digest: str) -> int:
    """Возвращает закреплённый вариант 0..6 или назначает случайный."""
    key = str(digest or "")
    if not _DIGEST_RE.fullmatch(key):
        # Ручные/тестовые адреса не пишем в пользовательский файл.
        return int(
            hashlib.md5(key.encode("utf-8")).hexdigest()[:8],  # noqa: S324
            16,
        ) % COVER_COUNT
    global _STATE_CACHE
    with _STATE_LOCK:
        path = Path(STATE_PATH)
        if _STATE_CACHE is None or _STATE_CACHE[0] != path:
            _STATE_CACHE = (path, _read_state(path))
        state = _STATE_CACHE[1]
        existing = state.get(key)
        if existing is not None and 0 <= existing < COVER_COUNT:
            return existing
        variant = random.SystemRandom().randrange(COVER_COUNT)
        state[key] = variant
        _write_state(path, state)
        return variant


def _track_artist_text(track: Any) -> str:
    parts: list[str] = []
    for artist in getattr(track, "artists", None) or []:
        if isinstance(artist, str):
            name = artist.strip()
        else:
            name = str(getattr(artist, "name", "") or "").strip()
        if name:
            parts.append(name)
    return ", ".join(parts)


def track_marker_title(track: Any) -> str:
    title = " ".join(str(getattr(track, "title", "") or "").split())
    return title or "Без названия"


def track_cover_seed(track: Any) -> str:
    """Стабильный идентификатор трека для закрепления обложки."""
    try:
        track_id = int(getattr(track, "id", 0) or 0)
    except (TypeError, ValueError):
        track_id = 0
    if track_id > 0:
        return f"track|{track_id}"
    title = str(getattr(track, "title", "") or "").strip().casefold()
    artist = _track_artist_text(track).casefold()
    albums = getattr(track, "albums", None) or []
    album = ""
    if albums:
        first = albums[0]
        album = str(
            first if isinstance(first, str) else getattr(first, "title", "") or ""
        ).strip().casefold()
    return f"track|{title}|{artist}|{album}"


def missing_track_cover_url(track: Any) -> str:
    """URL обложки-болванки для трека без настоящей обложки."""
    return generated_cover_url(
        track_cover_seed(track), track_marker_title(track)
    )
