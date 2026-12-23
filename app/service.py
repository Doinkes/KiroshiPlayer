"""Обёртка над неофициальным API Яндекс Музыки.

Вся работа с сетью выполняется в фоновых потоках через app.workers.
Доступ к общему клиенту сериализуется блокировкой.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import random
import re
import shutil
import threading
import time
import uuid
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

import requests
from yandex_music import Client, Track
from yandex_music.exceptions import (
    NetworkError,
    TimedOutError,
    UnauthorizedError,
    YandexMusicError,
)

from app.config import (
    CACHE_DIR,
    CONFIG_DIR,
    TRACK_CACHE_DIR,
    device_display_name,
)
from app.downloads import (
    DEFAULT_TEMPLATE,
    MODE_ALBUM,
    MODE_FLAT,
    build_path,
    flat_path,
    normalize_mode,
    normalize_template,
    sanitize,
    track_fields,
)
from app.textutil import (
    looks_broken_tag,
    parse_filename_tags,
)

WAVE_STATION = "user:onyourwave"
DOWNLOADS_INDEX = CONFIG_DIR / "downloads.json"
_DOWNLOADS_WRITE_REVISION = 0
PROFILE_CACHE_PATH = CONFIG_DIR / "offline_profile.json"
LIKES_CACHE_PATH = CONFIG_DIR / "offline_likes.json"
AVATAR_CACHE_PATH = CONFIG_DIR / "avatar.img"
OFFLINE_COVER_DIR = CACHE_DIR / "offline_covers"
AUDIO_SUFFIXES = {".mp3", ".flac", ".m4a", ".wav", ".ogg"}
LIKES_CACHE_TRACK_LIMIT = 5000
logger = logging.getLogger("kiroshi")

QUALITY_PRESETS: dict[str, str] = {
    "low": "nq",         # MP3 192
    "mid": "hq",         # MP3 320
    "hi-res": "lossless",  # FLAC, если доступен
}

_UNSAFE_CHARS = re.compile(r'[<>:"/\\|?*\x00-\x1f]')
_SPACES = re.compile(r"\s+")


class AuthError(Exception):
    """Требуется повторный вход."""


class ServiceError(Exception):
    """Ошибка обращения к Яндекс Музыке."""


class SlowDownload(ServiceError):
    """Соединение есть, но данные идут слишком медленно."""


_TLS_ERROR_MARKERS = (
    "certificate verify failed",
    "certificate_verify_failed",
    "certificate has expired",
    "unable to get local issuer",
    "self-signed certificate",
    "unknownissuer",
    "sslcertverificationerror",
)


def _translate_error(exc: Exception) -> Exception:
    if isinstance(exc, UnauthorizedError):
        return AuthError("Сессия истекла — войдите в аккаунт заново.")
    text = str(exc).strip() or exc.__class__.__name__
    lowered = text.lower()
    if "captcha" in lowered:
        return ServiceError("Сервис просит подтвердить вход. Попробуйте позже.")
    if any(marker in lowered for marker in _TLS_ERROR_MARKERS):
        return ServiceError(
            "Не удалось проверить сертификат защищённого соединения. "
            "Проверьте системное хранилище сертификатов (антивирус, прокси)."
        )
    if isinstance(exc, YandexMusicError):
        return ServiceError(text)
    if isinstance(exc, OSError):
        return ServiceError("Нет соединения с интернетом.")
    return ServiceError(text)


def _safe_filename(name: str, limit: int = 120) -> str:
    name = _UNSAFE_CHARS.sub("", name)
    name = _SPACES.sub(" ", name).strip(" .")
    reserved = {
        "CON", "PRN", "AUX", "NUL",
        *(f"COM{i}" for i in range(1, 10)),
        *(f"LPT{i}" for i in range(1, 10)),
    }
    if name.upper() in reserved:
        name += "_"
    return (name[:limit].rstrip(" .") or "track")


def _unique_path(directory: Path, stem: str, suffix: str = ".mp3") -> Path:
    path = directory / f"{stem}{suffix}"
    index = 2
    while path.exists():
        path = directory / f"{stem} ({index}){suffix}"
        index += 1
    return path


def track_title(track: Track) -> str:
    title = track.title or "Без названия"
    if track.version:
        title = f"{title} ({track.version})"
    return title


def track_artists(track: Track) -> str:
    names = [artist.name for artist in (track.artists or []) if artist.name]
    return ", ".join(names) or "Неизвестный исполнитель"


def track_album(track: Track) -> str:
    if track.albums:
        album = track.albums[0]
        if album.title:
            return f"{album.title} ({album.version})" if album.version else album.title
    return ""


def track_meta(track: Track) -> str:
    album = track_album(track)
    return f"{track_artists(track)} · {album}" if album else track_artists(track)


class OfflineArtist:
    """Исполнитель для офлайн-списка."""

    __slots__ = ("name",)

    def __init__(self, name: str) -> None:
        self.name = name


class OfflineAlbum:
    """Альбом для офлайн-списка."""

    __slots__ = ("title", "version")

    def __init__(self, title: str, version: str = "") -> None:
        self.title = title
        self.version = version or None


class OfflineTrack:
    """Минимальные данные трека, которые нужны интерфейсу без сети."""

    __slots__ = (
        "id",
        "title",
        "version",
        "artists",
        "albums",
        "duration_ms",
        "cover_uri",
        "available",
        "_local_cover",
    )

    def __init__(
        self,
        track_id: int,
        title: str,
        artists: list[str],
        album: str = "",
        album_version: str = "",
        duration_ms: int = 0,
        cover_uri: str = "",
        local_cover: str = "",
    ) -> None:
        self.id = int(track_id)
        self.title = title or "Без названия"
        self.version = None
        self.artists = [OfflineArtist(name) for name in artists]
        self.albums = [OfflineAlbum(album, album_version)] if album else []
        self.duration_ms = max(0, int(duration_ms))
        self.cover_uri = cover_uri or ""
        self.available = True
        self._local_cover = local_cover or ""

    def get_cover_url(self, size: str = "200x200") -> str:
        if self._local_cover:
            return f"local-cover:{self._local_cover}"
        if not self.cover_uri:
            return ""
        return f"https://{self.cover_uri.replace('%%', size)}"


def _is_offline_error(exc: Exception) -> bool:
    """Похоже ли исключение на отсутствие сети, а не на проблему входа."""
    if isinstance(exc, UnauthorizedError):
        return False
    if isinstance(exc, (OSError, NetworkError, TimedOutError)):
        return True
    return isinstance(exc, requests.exceptions.RequestException)


def _is_not_found_error(exc: Exception) -> bool:
    """Ошибка «объект не найден» у конкретного трека/альбома."""
    text = str(exc).strip().lower()
    return (
        "not found" in text
        or "not_found" in text
        or "не найден" in text
    )


def format_duration(ms: int | None) -> str:
    total = max(0, int((ms or 0) / 1000))
    minutes, seconds = divmod(total, 60)
    if minutes >= 60:
        hours, minutes = divmod(minutes, 60)
        return f"{hours}:{minutes:02d}:{seconds:02d}"
    return f"{minutes}:{seconds:02d}"


class MusicService:
    def __init__(self) -> None:
        self._client: Client | None = None
        self._token: str | None = None
        self._lock = threading.RLock()
        self._liked_lock = threading.RLock()
        self._echo_lock = threading.RLock()
        self._echo_cache: dict[str, Any] | None = None
        self._echo_cache_at = 0.0
        self.last_download_index_error = ""
        self._downloads_lock = threading.RLock()
        self._downloads_snapshot_key: tuple | None = None
        self._downloads_snapshot_index: dict[int, list[str]] = {}
        self._downloads_snapshot_reverse: dict[str, int] = {}
        self._downloads_snapshot_raw: dict[str, Any] = {}
        self._track_download_locks_guard = threading.Lock()
        self._track_download_locks: dict[int, threading.RLock] = {}
        self._liked_ids: list[int] = []
        self._liked_set: set[int] = set()
        self._likes_cache: dict[str, Any] | None = None
        self._file_meta_cache: dict[str, tuple[float, int, dict[str, Any]]] = {}
        self._offline_tracks_cache: list[OfflineTrack] | None = None
        self._offline_mode = False
        self._active_load: int | None = None
        self._device_client: Client | None = None
        self._album_index_lock = threading.RLock()
        self._album_index: dict[int, dict[int, int]] = {}
        self._image_lock = threading.RLock()
        self._image_cache: dict[str, bytes] = {}
        self._artist_cover: dict[int, str] = {}

    # ------------------------------------------------------------------ auth

    @property
    def is_ready(self) -> bool:
        return self._client is not None

    def restore(self, token: str, force_offline: bool = False) -> dict[str, Any]:
        if force_offline:
            cached = self._read_profile_cache()
            if cached:
                with self._lock:
                    self._client = Client(token)
                    self._token = token
                logger.info("офлайн-режим: вход по сохранённому профилю")
                cached = dict(cached)
                cached["offline"] = True
                return cached
        client = Client(token)
        try:
            client.init()
        except Exception as exc:  # noqa: BLE001
            if _is_offline_error(exc):
                cached = self._read_profile_cache()
                if cached:
                    with self._lock:
                        self._client = client
                        self._token = token
                    logger.warning("нет сети: вход по сохранённому профилю")
                    cached = dict(cached)
                    cached["offline"] = True
                    return cached
            raise _translate_error(exc) from exc
        with self._lock:
            self._client = client
            self._token = token
        profile = self.profile()
        self._write_profile_cache(profile)
        return profile

    def request_device_code(self) -> dict[str, Any]:
        """Код для входа через браузер (OAuth Device Flow)."""
        client = Client()
        try:
            code = client.request_device_code(
                device_name=device_display_name()
            )
        except Exception as exc:  # noqa: BLE001
            logger.warning(
                "device auth: не удалось получить код: %s",
                exc,
                exc_info=True,
            )
            raise _translate_error(exc) from exc
        with self._lock:
            self._device_client = client
        return {
            "device_code": str(code.device_code),
            "user_code": str(code.user_code),
            "verification_url": str(
                code.verification_url or "https://ya.ru/device"
            ),
            "expires_in": int(code.expires_in or 300),
            "interval": max(2, int(code.interval or 5)),
        }

    def poll_device_token(self, device_code: str) -> str | None:
        """Возвращает access_token после подтверждения или None."""
        with self._lock:
            client = self._device_client
        if client is None:
            return None
        try:
            token = client.poll_device_token(str(device_code))
        except Exception as exc:  # noqa: BLE001
            logger.warning(
                "device auth: не удалось проверить код: %s",
                exc,
                exc_info=True,
            )
            raise _translate_error(exc) from exc
        if token is None:
            return None
        return str(token.access_token)

    def fetch_avatar_url(self) -> str:
        """Аватар аккаунта из Яндекс ID (если доступен)."""
        token = self._token
        if not token:
            return ""
        try:
            response = requests.get(
                "https://login.yandex.ru/info",
                params={"format": "json"},
                headers={"Authorization": f"OAuth {token}"},
                timeout=10,
            )
            if response.status_code != 200:
                return ""
            data = response.json()
            avatar_id = str(data.get("default_avatar_id") or "")
            if data.get("is_avatar_empty") or not avatar_id:
                self._forget_avatar_cache()
                return ""
            url = f"https://avatars.yandex.net/get-yapic/{avatar_id}/islands-200"
            self._cache_avatar_image(url)
            return url
        except Exception:  # noqa: BLE001
            return ""

    @staticmethod
    def _cache_avatar_image(url: str) -> None:
        try:
            response = requests.get(
                url,
                timeout=10,
                headers={"User-Agent": "KiroshiPlayer/1.0"},
            )
            if response.status_code != 200 or not response.content:
                return
            AVATAR_CACHE_PATH.parent.mkdir(parents=True, exist_ok=True)
            tmp = AVATAR_CACHE_PATH.with_name(
                f"{AVATAR_CACHE_PATH.name}.{uuid.uuid4().hex[:8]}.tmp"
            )
            tmp.write_bytes(response.content)
            tmp.replace(AVATAR_CACHE_PATH)
        except (OSError, requests.exceptions.RequestException):
            pass

    @staticmethod
    def _forget_avatar_cache() -> None:
        try:
            AVATAR_CACHE_PATH.unlink(missing_ok=True)
        except OSError:
            pass

    @staticmethod
    def cached_avatar_path() -> Path | None:
        try:
            if AVATAR_CACHE_PATH.is_file() and AVATAR_CACHE_PATH.stat().st_size:
                return AVATAR_CACHE_PATH
        except OSError:
            pass
        return None

    def logout(self) -> None:
        with self._lock:
            self._client = None
            self._token = None
        with self._liked_lock:
            self._liked_ids = []
            self._liked_set = set()
            self._likes_cache = None
        self._offline_tracks_cache = None
        for path in (PROFILE_CACHE_PATH, LIKES_CACHE_PATH, AVATAR_CACHE_PATH):
            try:
                path.unlink(missing_ok=True)
            except OSError:
                pass
        try:
            shutil.rmtree(OFFLINE_COVER_DIR)
        except OSError:
            pass

    def get_track(self, track_id: int) -> Track:
        def _load(client: Client) -> Any:
            return client.tracks([int(track_id)])

        result = self._call(_load)
        for item in result or []:
            if item is not None:
                return item
        raise ServiceError("Трек не найден")

    def album_with_tracks(self, album_id: int) -> tuple[Any, list[Track]]:
        """Альбом с полной информацией и треками по порядку."""

        def _load(client: Client) -> Any:
            return client.albums_with_tracks(int(album_id))

        album = self._call(_load)
        if album is None:
            raise ServiceError("Альбом не найден")
        tracks: list[Track] = []
        seen: set[int] = set()
        for volume in getattr(album, "volumes", None) or []:
            for track in volume or []:
                try:
                    track_id = int(track.id)
                except (TypeError, ValueError):
                    continue
                if track_id in seen:
                    continue
                seen.add(track_id)
                tracks.append(track)
        return album, tracks

    def artist_tracks_page(
        self,
        artist_id: int,
        page: int = 0,
        page_size: int = 100,
    ) -> tuple[list[Track], bool]:
        """Одна страница треков исполнителя и признак наличия следующей."""
        try:
            artist_id = int(artist_id)
        except (TypeError, ValueError):
            return [], False
        if artist_id <= 0:
            return [], False
        page = max(0, int(page))
        page_size = max(1, min(100, int(page_size)))

        def _load(client: Client) -> Any:
            return client.artists_tracks(
                artist_id, page=page, page_size=page_size
            )

        data = self._call(_load)
        raw_tracks = getattr(data, "tracks", None) or []
        result: list[Track] = []
        seen: set[int] = set()
        for track in raw_tracks:
            try:
                track_id = int(track.id)
            except (TypeError, ValueError):
                continue
            if track_id in seen:
                continue
            artist_ids = {
                int(getattr(artist, "id", 0) or 0)
                for artist in (getattr(track, "artists", None) or [])
            }
            if artist_ids and artist_id not in artist_ids:
                continue
            seen.add(track_id)
            result.append(track)
        return result, len(raw_tracks) >= page_size

    def artist_tracks(
        self, artist_id: int, limit: int = 200
    ) -> list[Track]:
        """Первые страницы треков исполнителя (для совместимости)."""
        result: list[Track] = []
        seen: set[int] = set()
        page = 0
        while len(result) < limit:
            tracks, has_more = self.artist_tracks_page(
                artist_id, page, 100
            )
            for track in tracks:
                try:
                    track_id = int(track.id)
                except (TypeError, ValueError):
                    continue
                if track_id in seen:
                    continue
                seen.add(track_id)
                result.append(track)
                if len(result) >= limit:
                    break
            if not has_more:
                break
            page += 1
        return result

    def artist_albums(
        self, artist_id: int, limit: int = 100
    ) -> list[Any]:
        """Альбомы исполнителя для страницы «Все альбомы»."""

        def _load(client: Client) -> Any:
            return client.artists_direct_albums(
                int(artist_id),
                page=0,
                page_size=max(1, min(100, int(limit))),
                sort_by="year",
            )

        result = self._call(_load)
        return list(getattr(result, "albums", None) or [])

    def albums_with_tracks(
        self, album_ids: list[int]
    ) -> list[tuple[Any, list[Track]]]:
        """Загружает несколько альбомов вместе с треками."""
        result: list[tuple[Any, list[Track]]] = []
        for raw in album_ids:
            try:
                album_id = int(raw)
            except (TypeError, ValueError):
                continue
            if album_id <= 0:
                continue
            try:
                album, tracks = self.album_with_tracks(album_id)
            except Exception as exc:  # noqa: BLE001
                logger.warning(
                    "album tracks load failed album=%s: %s", album_id, exc
                )
                continue
            if album is not None:
                result.append((album, list(tracks or [])))
        return result

    @staticmethod
    def album_directory(destination: Path, title: str) -> Path:
        """Папка альбома внутри каталога загрузок."""
        name = _safe_filename(
            str(title or "").strip() or "Альбом", limit=90
        )
        if name == "track":
            name = "Альбом"
        return Path(destination) / name

    def profile(self) -> dict[str, Any]:
        client = self._require_client()
        try:
            status = client.me or client.account_status()
        except Exception as exc:  # noqa: BLE001
            raise _translate_error(exc) from exc
        account = getattr(status, "account", None) if status else None
        name = (
            getattr(account, "display_name", None)
            or getattr(account, "first_name", None)
            or getattr(account, "login", None)
            or "Слушатель"
        )
        email = getattr(status, "default_email", None) if status else None
        login = getattr(account, "login", None) if account else None
        plus = getattr(status, "plus", None) if status else None
        return {
            "name": name,
            "login": login or "",
            "email": email or "",
            "uid": getattr(account, "uid", None) if account else None,
            "has_plus": bool(getattr(plus, "has_plus", False)),
        }

    @staticmethod
    def _read_profile_cache() -> dict[str, Any] | None:
        try:
            data = json.loads(
                PROFILE_CACHE_PATH.read_text(encoding="utf-8")
            )
        except (OSError, ValueError):
            return None
        if not isinstance(data, dict) or not data.get("name"):
            return None
        return data

    @staticmethod
    def _write_profile_cache(profile: dict[str, Any]) -> None:
        try:
            PROFILE_CACHE_PATH.parent.mkdir(parents=True, exist_ok=True)
            tmp = PROFILE_CACHE_PATH.with_name(
                f"{PROFILE_CACHE_PATH.name}.{uuid.uuid4().hex[:8]}.tmp"
            )
            tmp.write_text(
                json.dumps(profile, ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
            tmp.replace(PROFILE_CACHE_PATH)
        except OSError:
            pass

    def cache_profile(self, profile: dict[str, Any]) -> None:
        """Сохраняет профиль, чтобы открыть приложение без сети."""
        if profile:
            self._write_profile_cache(profile)

    # ------------------------------------------------------------------ data

    def _require_client(self) -> Client:
        if self._client is None:
            raise AuthError("Нужно войти в аккаунт.")
        return self._client

    def _call(self, fn: Callable[..., Any], *args: Any, **kwargs: Any) -> Any:
        client = self._require_client()
        try:
            with self._lock:
                return fn(client, *args, **kwargs)
        except AuthError:
            raise
        except Exception as exc:  # noqa: BLE001
            raise _translate_error(exc) from exc

    def genres(self) -> list[dict[str, Any]]:
        """Все жанры Яндекс Музыки, включая поджанры и metatag id."""

        def _load(client: Client) -> Any:
            return client.genres()

        raw_genres = self._call(_load) or []
        result: list[dict[str, Any]] = []

        def add_genre(raw: Any, parent_id: str = "") -> None:
            genre_id = str(getattr(raw, "id", "") or "").strip()
            title = str(
                getattr(raw, "full_title", None)
                or getattr(raw, "title", "")
                or genre_id
            ).strip()
            if not title:
                return
            url_part = str(getattr(raw, "url_part", "") or "").strip()
            result.append(
                {
                    "id": genre_id,
                    "title": title,
                    "metatag_id": url_part or genre_id,
                    "parent_id": parent_id,
                    "show_in_menu": bool(
                        getattr(raw, "show_in_menu", False)
                    ),
                    "color": getattr(raw, "color", None) or "",
                    "weight": int(getattr(raw, "weight", 0) or 0),
                }
            )
            for sub in getattr(raw, "sub_genres", None) or []:
                add_genre(sub, genre_id)

        for raw in raw_genres:
            add_genre(raw)
        return result

    def search_tracks(self, text: str, limit: int = 50) -> list[Track]:
        """Ищет треки по запросу в Яндекс Музыке."""
        query = str(text or "").strip()
        if not query:
            return []

        def _load(client: Client) -> Any:
            return client.search(query, type_="track", playlist_in_best=False)

        found = self._call(_load)
        section = getattr(found, "tracks", None)
        results = getattr(section, "results", None) or []
        tracks: list[Track] = []
        seen: set[int] = set()
        for item in results:
            track = getattr(item, "track", None) or item
            if track is None:
                continue
            try:
                track_id = int(getattr(track, "id", 0) or 0)
            except (TypeError, ValueError):
                continue
            if not track_id or track_id in seen:
                continue
            seen.add(track_id)
            tracks.append(track)
            if len(tracks) >= limit:
                break
        return tracks

    def genre_playlists(
        self, metatag_id: str, limit: int = 30
    ) -> list[dict[str, Any]]:
        """Плейлисты Яндекс Музыки для жанра (metatag)."""
        tag = str(metatag_id or "").strip()
        if not tag:
            return []

        def _load(client: Client) -> Any:
            return client.metatag_playlists(tag, limit=limit)

        data = self._call(_load)
        playlists: list[dict[str, Any]] = []
        for item in getattr(data, "playlists", None) or []:
            try:
                kind = int(getattr(item, "kind", 0) or 0)
                uid = int(getattr(item, "uid", 0) or 0)
            except (TypeError, ValueError):
                kind, uid = 0, 0
            uuid = str(getattr(item, "playlist_uuid", "") or "").strip()
            title = str(getattr(item, "title", "") or "").strip()
            cover = ""
            for source in (
                getattr(item, "cover", None),
                getattr(item, "cover_without_text", None),
            ):
                if source is None:
                    continue
                for method_name in ("get_url", "getUrl"):
                    method = getattr(source, method_name, None)
                    if not callable(method):
                        continue
                    try:
                        cover = str(method(0, "400x400") or "")
                    except TypeError:
                        try:
                            cover = str(method(size="400x400") or "")
                        except Exception:  # noqa: BLE001
                            cover = ""
                    except Exception:  # noqa: BLE001
                        cover = ""
                    if cover:
                        break
                if cover:
                    break
            if not cover:
                cover = str(
                    getattr(item, "image", None)
                    or getattr(item, "og_image", None)
                    or ""
                )
            count = int(getattr(item, "track_count", 0) or 0)
            if count <= 0:
                count = len(getattr(item, "tracks", None) or [])
            playlists.append(
                {
                    "uuid": uuid,
                    "uid": uid,
                    "kind": kind,
                    "title": title or "Без названия",
                    "cover": cover,
                    "tracks": count,
                }
            )
        return playlists

    def genre_playlist_tracks(self, playlist: dict[str, Any]) -> list[Track]:
        """Загружает треки выбранного плейлиста жанра."""
        uuid = str(playlist.get("uuid") or "").strip()
        uid = playlist.get("uid")
        kind = playlist.get("kind")
        if not uuid and not (uid and kind):
            return []

        def _load(client: Client) -> Any:
            if uuid:
                return client.playlist(uuid)
            return client.users_playlists(int(kind), int(uid))

        data = self._call(_load)
        one = data if not isinstance(data, list) else (data[0] if data else None)
        tracks: list[Track] = []
        for short in getattr(one, "tracks", None) or []:
            track = getattr(short, "track", None) or short
            if track is not None:
                tracks.append(track)
        return tracks

    # ------------------------------------------------------------------ echo

    @staticmethod
    def _echo_cover(item: Any, size: str = "400x400") -> str:
        """Достаёт ссылку на обложку из плейлиста или альбома."""
        for source in (
            getattr(item, "cover", None),
            getattr(item, "cover_without_text", None),
        ):
            if source is None:
                continue
            for method_name in ("get_url", "getUrl"):
                method = getattr(source, method_name, None)
                if not callable(method):
                    continue
                try:
                    url = str(method(0, size) or "")
                except TypeError:
                    try:
                        url = str(method(size=size) or "")
                    except Exception:  # noqa: BLE001
                        url = ""
                except Exception:  # noqa: BLE001
                    url = ""
                if url:
                    return url
        for raw in (
            getattr(item, "cover_uri", None),
            getattr(item, "image", None),
            getattr(item, "og_image", None),
        ):
            if not isinstance(raw, str) or not raw.strip():
                continue
            url = raw.strip().replace("%%", size)
            if url.startswith("//"):
                return f"https:{url}"
            if not url.startswith(("http://", "https://")):
                return f"https://{url}"
            return url
        return ""

    @classmethod
    def _echo_playlist(cls, item: Any) -> dict[str, Any]:
        try:
            uid = int(getattr(item, "uid", 0) or 0)
        except (TypeError, ValueError):
            uid = 0
        try:
            kind = int(getattr(item, "kind", 0) or 0)
        except (TypeError, ValueError):
            kind = 0
        count = int(getattr(item, "track_count", 0) or 0)
        if count <= 0:
            count = len(getattr(item, "tracks", None) or [])
        owner = getattr(item, "owner", None)
        return {
            "uuid": str(getattr(item, "playlist_uuid", "") or "").strip(),
            "uid": uid,
            "kind": kind,
            "title": str(getattr(item, "title", "") or "Плейлист").strip(),
            "cover": cls._echo_cover(item),
            "tracks": count,
            "description": str(
                getattr(item, "description", "") or ""
            ).strip(),
            "artist": str(getattr(owner, "name", "") or "").strip(),
            "album_id": 0,
            "kind_label": "playlist",
        }

    @classmethod
    def _echo_album(cls, item: Any) -> dict[str, Any]:
        try:
            album_id = int(getattr(item, "id", 0) or 0)
        except (TypeError, ValueError):
            album_id = 0
        names: list[str] = []
        for artist in getattr(item, "artists", None) or []:
            name = str(getattr(artist, "name", "") or "").strip()
            if name:
                names.append(name)
        count = int(getattr(item, "track_count", 0) or 0)
        return {
            "uuid": "",
            "uid": 0,
            "kind": 0,
            "title": str(getattr(item, "title", "") or "Альбом").strip(),
            "cover": cls._echo_cover(item),
            "tracks": count,
            "description": str(getattr(item, "year", "") or "").strip(),
            "artist": ", ".join(names),
            "album_id": album_id,
            "kind_label": "album",
        }

    @classmethod
    def _echo_tag_section(
        cls,
        client: Client,
        tag_id: str,
        fallback_title: str,
        limit: int = 12,
    ) -> dict[str, Any]:
        title = fallback_title
        playlists: list[dict[str, Any]] = []
        seen: set[str] = set()
        try:
            tag_result = client.tags(tag_id)
            tag = getattr(tag_result, "tag", None)
            title = str(getattr(tag, "name", "") or fallback_title)
            ids: list[str] = []
            for entry in getattr(tag_result, "ids", None) or []:
                try:
                    playlist_id = f"{int(entry.uid)}:{int(entry.kind)}"
                except (AttributeError, TypeError, ValueError):
                    continue
                if playlist_id not in seen:
                    seen.add(playlist_id)
                    ids.append(playlist_id)
                if len(ids) >= limit:
                    break
            if ids:
                result = client.playlists(ids)
                for item in getattr(result, "playlists", None) or []:
                    payload = cls._echo_playlist(item)
                    playlists.append(payload)
        except Exception as exc:  # noqa: BLE001
            logger.warning("echo tag %s failed: %s", tag_id, exc)
        return {
            "title": title,
            "tag": tag_id,
            "playlists": playlists,
        }

    @classmethod
    def _echo_search_playlists(
        cls,
        client: Client,
        query: str,
        limit: int = 12,
    ) -> list[dict[str, Any]]:
        result: list[dict[str, Any]] = []
        seen: set[str] = set()
        try:
            found = client.search(
                query, type_="playlist", playlist_in_best=False
            )
            section = getattr(found, "playlists", None)
            for item in getattr(section, "results", None) or []:
                playlist = getattr(item, "playlist", None) or item
                payload = cls._echo_playlist(playlist)
                key = payload["uuid"] or (
                    f"{payload['uid']}:{payload['kind']}"
                    if payload["uid"] and payload["kind"]
                    else payload["title"]
                )
                if key in seen:
                    continue
                seen.add(key)
                result.append(payload)
                if len(result) >= limit:
                    break
        except Exception as exc:  # noqa: BLE001
            logger.warning("echo search playlists %s failed: %s", query, exc)
        return result

    @classmethod
    def _echo_search_albums(
        cls,
        client: Client,
        query: str,
        limit: int = 12,
    ) -> list[dict[str, Any]]:
        result: list[dict[str, Any]] = []
        seen: set[int] = set()
        try:
            found = client.search(
                query, type_="album", playlist_in_best=False
            )
            section = getattr(found, "albums", None)
            for item in getattr(section, "results", None) or []:
                album = getattr(item, "album", None) or item
                payload = cls._echo_album(album)
                album_id = int(payload.get("album_id") or 0)
                if album_id <= 0 or album_id in seen:
                    continue
                seen.add(album_id)
                result.append(payload)
                if len(result) >= limit:
                    break
        except Exception as exc:  # noqa: BLE001
            logger.warning("echo search albums %s failed: %s", query, exc)
        return result

    @staticmethod
    def _season_tag() -> tuple[str, str]:
        month = time.localtime().tm_mon
        if month in (12, 1, 2):
            return "winter", "Зимняя"
        if month in (3, 4, 5):
            return "spring", "Весенняя"
        if month in (6, 7, 8):
            return "summer", "Летняя"
        return "autumn", "Осенняя"

    def echo_catalog(self, force: bool = False) -> dict[str, Any]:
        """Подборки «Эха»: сезон, страна, настроения, жанры и хиты."""
        now = time.time()
        with self._echo_lock:
            if (
                not force
                and self._echo_cache is not None
                and now - self._echo_cache_at < 600
            ):
                return self._echo_cache

        def _load(client: Client) -> dict[str, Any]:
            catalog: dict[str, Any] = {
                "categories": [],
                "season": {},
                "country": {},
                "sections": [],
            }
            try:
                trees = getattr(client.metatags(), "trees", None) or []
                for tree in trees:
                    items: list[dict[str, str]] = []
                    for leaf in getattr(tree, "leaves", None) or []:
                        tag = str(getattr(leaf, "tag", "") or "").strip()
                        title = str(
                            getattr(leaf, "title", "") or tag
                        ).strip()
                        title = title.replace("🎬 ", "").strip()
                        if tag and title:
                            items.append({"tag": tag, "title": title})
                    navigation_id = str(
                        getattr(tree, "navigation_id", "") or ""
                    ).strip()
                    if navigation_id and items:
                        catalog["categories"].append(
                            {
                                "id": navigation_id,
                                "title": str(
                                    getattr(tree, "title", "") or ""
                                ).strip(),
                                "items": items,
                            }
                        )
            except Exception as exc:  # noqa: BLE001
                logger.warning("echo metatags failed: %s", exc)

            season_tag, season_title = self._season_tag()
            catalog["season"] = self._echo_tag_section(
                client, season_tag, season_title, 14
            )

            country_tag = "belarus"
            country_title = "Популярно в Беларуси"
            try:
                chart = client.chart()
                menu = getattr(chart, "menu", None)
                for item in getattr(menu, "items", None) or []:
                    if getattr(item, "selected", False):
                        country_tag = (
                            str(getattr(item, "url", "") or "").strip()
                            or country_tag
                        )
                        break
            except Exception as exc:  # noqa: BLE001
                logger.warning("echo chart failed: %s", exc)
            catalog["country"] = self._echo_tag_section(
                client, country_tag, country_title, 14
            )

            editorial = self._echo_search_playlists(
                client, "Выбор редакции", 14
            )
            superhits = self._echo_search_playlists(
                client, "Суперхиты", 14
            )
            newhits = self._echo_tag_section(
                client, "newhits", "Новые хиты", 14
            ).get("playlists") or self._echo_search_playlists(
                client, "Новые хиты", 14
            )
            comments = self._echo_search_albums(
                client, "Альбомы с комментариями", 14
            )
            catalog["sections"] = [
                {
                    "id": "comments",
                    "title": "Альбомы с комментариями",
                    "kind": "albums",
                    "items": comments,
                },
                {
                    "id": "editorial",
                    "title": "Выбор редакции",
                    "kind": "playlists",
                    "items": editorial,
                },
                {
                    "id": "superhits",
                    "title": "Суперхиты",
                    "kind": "playlists",
                    "items": superhits,
                },
                {
                    "id": "newhits",
                    "title": "Новые хиты",
                    "kind": "playlists",
                    "items": newhits,
                },
            ]
            return catalog

        catalog = self._call(_load)
        with self._echo_lock:
            self._echo_cache = catalog
            self._echo_cache_at = time.time()
        return catalog

    def echo_album_tracks(self, album_id: int) -> list[Track]:
        """Треки альбома из подборки «Альбомы с комментариями»."""
        album, tracks = self.album_with_tracks(int(album_id))
        return tracks if album is not None else []

    def liked_track_ids(self) -> list[int]:
        """Список id треков «Мои звёзды» (сверху — недавно добавленные)."""

        def _load(client: Client) -> Any:
            return client.users_likes_tracks()

        tracks_list = self._call(_load)
        ids: list[int] = []
        items = getattr(tracks_list, "tracks", None) or []
        for short in items:
            raw = getattr(short, "id", None)
            if raw is None:
                composite = getattr(short, "track_id", None)
                raw = str(composite).split(":", 1)[0] if composite else None
            try:
                ids.append(int(raw))
            except (TypeError, ValueError):
                continue
        with self._liked_lock:
            self._liked_ids = ids
            self._liked_set = set(ids)
        self._remember_liked_ids(ids)
        return ids

    def tracks_by_ids(self, ids: Sequence[int]) -> list[Track]:
        """Загружает полные треки пачками и сохраняет исходный порядок."""

        def _load(client: Client, chunk: list[int]) -> Any:
            return client.tracks(chunk)

        result: dict[int, Track] = {}
        clean = [int(i) for i in ids]
        for start in range(0, len(clean), 100):
            chunk = clean[start : start + 100]
            try:
                loaded = self._call(_load, chunk) or []
            except ServiceError as exc:
                if not _is_not_found_error(exc):
                    raise
                # Один недоступный трек не должен ломать всю пачку:
                # повторяем запрос по одному и пропускаем отсутствующие.
                loaded = []
                for track_id in chunk:
                    try:
                        items = self._call(_load, [track_id]) or []
                    except ServiceError as item_exc:
                        if _is_not_found_error(item_exc):
                            continue
                        raise
                    loaded.extend(items)
            for track in loaded:
                try:
                    result[int(track.id)] = track
                except (TypeError, ValueError):
                    continue
        ordered = [result[i] for i in clean if i in result]
        with self._liked_lock:
            self._liked_set.update(int(track.id) for track in ordered)
        self._remember_track_metadata(ordered)
        return ordered

    @staticmethod
    def _empty_likes_cache() -> dict[str, Any]:
        return {"ids": [], "tracks": {}}

    def cached_liked_ids(self) -> set[int]:
        """ID «Звёзд» из локального кэша без обращения к сети."""
        with self._liked_lock:
            cache = self._get_likes_cache()
            return {
                track_id
                for track_id in (
                    self._cache_id(value) for value in cache.get("ids", [])
                )
                if track_id > 0
            }

    def _get_likes_cache(self) -> dict[str, Any]:
        """Кэш «Моих звёзд» читается один раз, дальше живёт в памяти."""
        if self._likes_cache is not None:
            return self._likes_cache
        cache = self._empty_likes_cache()
        try:
            raw = json.loads(LIKES_CACHE_PATH.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            raw = None
        if isinstance(raw, dict):
            ids: list[int] = []
            for value in raw.get("ids") or []:
                try:
                    ids.append(int(value))
                except (TypeError, ValueError):
                    continue
            tracks = raw.get("tracks")
            cache = {
                "ids": ids,
                "tracks": tracks if isinstance(tracks, dict) else {},
            }
        self._likes_cache = cache
        return cache

    def _write_likes_cache(self) -> None:
        cache = self._get_likes_cache()
        try:
            LIKES_CACHE_PATH.parent.mkdir(parents=True, exist_ok=True)
            tmp = LIKES_CACHE_PATH.with_name(
                f"{LIKES_CACHE_PATH.name}.{uuid.uuid4().hex[:8]}.tmp"
            )
            tmp.write_text(
                json.dumps(cache, ensure_ascii=False, separators=(",", ":")),
                encoding="utf-8",
            )
            tmp.replace(LIKES_CACHE_PATH)
        except OSError:
            pass

    @staticmethod
    def _limit_likes_metadata(
        tracks: dict[str, Any], ids: list[int]
    ) -> dict[str, Any]:
        if len(tracks) <= LIKES_CACHE_TRACK_LIMIT:
            return tracks
        allowed = {str(value) for value in ids[:LIKES_CACHE_TRACK_LIMIT]}
        return {key: value for key, value in tracks.items() if key in allowed}

    def _remember_liked_ids(self, ids: Sequence[int]) -> None:
        clean: list[int] = []
        for value in ids:
            try:
                clean.append(int(value))
            except (TypeError, ValueError):
                continue
        with self._liked_lock:
            cache = self._get_likes_cache()
            allowed = set(clean)
            cache["ids"] = clean
            cache["tracks"] = self._limit_likes_metadata(
                {
                    key: value
                    for key, value in cache["tracks"].items()
                    if self._cache_id(key) in allowed
                },
                clean,
            )
            self._write_likes_cache()

    @staticmethod
    def _cache_id(value: Any) -> int:
        try:
            return int(value)
        except (TypeError, ValueError):
            return 0

    @staticmethod
    def _track_snapshot(track: Track) -> dict[str, Any]:
        album = track.albums[0] if getattr(track, "albums", None) else None
        return {
            "title": str(getattr(track, "title", "") or ""),
            "artists": [
                str(artist.name)
                for artist in (getattr(track, "artists", None) or [])
                if getattr(artist, "name", None)
            ],
            "album": str(getattr(album, "title", "") or ""),
            "album_version": str(getattr(album, "version", "") or ""),
            "duration_ms": int(getattr(track, "duration_ms", 0) or 0),
            "cover_uri": str(getattr(track, "cover_uri", "") or ""),
        }

    def _remember_track_metadata(self, tracks: Sequence[Track]) -> None:
        if not tracks:
            return
        with self._liked_lock:
            cache = self._get_likes_cache()
            allowed = set(cache["ids"])
            for track in tracks:
                track_id = self._cache_id(getattr(track, "id", 0))
                if track_id <= 0 or (allowed and track_id not in allowed):
                    continue
                cache["tracks"][str(track_id)] = self._track_snapshot(track)
            cache["tracks"] = self._limit_likes_metadata(
                cache["tracks"], cache["ids"]
            )
            self._write_likes_cache()

    def offline_likes_tracks(self) -> list[OfflineTrack]:
        """Скачанные треки из «Моих звёзд» для работы без интернета."""
        with self._liked_lock:
            cache = self._get_likes_cache()
            ids = list(cache["ids"])
            metadata = dict(cache["tracks"])
        if not ids:
            return []
        result: list[OfflineTrack] = []
        with self._downloads_lock:
            index = self._read_download_index()
            for track_id in ids:
                path: Path | None = None
                for raw in index.get(track_id, []):
                    candidate = Path(raw)
                    try:
                        if (
                            candidate.is_file()
                            and candidate.stat().st_size > 0
                        ):
                            path = candidate
                            break
                    except OSError:
                        continue
                if path is None:
                    continue
                result.append(
                    self._offline_track(
                        track_id, metadata.get(str(track_id)), path
                    )
                )
        return result

    def offline_downloaded_tracks(self) -> list[OfflineTrack]:
        """Все доступные скачанные треки — источник для офлайн-орбиты."""
        if self._offline_tracks_cache is not None:
            return list(self._offline_tracks_cache)
        with self._liked_lock:
            metadata = dict(self._get_likes_cache()["tracks"])
        result: list[OfflineTrack] = []
        with self._downloads_lock:
            index = self._read_download_index()
            for track_id, paths in index.items():
                path: Path | None = None
                for raw in paths:
                    candidate = Path(raw)
                    try:
                        if (
                            candidate.is_file()
                            and candidate.stat().st_size > 0
                        ):
                            path = candidate
                            break
                    except OSError:
                        continue
                if path is not None:
                    result.append(
                        self._offline_track(
                            track_id, metadata.get(str(track_id)), path
                        )
                    )
        self._offline_tracks_cache = result
        return list(result)

    def _offline_track(
        self,
        track_id: int,
        info: Any,
        path: Path,
    ) -> OfflineTrack:
        data = info if isinstance(info, dict) else {}
        file_data = self._file_metadata(path, track_id)
        title = str(data.get("title") or "").strip()
        if not title:
            title = str(file_data.get("title") or "").strip()
        artists = [
            str(name)
            for name in (data.get("artists") or [])
            if str(name).strip()
        ]
        if not artists:
            artists = list(file_data.get("artists") or [])
        album = str(data.get("album") or "").strip()
        if not album:
            album = str(file_data.get("album") or "").strip()
        album_version = str(data.get("album_version") or "").strip()
        stem = path.stem.strip()
        parsed_artist, parsed_album, parsed_title, _number = (
            parse_filename_tags(stem)
        )
        title_stem = re.sub(r"^\d+[.)]\s*", "", stem)
        artist_part, separator, track_part = title_stem.partition(" - ")
        if not title or looks_broken_tag(title):
            title = (
                parsed_title
                or (track_part.strip() if separator else title_stem)
            )
        artists = [
            name for name in artists if not looks_broken_tag(name)
        ]
        if not artists and parsed_artist:
            artists = [parsed_artist]
        if not artists and separator and artist_part.strip():
            artists = [artist_part.strip()]
        if not album or looks_broken_tag(album):
            album = parsed_album
        album_from_folder = self._album_folder_name(path)
        if not album and album_from_folder:
            album = album_from_folder
        if not artists and album_from_folder:
            artist_folder = path.parent.parent
            artist_cover = artist_folder / "artist.jpg"
            try:
                has_artist_cover = artist_cover.is_file()
            except OSError:
                has_artist_cover = False
            # «2009 - Loud» — точно папка альбома, а родительская папка
            # в старой раскладке всегда была папкой исполнителя.
            year_folder = re.match(
                r"^\d{4}\s*-\s*", path.parent.name
            ) is not None
            if (has_artist_cover or year_folder) and artist_folder.name.strip():
                artists = [artist_folder.name.strip()]
        if not artists:
            artists = ["Неизвестный исполнитель"]
        duration = int(data.get("duration_ms") or 0)
        if duration <= 0:
            duration = int(file_data.get("duration_ms") or 0)
        return OfflineTrack(
            track_id,
            title,
            artists,
            album=album,
            album_version=album_version,
            duration_ms=duration,
            cover_uri=str(data.get("cover_uri") or ""),
            local_cover=str(file_data.get("cover_path") or ""),
        )

    def _file_metadata(self, path: Path, track_id: int) -> dict[str, Any]:
        key = str(path)
        try:
            stat = path.stat()
        except OSError:
            return {}
        cached = self._file_meta_cache.get(key)
        if cached is not None:
            mtime, size, data = cached
            if mtime == stat.st_mtime and size == stat.st_size:
                return dict(data)
        data = self._read_audio_metadata(path)
        cover = data.pop("cover", b"")
        if cover:
            cover_path = self._store_offline_cover(track_id, cover)
            if cover_path:
                data["cover_path"] = str(cover_path)
        else:
            cover_path = self._find_cover_image(path)
            if cover_path is not None:
                data["cover_path"] = str(cover_path)
        self._file_meta_cache[key] = (stat.st_mtime, stat.st_size, dict(data))
        return data

    @staticmethod
    def _album_folder_name(path: Path) -> str:
        """Название папки альбома: «2026 - Название» или папка с cover.jpg."""
        folder = path.parent
        name = folder.name.strip()
        match = re.match(r"^\d{4}\s*-\s*(.+)$", name)
        if match is not None:
            return match.group(1).strip()
        try:
            has_cover = any(
                (folder / candidate).is_file()
                for candidate in ("cover.jpg", "folder.jpg")
            )
            has_artist_cover = (folder.parent / "artist.jpg").is_file()
        except OSError:
            return ""
        if has_cover or has_artist_cover:
            return name
        return ""

    @staticmethod
    def _find_cover_image(path: Path) -> Path | None:
        """Ищет cover.jpg рядом с треком или artist.jpg в папке исполнителя."""
        candidates = [path.parent / name for name in ("cover.jpg", "folder.jpg")]
        if re.match(r"^\d{4}\s*-\s*", path.parent.name):
            candidates.append(path.parent.parent / "artist.jpg")
        for candidate in candidates:
            try:
                if candidate.is_file():
                    return candidate
            except OSError:
                continue
        return None

    @staticmethod
    def _store_offline_cover(track_id: int, data: bytes) -> Path | None:
        try:
            OFFLINE_COVER_DIR.mkdir(parents=True, exist_ok=True)
            path = OFFLINE_COVER_DIR / f"{int(track_id)}.img"
            if not path.is_file() or path.stat().st_size != len(data):
                tmp = path.with_name(f"{path.name}.{uuid.uuid4().hex[:8]}.tmp")
                tmp.write_bytes(data)
                tmp.replace(path)
            return path
        except OSError:
            return None

    @staticmethod
    def _read_audio_metadata(path: Path) -> dict[str, Any]:
        """Название, исполнитель, альбом, длительность и обложка из тегов."""
        data: dict[str, Any] = {}
        suffix = path.suffix.lower()
        try:
            if suffix == ".mp3":
                from mutagen.id3 import ID3

                tags = ID3(str(path))
                title = str(tags.get("TIT2") or "").strip()
                if title:
                    data["title"] = title
                artists: list[str] = []
                frame = tags.get("TPE1")
                if frame is not None:
                    for value in frame.text:
                        artists.extend(
                            part.strip()
                            for part in str(value).split("/")
                            if part.strip()
                        )
                if artists:
                    data["artists"] = artists
                album = str(tags.get("TALB") or "").strip()
                if album:
                    data["album"] = album
                pictures = tags.getall("APIC")
                if pictures:
                    data["cover"] = bytes(pictures[0].data)
            elif suffix == ".flac":
                from mutagen.flac import FLAC

                audio = FLAC(str(path))
                tags = audio.tags or {}
                title = str(tags.get("title", [""])[0] or "").strip()
                if title:
                    data["title"] = title
                artists = [
                    str(value).strip()
                    for value in tags.get("artist", [])
                    if str(value).strip()
                ]
                if artists:
                    data["artists"] = artists
                album = str(tags.get("album", [""])[0] or "").strip()
                if album:
                    data["album"] = album
                if audio.info is not None:
                    data["duration_ms"] = max(
                        0, int(float(audio.info.length or 0) * 1000)
                    )
                if audio.pictures:
                    data["cover"] = bytes(audio.pictures[0].data)
            if "duration_ms" not in data and suffix == ".mp3":
                from mutagen import File as MutagenFile

                audio = MutagenFile(str(path))
                info = getattr(audio, "info", None)
                if info is not None:
                    data["duration_ms"] = max(
                        0, int(float(getattr(info, "length", 0) or 0) * 1000)
                    )
        except Exception:  # noqa: BLE001
            return data
        return data

    def is_liked(self, track_id: int) -> bool:
        with self._liked_lock:
            return int(track_id) in self._liked_set

    def set_like(self, track_id: int, liked: bool) -> bool:
        track_id = int(track_id)

        def _set(client: Client) -> Any:
            if liked:
                return client.users_likes_tracks_add(track_id)
            return client.users_likes_tracks_remove(track_id)

        self._call(_set)
        with self._liked_lock:
            if liked:
                self._liked_set.add(track_id)
                if track_id not in self._liked_ids:
                    self._liked_ids.insert(0, track_id)
            else:
                self._liked_set.discard(track_id)
                if track_id in self._liked_ids:
                    self._liked_ids.remove(track_id)
            snapshot = list(self._liked_ids)
        self._remember_liked_ids(snapshot)
        return liked

    def dislike_track(self, track_id: int) -> None:
        """Дизлайк: убирает трек из «Моих звёзд»."""
        track_id = int(track_id)

        def _dislike(client: Client) -> Any:
            client.users_dislikes_tracks_add(track_id)
            try:
                client.users_likes_tracks_remove(track_id)
            except Exception:  # noqa: BLE001
                pass

        self._call(_dislike)
        with self._liked_lock:
            self._liked_set.discard(track_id)
            if track_id in self._liked_ids:
                self._liked_ids.remove(track_id)
            snapshot = list(self._liked_ids)
        self._remember_liked_ids(snapshot)

    def wave_tracks(
        self,
        queue: int | None = None,
        station: str = WAVE_STATION,
    ) -> tuple[list[Track], dict[int, bool], str | None]:
        """Порция треков «Моей орбиты» — обычной или по треку."""

        def _load(client: Client) -> Any:
            return client.rotor_station_tracks(
                station, queue=queue, settings2=True
            )

        result = self._call(_load)
        tracks: list[Track] = []
        liked: dict[int, bool] = {}
        seen: set[int] = set()
        for item in getattr(result, "sequence", None) or []:
            track = getattr(item, "track", None)
            if track is None:
                continue
            try:
                track_id = int(track.id)
            except (TypeError, ValueError):
                continue
            if track_id in seen:
                continue
            seen.add(track_id)
            tracks.append(track)
            liked[track_id] = bool(getattr(item, "liked", False))
        batch_id = getattr(result, "batch_id", None)
        return tracks, liked, batch_id

    # -------------------------------------------------------------- feedback

    def wave_radio_started(self, station: str = WAVE_STATION) -> None:
        def _send(client: Client) -> Any:
            return client.rotor_station_feedback_radio_started(
                station, station
            )

        self._call(_send)

    def wave_track_started(
        self,
        track_id: int,
        batch_id: str | None = None,
        station: str = WAVE_STATION,
    ) -> None:
        def _send(client: Client) -> Any:
            return client.rotor_station_feedback_track_started(
                station, track_id, batch_id=batch_id
            )

        self._call(_send)

    def wave_track_finished(
        self,
        track_id: int,
        seconds: float,
        batch_id: str | None = None,
        station: str = WAVE_STATION,
    ) -> None:
        def _send(client: Client) -> Any:
            return client.rotor_station_feedback_track_finished(
                station, track_id, seconds, batch_id=batch_id
            )

        self._call(_send)

    def wave_skip(
        self,
        track_id: int,
        seconds: float,
        batch_id: str | None = None,
        station: str = WAVE_STATION,
    ) -> None:
        def _send(client: Client) -> Any:
            return client.rotor_station_feedback_skip(
                station, track_id, seconds, batch_id=batch_id
            )

        self._call(_send)

    # --------------------------------------------------------------- stream

    def begin_load(self, track_id: int | None) -> None:
        """Помечает трек, который сейчас реально нужен, — остальные загрузки отменяются."""
        self._active_load = track_id

    def cancel_load(self) -> None:
        """Отменяет все текущие загрузки для воспроизведения."""
        self._active_load = -1

    def _cancel_requested(self, track_id: int) -> bool:
        return self._active_load not in (None, track_id)

    def _download_to_part(
        self,
        url: str,
        track_id: int,
        cancellable: bool,
        progress=None,  # noqa: ANN001
        part_name: str | None = None,
        stop_check=None,  # noqa: ANN001
    ) -> Path:
        """Скачивание с докачкой сразу в файл, без чтения трека в память."""
        part = TRACK_CACHE_DIR / (
            part_name or f"{track_id}.download.part"
        )
        TRACK_CACHE_DIR.mkdir(parents=True, exist_ok=True)
        started = time.monotonic()
        last_error = ""
        for attempt in range(3):
            if stop_check is not None and stop_check():
                raise ServiceError("Загрузка отменена")
            existing = part.stat().st_size if part.exists() else 0
            headers = {"User-Agent": "KiroshiPlayer/1.0"}
            if existing > 0:
                headers["Range"] = f"bytes={existing}-"
            try:
                response = requests.get(
                    url, stream=True, timeout=(4, 6), headers=headers
                )
                if existing and response.status_code == 416:
                    if progress is not None:
                        progress(100)
                    return part
                if existing and response.status_code == 200:
                    existing = 0
                    part.unlink(missing_ok=True)
                response.raise_for_status()
                length = int(response.headers.get("Content-Length") or 0)
                total = existing + length
                mode = "ab" if existing else "wb"
                done = existing
                last_done = done
                last_percent = -1
                last_change = time.monotonic()
                with part.open(mode) as handle, response:
                    for chunk in response.iter_content(64 * 1024):
                        if chunk:
                            handle.write(chunk)
                            done += len(chunk)
                            if progress is not None and total > 0:
                                percent = min(99, int(done * 100 / total))
                                if percent != last_percent:
                                    last_percent = percent
                                    progress(percent)
                        now = time.monotonic()
                        if done != last_done:
                            last_done = done
                            last_change = now
                        elif now - last_change > 20:
                            raise ServiceError("Загрузка остановилась")
                        if cancellable and self._cancel_requested(track_id):
                            raise ServiceError("Загрузка отменена")
                        if stop_check is not None and stop_check():
                            raise ServiceError("Загрузка отменена")
                        if now - started > 300:
                            raise ServiceError("Загрузка слишком долгая")
                        if (
                            now - started > 10
                            and done < 256 * 1024
                        ):
                            raise SlowDownload(
                                "Слишком медленное соединение"
                            )
                if progress is not None:
                    progress(100)
                return part
            except SlowDownload:
                raise
            except (requests.Timeout, requests.ConnectionError) as exc:
                if stop_check is not None and stop_check():
                    raise ServiceError("Загрузка отменена") from exc
                has_data = part.exists() and part.stat().st_size > 0
                if not has_data and attempt >= 1:
                    raise SlowDownload(
                        "Соединение с CDN не отвечает"
                    ) from exc
                last_error = str(exc)
                logger.warning(
                    "download timeout track=%s attempt=%s: %s",
                    track_id,
                    attempt + 1,
                    exc,
                )
            except ServiceError as exc:
                if cancellable and self._cancel_requested(track_id):
                    raise
                last_error = str(exc)
                logger.warning(
                    "download attempt %s failed track=%s: %s",
                    attempt + 1,
                    track_id,
                    exc,
                )
            except Exception as exc:  # noqa: BLE001
                if stop_check is not None and stop_check():
                    raise ServiceError("Загрузка отменена") from exc
                last_error = str(exc)
                logger.warning(
                    "download attempt %s error track=%s: %s",
                    attempt + 1,
                    track_id,
                    exc,
                )
        raise ServiceError(
            last_error or "Не удалось скачать трек"
        )

    @staticmethod
    def _decrypt_file(source: Path, target: Path, key_hex: str) -> None:
        """Потоковая расшифровка AES-CTR без полного файла в памяти."""
        from Crypto.Cipher import AES

        cipher = AES.new(bytes.fromhex(key_hex), AES.MODE_CTR, nonce=bytes(12))
        with source.open("rb") as src, target.open("wb") as dst:
            while True:
                chunk = src.read(64 * 1024)
                if not chunk:
                    break
                dst.write(cipher.decrypt(chunk))

    @staticmethod
    def _store_downloaded_part(
        part: Path,
        track_id: int,
        quality: str,
        key: str | None = None,
    ) -> Path:
        """Переносит/расшифровывает .part в кэш, не загружая его целиком."""
        temporary: Path | None = None
        source = part
        try:
            if key:
                temporary = TRACK_CACHE_DIR / (
                    f"{track_id}_{quality}.{uuid.uuid4().hex[:8]}.tmp"
                )
                MusicService._decrypt_file(part, temporary, key)
                part.unlink(missing_ok=True)
                source = temporary
            with source.open("rb") as handle:
                magic = handle.read(4)
            suffix = ".flac" if magic == b"fLaC" else ".mp3"
            target = TRACK_CACHE_DIR / f"{track_id}_{quality}{suffix}"
            try:
                source.replace(target)
            except OSError:
                # Файл уже открыт плеером — кэш всё равно валиден.
                if not target.exists() or target.stat().st_size <= 4096:
                    raise
                source.unlink(missing_ok=True)
            return target
        finally:
            if temporary is not None and temporary.exists():
                try:
                    temporary.unlink()
                except OSError:
                    pass

    def _fetch_mp3(
        self,
        track_id: int,
        quality: str = "mid",
        cancellable: bool = False,
        progress=None,  # noqa: ANN001
        part_tag: str = "play",
        stop_check=None,  # noqa: ANN001
    ) -> Path:
        client = self._require_client()
        api_quality = QUALITY_PRESETS.get(quality, "hq")
        codecs = ["flac", "mp3"] if quality == "hi-res" else ["mp3"]
        with self._lock:
            info = client.tracks_file_info(
                track_id,
                quality=api_quality,
                codecs=codecs,
                transport="encraw",
            )
            download = getattr(info, "download_info", None)
            url = ""
            key = None
            transport = ""
            if download is not None:
                url = getattr(download, "url", "") or (
                    (getattr(download, "urls", None) or [""])[0]
                )
                key = getattr(download, "key", None)
                transport = getattr(download, "transport", "")
        # Скачивание — вне блокировки, иначе один медленный трек стопорит всё.
        if url:
            if cancellable and self._cancel_requested(track_id):
                raise ServiceError("Загрузка отменена")
            if stop_check is not None and stop_check():
                raise ServiceError("Загрузка отменена")
            logger.info("download start track=%s quality=%s", track_id, quality)
            primary_part = TRACK_CACHE_DIR / (
                f"{track_id}_{quality}.{part_tag}.enc.part"
            )
            try:
                part = self._download_to_part(
                    url,
                    track_id,
                    cancellable,
                    progress,
                    part_name=primary_part.name,
                    stop_check=stop_check,
                )
                logger.info(
                    "download done track=%s bytes=%s",
                    track_id,
                    part.stat().st_size,
                )
                decrypt_key = key if key and transport == "encraw" else None
                result = self._store_downloaded_part(
                    part, track_id, quality, decrypt_key
                )
                self._cleanup_download_parts(track_id, quality)
                return result
            except ServiceError as exc:
                if stop_check is not None and stop_check():
                    raise
                if cancellable and self._cancel_requested(track_id):
                    raise
                logger.warning(
                    "primary download failed track=%s: %s", track_id, exc
                )
            except Exception as exc:  # noqa: BLE001
                logger.warning(
                    "primary processing failed track=%s: %s", track_id, exc
                )
            primary_part.unlink(missing_ok=True)

        # Резервный путь: прямая ссылка /get-mp3/... (без шифрования).
        with self._lock:
            infos = client.tracks_download_info(track_id, get_direct_links=True)
        candidates = [
            item
            for item in (infos or [])
            if getattr(item, "codec", "") == "mp3"
            and getattr(item, "direct_link", None)
        ]
        if not candidates:
            raise ServiceError(
                "Для этого трека нет MP3. Возможно, нужна подписка."
            )
        if cancellable and self._cancel_requested(track_id):
            raise ServiceError("Загрузка отменена")
        if stop_check is not None and stop_check():
            raise ServiceError("Загрузка отменена")
        part = self._download_to_part(
            random.choice(candidates).direct_link or "",
            track_id,
            cancellable,
            progress,
            part_name=f"{track_id}_{quality}.{part_tag}.mp3.part",
            stop_check=stop_check,
        )
        result = self._store_downloaded_part(part, track_id, quality)
        self._cleanup_download_parts(track_id, quality)
        return result

    @staticmethod
    def _cleanup_download_parts(track_id: int, quality: str) -> None:
        for pattern in (
            f"{int(track_id)}_{quality}.*.part",
            f"{int(track_id)}.download.part",
        ):
            for path in TRACK_CACHE_DIR.glob(pattern):
                try:
                    path.unlink(missing_ok=True)
                except OSError:
                    pass

    def fetch_cover_bytes(self, track: Track, size: str = "600x600") -> bytes:
        """Скачивает обложку заранее, чтобы экран обновился одним кадром."""
        try:
            if not track.cover_uri:
                return b""
            url = track.get_cover_url(size)
        except Exception:  # noqa: BLE001
            return b""
        try:
            response = requests.get(
                url, timeout=10, headers={"User-Agent": "KiroshiPlayer/1.0"}
            )
            if response.status_code == 200:
                return response.content
        except Exception:  # noqa: BLE001
            pass
        return b""

    def load_track(
        self,
        track: Track,
        quality: str = "mid",
        progress=None,  # noqa: ANN001
    ) -> tuple[Path, bytes]:
        path = self.prepare_stream(
            track, quality, cancellable=True, progress=progress
        )
        if self._cancel_requested(int(track.id)):
            raise ServiceError("Загрузка отменена")
        return path, self.fetch_cover_bytes(track)

    def playback_source(
        self,
        track: Track,
        quality: str = "mid",
        progress=None,  # noqa: ANN001
    ) -> tuple[str, Path | None, str, int]:
        """Источник для запуска: кэш-файл или полная загрузка с контролем прогресса."""
        track_id = int(track.id)
        quality = quality if quality in QUALITY_PRESETS else "mid"
        for suffix in (".flac", ".mp3"):
            cached = TRACK_CACHE_DIR / f"{track_id}_{quality}{suffix}"
            if cached.exists() and cached.stat().st_size > 4096:
                try:
                    cached.touch()
                except OSError:
                    pass
                if progress is not None:
                    progress(100)
                return "file", cached, "", 0
        path = self.prepare_stream(
            track, quality, cancellable=True, progress=progress
        )
        return "file", path, "", 0

    @staticmethod
    def _path_cache_key(path) -> str:  # noqa: ANN001
        try:
            return os.path.normcase(os.path.abspath(os.fspath(path)))
        except (TypeError, ValueError, OSError):
            return os.path.normcase(str(path))

    def _downloads_snapshot(
        self,
    ) -> tuple[dict[int, list[str]], dict[str, int], dict[str, Any]]:
        """Кэш индекса загрузок, обновляемый по mtime/размеру файла."""
        with self._downloads_lock:
            try:
                stat = DOWNLOADS_INDEX.stat()
                signature = (
                    str(DOWNLOADS_INDEX),
                    int(stat.st_mtime_ns),
                    int(stat.st_size),
                    _DOWNLOADS_WRITE_REVISION,
                )
            except OSError:
                signature = (
                    str(DOWNLOADS_INDEX),
                    -1,
                    0,
                    _DOWNLOADS_WRITE_REVISION,
                )
            if signature == self._downloads_snapshot_key:
                return (
                    self._downloads_snapshot_index,
                    self._downloads_snapshot_reverse,
                    self._downloads_snapshot_raw,
                )
            raw = self._read_raw_downloads()
            index: dict[int, list[str]] = {}
            reverse: dict[str, int] = {}
            raw_tracks = raw.get("tracks")
            if isinstance(raw_tracks, dict):
                for key, value in raw_tracks.items():
                    try:
                        track_id = int(key)
                    except (TypeError, ValueError):
                        continue
                    if isinstance(value, list):
                        paths = [
                            str(item) for item in value if str(item)
                        ]
                    else:
                        text = str(value or "")
                        paths = [text] if text else []
                    if not track_id or not paths:
                        continue
                    index[track_id] = paths
                    for raw_path in paths:
                        reverse.setdefault(
                            self._path_cache_key(raw_path), track_id
                        )
            self._downloads_snapshot_key = signature
            self._downloads_snapshot_index = index
            self._downloads_snapshot_reverse = reverse
            self._downloads_snapshot_raw = raw
            return index, reverse, raw

    def track_id_for_path(self, path: Path | str) -> int:
        """Ищет id трека для локального файла по индексу загрузок и тегам."""
        target = self._path_cache_key(path)
        with self._downloads_lock:
            _index, reverse, _raw = self._downloads_snapshot()
            found = reverse.get(target)
        if found is not None:
            return int(found)
        info = self._read_audio_tag_info(Path(path))
        try:
            return int(info.get("track_id") or 0)
        except (TypeError, ValueError):
            return 0

    def downloaded_track_path(self, track_id: int) -> Path | None:
        """Путь к скачанному файлу, если он сейчас доступен на диске."""
        track_id = int(track_id)
        with self._downloads_lock:
            index, _reverse, _raw = self._downloads_snapshot()
            paths = list(index.get(track_id, ()))
        for raw in paths:
            path = Path(raw)
            try:
                if path.is_file() and path.stat().st_size > 0:
                    return path
            except OSError:
                continue
        return None

    def downloaded_path_map(self) -> dict[int, Path]:
        """Существующие скачанные файлы: id трека → первый доступный путь."""
        result: dict[int, Path] = {}
        with self._downloads_lock:
            index, _reverse, _raw = self._downloads_snapshot()
            for raw_id, paths in index.items():
                try:
                    track_id = int(raw_id)
                except (TypeError, ValueError):
                    continue
                for raw in paths:
                    path = Path(raw)
                    try:
                        if path.is_file() and path.stat().st_size > 0:
                            result[track_id] = path
                            break
                    except OSError:
                        continue
        return result

    def delete_downloaded_track(
        self, track_id: int, base: Path | None = None
    ) -> bool:
        """Удаляет все скачанные файлы трека и запись из индекса."""
        track_id = int(track_id)
        removed = False
        folders: set[Path] = set()
        with self._downloads_lock:
            index = self._read_download_index()
            paths = index.get(track_id, [])
            kept: list[str] = []
            for raw in paths:
                path = Path(raw)
                try:
                    if path.is_file():
                        path.unlink()
                        removed = True
                        folders.add(path.parent)
                except OSError as exc:
                    logger.warning("unlink %s failed: %s", path, exc)
                    kept.append(raw)
            if kept:
                index[track_id] = kept
            else:
                index.pop(track_id, None)
            if removed or kept != paths:
                self._write_download_index(index)
            self._offline_tracks_cache = None
        if removed and base is not None and folders:
            self._prune_download_dirs(folders, Path(base))
        return not kept

    def delete_downloaded_tracks(
        self, track_ids: Sequence[int], base: Path | None = None
    ) -> list[int]:
        """Удаляет пачки треков и возвращает те, что удалились полностью."""
        removed: list[int] = []
        for raw in track_ids:
            try:
                track_id = int(raw)
            except (TypeError, ValueError):
                continue
            if self.delete_downloaded_track(track_id, base):
                removed.append(track_id)
        return removed

    def _prune_download_dirs(
        self, folders: set[Path], base: Path
    ) -> None:
        """Убирает опустевшие папки альбома и исполнителя вместе с обложками."""
        audio = {
            ".mp3",
            ".flac",
            ".m4a",
            ".aac",
            ".ogg",
            ".wav",
            ".opus",
            ".wma",
            ".alac",
        }
        covers = {"cover.jpg", "folder.jpg", "artist.jpg"}
        try:
            base = base.resolve()
        except OSError:
            return
        for raw in folders:
            try:
                current = raw.resolve()
            except OSError:
                continue
            while current != base and base in current.parents:
                try:
                    entries = list(current.iterdir())
                except OSError:
                    break
                if any(entry.is_dir() for entry in entries):
                    break
                if any(
                    entry.is_file()
                    and entry.suffix.lower() in audio
                    for entry in entries
                ):
                    break
                removable = [
                    entry
                    for entry in entries
                    if entry.is_file()
                    and entry.name.lower() in covers
                ]
                if len(removable) != len(entries):
                    break
                failed = False
                for entry in removable:
                    try:
                        entry.unlink()
                    except OSError:
                        failed = True
                        break
                if failed:
                    break
                try:
                    current.rmdir()
                except OSError:
                    break
                current = current.parent

    def set_offline_mode(self, offline: bool) -> None:
        self._offline_mode = bool(offline)

    def downloaded_playback_source(
        self,
        track: Track,
        quality: str = "mid",
        progress=None,  # noqa: ANN001
    ) -> tuple[str, Path | None, str, int]:
        """Офлайн-воспроизведение: сначала скачанный файл, потом сеть."""
        if progress is not None:
            progress(0)
        path = self.downloaded_track_path(int(track.id))
        if path is not None:
            if progress is not None:
                progress(100)
            return "file", path, "", 0
        if self._offline_mode:
            raise ServiceError(
                "Файл трека не найден в папке загрузок. "
                "Проверьте папку загрузок или скачайте трек заново."
            )
        return self.playback_source(track, quality, progress)

    def _direct_url(self, track_id: int, quality: str) -> tuple[str, int]:
        target = {"low": 192, "mid": 320, "hi-res": 320}.get(quality, 320)
        try:
            infos = self._call(
                lambda client: client.tracks_download_info(
                    track_id, get_direct_links=True
                )
            )
        except Exception:  # noqa: BLE001
            return "", 0
        candidates = [
            item
            for item in (infos or [])
            if getattr(item, "direct_link", None)
        ]
        if not candidates:
            return "", 0
        best = min(
            candidates,
            key=lambda item: abs(
                int(getattr(item, "bitrate_in_kbps", 0) or 0) - target
            ),
        )
        return (
            best.direct_link or "",
            int(getattr(best, "bitrate_in_kbps", 0) or 0),
        )

    def _track_download_lock(self, track_id: int) -> threading.RLock:
        """Отдельная блокировка загрузки для каждого трека."""
        with self._track_download_locks_guard:
            lock = self._track_download_locks.get(track_id)
            if lock is None:
                lock = threading.RLock()
                self._track_download_locks[track_id] = lock
            return lock

    def prepare_stream(
        self,
        track: Track,
        quality: str = "mid",
        cancellable: bool = False,
        progress=None,  # noqa: ANN001
        part_tag: str = "play",
        stop_check=None,  # noqa: ANN001
    ) -> Path:
        """Возвращает кэш, не допуская параллельной загрузки одного трека."""
        with self._track_download_lock(int(track.id)):
            return self._prepare_stream_locked(
                track,
                quality,
                cancellable,
                progress,
                part_tag,
                stop_check,
            )

    def _prepare_stream_locked(
        self,
        track: Track,
        quality: str = "mid",
        cancellable: bool = False,
        progress=None,  # noqa: ANN001
        part_tag: str = "play",
        stop_check=None,  # noqa: ANN001
    ) -> Path:
        """Реализация prepare_stream с уже удерживаемой блокировкой."""
        track_id = int(track.id)
        quality = quality if quality in QUALITY_PRESETS else "mid"
        for suffix in (".flac", ".mp3"):
            cached = TRACK_CACHE_DIR / f"{track_id}_{quality}{suffix}"
            if cached.exists() and cached.stat().st_size > 4096:
                try:
                    cached.touch()
                except OSError:
                    pass
                return cached
        if cancellable and self._cancel_requested(track_id):
            raise ServiceError("Загрузка отменена")
        if stop_check is not None and stop_check():
            raise ServiceError("Загрузка отменена")
        try:
            target = self._fetch_mp3(
                track_id,
                quality,
                cancellable=cancellable,
                progress=progress,
                part_tag=part_tag,
                stop_check=stop_check,
            )
        except Exception:  # noqa: BLE001
            if quality != "hi-res":
                raise
            quality = "mid"
            target = self._fetch_mp3(
                track_id,
                quality,
                cancellable=cancellable,
                progress=progress,
                part_tag=part_tag,
                stop_check=stop_check,
            )
        if not target.is_file() or target.stat().st_size <= 0:
            raise ServiceError("Не удалось получить аудиофайл.")
        return target

    # ------------------------------------------------------------- download

    def download_track(
        self,
        track: Track,
        destination: Path,
        progress: Callable[[int], None] | None = None,
        stop_check: Callable[[], bool] | None = None,
        filename: str | None = None,
    ) -> Path:
        # Блокировка удерживается до записи тегов: вложенный prepare_stream
        # использует тот же RLock, а повторная задача ждёт готовый результат.
        with self._track_download_lock(int(track.id)):
            return self._download_track_locked(
                track,
                destination,
                progress,
                stop_check,
                filename,
            )

    def _download_track_locked(
        self,
        track: Track,
        destination: Path,
        progress: Callable[[int], None] | None = None,
        stop_check: Callable[[], bool] | None = None,
        filename: str | None = None,
    ) -> Path:
        def report(value: int) -> None:
            if progress is not None:
                progress(max(0, min(100, value)))

        report(3)
        cached = self.prepare_stream(
            track, "hi-res", part_tag="download", stop_check=stop_check
        )
        report(35)

        destination.mkdir(parents=True, exist_ok=True)
        suffix = cached.suffix.lower() if cached.suffix else ".mp3"
        if filename:
            name = Path(filename).name
            if Path(name).suffix.lower() in {".mp3", ".flac"}:
                name = Path(name).with_suffix(suffix).name
            else:
                name += suffix
            target = destination / name
        else:
            base = _safe_filename(
                f"{track_artists(track)} - {track_title(track)}", limit=100
            )
            target = _unique_path(destination, base, suffix)
        if stop_check is not None and stop_check():
            raise ServiceError("Загрузка отменена")
        part = target.with_name(f"{target.name}.part")
        try:
            with cached.open("rb") as source, part.open("wb") as destination:
                while True:
                    chunk = source.read(1024 * 1024)
                    if not chunk:
                        break
                    destination.write(chunk)
                    if stop_check is not None and stop_check():
                        raise ServiceError("Загрузка отменена")
            report(60)
            part.replace(target)
        finally:
            if part.exists():
                try:
                    part.unlink()
                except OSError:
                    pass
        self._remember_download(int(track.id), target)
        report(75)

        cover = b""
        try:
            if track.cover_uri:
                with self._lock:
                    cover = track.download_cover_bytes("600x600")
        except Exception:  # noqa: BLE001
            cover = b""

        try:
            if target.suffix.lower() == ".mp3":
                self._write_tags(target, track, cover)
            elif target.suffix.lower() == ".flac":
                self._write_flac_tags(target, track, cover)
        except Exception:  # noqa: BLE001
            pass
        report(100)
        return target

    def download_organized(
        self,
        track: Track,
        base: Path,
        *,
        mode: str = MODE_FLAT,
        template: str = "",
        album_title: str = "",
        album_year: int = 0,
        album_artist: str = "",
        album_id: int = 0,
        album_cover_uri: str = "",
        artist_id: int = 0,
        artist_name: str = "",
        index: int = 0,
        in_album: bool = False,
        covers: bool = True,
        progress: Callable[[int], None] | None = None,
        stop_check: Callable[[], bool] | None = None,
    ) -> Path:
        """Скачивает трек по выбранной в настройках раскладке."""
        mode = normalize_mode(mode)
        album = track.albums[0] if getattr(track, "albums", None) else None
        album_artist_id = 0
        if album is not None:
            album_title = album_title or str(
                getattr(album, "title", "") or ""
            )
            if not album_year:
                album_year = int(getattr(album, "year", 0) or 0)
            album_cover_uri = album_cover_uri or str(
                getattr(album, "cover_uri", "") or ""
            )
            album_id = album_id or int(getattr(album, "id", 0) or 0)
            album_artists = [
                item for item in (getattr(album, "artists", None) or [])
                if getattr(item, "name", None)
            ]
            names = [str(item.name) for item in album_artists]
            if names:
                album_artist = ", ".join(names)
            if album_artists:
                album_artist_id = int(
                    getattr(album_artists[0], "id", 0) or 0
                )
        album_artist = album_artist or track_artists(track)
        artist = track.artists[0] if getattr(track, "artists", None) else None
        if album_artist_id > 0:
            artist_id = album_artist_id
        elif artist_id <= 0:
            artist_id = int(getattr(artist, "id", 0) or 0)
        if not artist_name:
            artist_name = album_artist or str(
                getattr(artist, "name", "") or ""
            )
        if index <= 0 and album_id > 0 and mode != MODE_FLAT:
            index = self.album_track_index(album_id, int(track.id))
        fields = track_fields(
            artist=album_artist,
            title=track_title(track),
            album=album_title,
            year=album_year,
            index=index,
        )
        if mode == MODE_FLAT:
            target = flat_path(base, fields, in_album=in_album)
            path = self.download_track(
                track, target.parent, progress, stop_check
            )
        else:
            template = normalize_template(template)
            if mode == MODE_ALBUM:
                template = DEFAULT_TEMPLATE
            target = build_path(base, template, fields)
            path = self.download_track(
                track,
                target.parent,
                progress,
                stop_check,
                filename=target.name,
            )
        if covers and mode != MODE_FLAT:
            self._write_folder_images(
                path.parent,
                Path(base),
                album_cover_uri,
                artist_name,
                artist_id,
            )
        return path

    def album_track_index(self, album_id: int, track_id: int) -> int:
        """Номер трека (с 1) внутри альбома; 0 — если не удалось узнать."""
        try:
            album_id = int(album_id)
            track_id = int(track_id)
        except (TypeError, ValueError):
            return 0
        if album_id <= 0:
            return 0
        with self._album_index_lock:
            mapping = self._album_index.get(album_id)
        if mapping is None:
            mapping = {}
            try:
                _album, tracks = self.album_with_tracks(album_id)
                for position, item in enumerate(tracks or [], start=1):
                    try:
                        mapping[int(item.id)] = position
                    except (TypeError, ValueError):
                        continue
            except Exception:  # noqa: BLE001
                mapping = {}
            with self._album_index_lock:
                if len(self._album_index) > 64:
                    self._album_index.clear()
                self._album_index[album_id] = mapping
        return mapping.get(track_id, 0)

    def _write_folder_images(
        self,
        album_folder: Path,
        base: Path,
        album_cover_uri: str,
        artist_name: str,
        artist_id: int,
    ) -> None:
        """cover.jpg в папку альбома и artist.jpg в папку исполнителя."""
        if album_cover_uri:
            self._ensure_image(
                album_folder / "cover.jpg",
                album_cover_uri,
                ("1000x1000", "600x600"),
            )
        folder = None
        if artist_name:
            folder = Path(base) / sanitize(artist_name)
        elif artist_id > 0:
            folder = Path(base) / f"artist_{artist_id}"
        if folder is None:
            return
        uri = self._artist_cover_uri(artist_id)
        if uri:
            self._ensure_image(
                folder / "artist.jpg",
                uri,
                ("1000x1000", "600x600", "400x400"),
            )

    def ensure_covers_for(self, track: Track, folder: Path) -> None:
        """Дозаписывает cover.jpg и artist.jpg в уже скачанную папку."""
        album = track.albums[0] if getattr(track, "albums", None) else None
        cover = str(getattr(album, "cover_uri", "") or "")
        if cover:
            self._ensure_image(
                Path(folder) / "cover.jpg",
                cover,
                ("1000x1000", "600x600"),
            )
        artist_id = 0
        if album is not None:
            album_artists = [
                item
                for item in (getattr(album, "artists", None) or [])
                if getattr(item, "id", None)
            ]
            if album_artists:
                artist_id = int(album_artists[0].id)
        if artist_id <= 0:
            artist = (
                track.artists[0] if getattr(track, "artists", None) else None
            )
            artist_id = int(getattr(artist, "id", 0) or 0)
        uri = self._artist_cover_uri(artist_id)
        if uri:
            self._ensure_image(
                Path(folder).parent / "artist.jpg",
                uri,
                ("1000x1000", "600x600", "400x400"),
            )

    def cleanup_image_only_folders(self, root: Path) -> int:
        """Удаляет только подтверждённые остатки изображений приложения.

        Чужие файлы, изменённые изображения и произвольные пустые папки
        не затрагиваются. Удаляемый файл должен быть записан в индексе
        приложения, а его текущий SHA-256 — совпадать со скачанным.
        """
        root = Path(root)
        if not root.is_dir():
            return 0
        image_names = {"cover.jpg", "artist.jpg"}
        try:
            root_resolved = root.resolve()
        except OSError:
            return 0
        with self._downloads_lock:
            raw = self._read_raw_downloads()
            stored = raw.get("folder_images")
            if not isinstance(stored, dict) or not stored:
                return 0
            owned: dict[str, str] = {}
            preserved: dict[str, str] = {}
            for raw_path, digest in stored.items():
                if not isinstance(raw_path, str) or not isinstance(digest, str):
                    continue
                path = Path(raw_path)
                if path.name.lower() not in image_names:
                    continue
                try:
                    resolved = str(path.resolve())
                    Path(resolved).relative_to(root_resolved)
                except ValueError:
                    preserved[str(path)] = digest
                    continue
                except OSError:
                    continue
                owned[resolved] = digest
            remaining = dict(owned)
            changed = False
            removed = 0
            directories = sorted(
                (path for path in root.rglob("*") if path.is_dir()),
                key=lambda path: len(path.parts),
                reverse=True,
            )
            for directory in directories:
                try:
                    entries = list(directory.iterdir())
                except OSError:
                    continue
                if any(path.is_dir() for path in entries):
                    continue
                files = [path for path in entries if path.is_file()]
                if not files or any(
                    path.name.lower() not in image_names for path in files
                ):
                    continue
                verified: dict[str, Path] = {}
                for path in files:
                    try:
                        resolved = str(path.resolve())
                        expected = remaining.get(resolved)
                        actual = hashlib.sha256(path.read_bytes()).hexdigest()
                    except OSError:
                        break
                    if expected is None or actual != expected:
                        break
                    verified[resolved] = path
                else:
                    removed_all = True
                    for resolved, path in verified.items():
                        try:
                            path.unlink()
                        except OSError:
                            removed_all = False
                        else:
                            remaining.pop(resolved, None)
                            changed = True
                    if removed_all:
                        try:
                            directory.rmdir()
                            removed += 1
                        except OSError:
                            pass
            for resolved in list(remaining):
                try:
                    if Path(resolved).exists():
                        continue
                except OSError:
                    continue
                remaining.pop(resolved, None)
                changed = True
            if changed:
                preserved.update(remaining)
                raw["folder_images"] = preserved
                self._write_raw_downloads(raw)
        return removed

    def _artist_cover_uri(self, artist_id: int) -> str:
        if artist_id <= 0:
            return ""
        with self._image_lock:
            cached = self._artist_cover.get(artist_id)
        if cached is not None:
            return cached
        uri = ""
        try:
            artists = self._call(
                lambda client: client.artists([int(artist_id)])
            )
            artist = artists[0] if artists else None
            cover = getattr(artist, "cover", None)
            uri = str(getattr(cover, "uri", "") or "")
            if not uri:
                uri = str(getattr(artist, "og_image", "") or "")
        except Exception:  # noqa: BLE001
            uri = ""
        with self._image_lock:
            self._artist_cover[artist_id] = uri
        return uri

    def _image_url(self, uri: str, size: str) -> str:
        if uri.startswith("http://") or uri.startswith("https://"):
            return uri
        return f"https://{uri.replace('%%', size)}"

    def _remember_image(self, path: Path, data: bytes) -> None:
        """Отмечает изображение как созданное приложением, включая его хэш."""
        resolved = str(Path(path).resolve())
        digest = hashlib.sha256(data).hexdigest()
        with self._downloads_lock:
            raw = self._read_raw_downloads()
            images = raw.get("folder_images")
            if not isinstance(images, dict):
                images = {}
            if images.get(resolved) == digest:
                return
            images[resolved] = digest
            raw["folder_images"] = images
            self._write_raw_downloads(raw)

    def _ensure_image(
        self, target: Path, uri: str, sizes: str | tuple[str, ...]
    ) -> bool:
        try:
            if target.is_file() and target.stat().st_size > 0:
                return True
        except OSError:
            pass
        data = b""
        cached = False
        with self._image_lock:
            if uri in self._image_cache:
                data = self._image_cache[uri]
                cached = True
        if not cached:
            variants = (sizes,) if isinstance(sizes, str) else tuple(sizes)
            for size in variants:
                try:
                    response = requests.get(
                        self._image_url(uri, size),
                        timeout=15,
                        headers={"User-Agent": "KiroshiPlayer/1.0"},
                    )
                    if response.status_code == 200 and response.content:
                        data = response.content
                        break
                except Exception:  # noqa: BLE001
                    continue
            with self._image_lock:
                if len(self._image_cache) > 32:
                    self._image_cache.clear()
                self._image_cache[uri] = data
        if not data:
            return False
        part = target.with_name(target.name + ".part")
        try:
            target.parent.mkdir(parents=True, exist_ok=True)
            part.write_bytes(data)
            part.replace(target)
            self._remember_image(target, data)
            return True
        except OSError:
            try:
                part.unlink()
            except OSError:
                pass
            return False

    @staticmethod
    def _norm_tag(value: Any) -> str:
        return re.sub(r"\s+", " ", str(value or "")).strip().casefold()

    @classmethod
    def _title_key(cls, value: Any) -> str:
        """Название без уточнений вроде «(Radio Edit)»/«(Remastered)»."""
        text = cls._norm_tag(value)
        while text and text[-1] in ")]":
            close = text[-1]
            open_char = "(" if close == ")" else "["
            depth = 0
            start = -1
            for index in range(len(text) - 1, -1, -1):
                char = text[index]
                if char == close:
                    depth += 1
                elif char == open_char:
                    depth -= 1
                    if depth == 0:
                        start = index
                        break
            if start <= 0:
                break
            candidate = text[:start].strip()
            if not candidate:
                break
            text = candidate
        return text

    @classmethod
    def _artist_key(cls, artists: Sequence[Any]) -> tuple[str, ...]:
        return tuple(
            key
            for key in (cls._norm_tag(value) for value in artists or ())
            if key
        )

    @classmethod
    def _tag_keys(
        cls,
        title: Any,
        artists: Sequence[Any],
        album: Any,
        full_artist: Any = "",
    ) -> list[tuple[int, tuple]]:
        """Ключи сопоставления от самого точного к самому общему."""
        title_key = cls._norm_tag(title)
        base_title = cls._title_key(title)
        album_key = cls._norm_tag(album)
        base_album = cls._title_key(album)
        artist_key = cls._artist_key(artists)
        artist_text = cls._norm_tag(full_artist) or "/".join(artist_key)
        primary = artist_key[0] if artist_key else ""
        keys: list[tuple[int, tuple]] = []
        if title_key and (artist_key or artist_text) and album_key:
            if artist_key:
                keys.append(
                    (0, ("t", title_key, "a", artist_key, "b", album_key))
                )
            if artist_text:
                keys.append(
                    (1, ("t", title_key, "f", artist_text, "b", album_key))
                )
            if primary:
                keys.append(
                    (4, ("t", title_key, "p", primary, "b", album_key))
                )
        if base_title and (artist_key or artist_text) and base_album:
            if artist_key:
                keys.append(
                    (2, ("t", base_title, "a", artist_key, "b", base_album))
                )
            if artist_text:
                keys.append(
                    (3, ("t", base_title, "f", artist_text, "b", base_album))
                )
            if primary:
                keys.append(
                    (5, ("t", base_title, "p", primary, "b", base_album))
                )
        if base_title and base_album:
            keys.append((6, ("t", base_title, "b", base_album)))
        if base_title and artist_key:
            keys.append((7, ("t", base_title, "a", artist_key)))
        if base_title and artist_text:
            keys.append((8, ("t", base_title, "f", artist_text)))
        if base_title and primary:
            keys.append((9, ("t", base_title, "p", primary)))
        if title_key and artist_key:
            keys.append((10, ("t", title_key, "a", artist_key)))
        if title_key and artist_text:
            keys.append((11, ("t", title_key, "f", artist_text)))
        if title_key and primary:
            keys.append((12, ("t", title_key, "p", primary)))
        return keys

    def _liked_tag_lookup(self) -> dict[tuple, set[int]]:
        """Сопоставление тегов файла с лайкнутыми треками без сети."""
        with self._liked_lock:
            cache = self._get_likes_cache()
            items = dict(cache.get("tracks") or {})
        mapping: dict[tuple, set[int]] = {}
        for raw_id, info in items.items():
            try:
                track_id = int(raw_id)
            except (TypeError, ValueError):
                continue
            if track_id <= 0 or not isinstance(info, dict):
                continue
            artists = list(info.get("artists") or [])
            for _priority, key in self._tag_keys(
                info.get("title"),
                artists,
                info.get("album"),
                "/".join(str(value) for value in artists),
            ):
                mapping.setdefault(key, set()).add(track_id)
        return mapping

    @staticmethod
    def _read_audio_tag_info(path: Path) -> dict[str, Any]:
        """Читает только текстовые теги: название, исполнителей, альбом, id."""
        data: dict[str, Any] = {}
        suffix = path.suffix.lower()
        try:
            if suffix == ".mp3":
                from mutagen.id3 import ID3

                tags = ID3(str(path))
                data["title"] = str(tags.get("TIT2") or "")
                frame = tags.get("TPE1")
                if frame is not None:
                    data["artists_text"] = "/".join(
                        str(value) for value in frame.text
                    )
                    artists: list[str] = []
                    for value in frame.text:
                        artists.extend(
                            part.strip()
                            for part in str(value).split("/")
                            if part.strip()
                        )
                    data["artists"] = artists
                data["album"] = str(tags.get("TALB") or "")
                tag = tags.get("TXXX:KIROSHI_TRACK_ID")
                if tag is not None and getattr(tag, "text", None):
                    try:
                        data["track_id"] = int(str(tag.text[0]).strip())
                    except (TypeError, ValueError):
                        pass
            elif suffix == ".flac":
                from mutagen.flac import FLAC

                audio = FLAC(str(path))
                tags = audio.tags or {}
                data["title"] = str(
                    (tags.get("title") or [""])[0] or ""
                )
                data["artists"] = [
                    str(value).strip()
                    for value in tags.get("artist", [])
                    if str(value).strip()
                ]
                data["artists_text"] = "/".join(data["artists"])
                data["album"] = str((tags.get("album") or [""])[0] or "")
                raw = tags.get("kiroshi_track_id") or tags.get(
                    "KIROSHI_TRACK_ID"
                )
                if raw:
                    try:
                        data["track_id"] = int(str(raw[0]).strip())
                    except (TypeError, ValueError):
                        pass
            else:
                from mutagen import File as MutagenFile

                audio = MutagenFile(str(path), easy=True)
                tags = getattr(audio, "tags", None) or {}
                if hasattr(tags, "get"):
                    data["title"] = str(tags.get("title", [""])[0] or "")
                    data["artists"] = [
                        str(value).strip()
                        for value in tags.get("artist", [])
                        if str(value).strip()
                    ]
                    data["artists_text"] = "/".join(data["artists"])
                    data["album"] = str(tags.get("album", [""])[0] or "")
        except Exception:  # noqa: BLE001
            return data
        return data

    def downloaded_track_ids(self, destination: Path) -> set[int]:
        """Возвращает id треков, которые уже есть на диске."""
        result: set[int] = set()
        tag_map = self._liked_tag_lookup()
        with self._downloads_lock:
            index = self._read_download_index()
            changed = False
            for track_id, paths in list(index.items()):
                kept: list[str] = []
                available = False
                for raw in paths:
                    path = Path(raw)
                    try:
                        if path.is_file():
                            kept.append(raw)
                            available = True
                            continue
                    except OSError:
                        kept.append(raw)
                        continue
                    anchor = path.anchor
                    if anchor and not Path(anchor).exists():
                        # Диск временно отключён — запись не теряем.
                        kept.append(raw)
                        continue
                    changed = True
                if kept != paths:
                    if kept:
                        index[track_id] = kept
                    else:
                        index.pop(track_id, None)
                if available:
                    result.add(track_id)

            destination = Path(destination)
            indexed = {
                str(Path(raw).resolve())
                for paths in index.values()
                for raw in paths
            }
            candidates: list[Path] = []
            if destination.exists():
                try:
                    for root, _dirs, names in os.walk(destination):
                        for name in names:
                            path = Path(root) / name
                            if path.suffix.lower() in AUDIO_SUFFIXES:
                                candidates.append(path)
                except OSError:
                    pass
            if changed:
                self._write_download_index(index)

        # Чтение тегов — вне блокировки, чтобы не тормозить загрузки.
        updates: list[tuple[int, str]] = []
        for path in candidates:
            try:
                resolved = str(path.resolve())
            except OSError:
                continue
            if resolved in indexed:
                continue
            stem = path.stem
            track_id = 0
            match = re.search(r"\s*\[(\d+)\](?: \(\d+\))?$", stem)
            if match is not None:
                track_id = int(match.group(1))
                clean = stem[: match.start()].strip()
                if clean:
                    new_path = path.with_name(f"{clean}{path.suffix}")
                    if not new_path.exists():
                        try:
                            path.rename(new_path)
                            path = new_path
                            resolved = str(path.resolve())
                        except OSError:
                            pass
            elif re.fullmatch(r"\d+", stem):
                track_id = int(stem)
            matched: list[int] = []
            if track_id > 0:
                matched.append(track_id)
            else:
                info = self._read_audio_tag_info(path)
                try:
                    tag_id = int(info.get("track_id") or 0)
                except (TypeError, ValueError):
                    tag_id = 0
                if tag_id > 0:
                    matched.append(tag_id)
                else:
                    for priority, key in self._tag_keys(
                        info.get("title"),
                        info.get("artists") or [],
                        info.get("album"),
                        info.get("artists_text"),
                    ):
                        ids = tag_map.get(key)
                        if not ids:
                            continue
                        if priority <= 5:
                            matched.extend(ids)
                        elif len(ids) == 1:
                            matched.append(next(iter(ids)))
                        break
            for track_id in set(matched):
                updates.append((track_id, resolved))

        if updates:
            with self._downloads_lock:
                index = self._read_download_index()
                changed = False
                for track_id, resolved in updates:
                    paths = index.setdefault(track_id, [])
                    if resolved not in paths:
                        paths.append(resolved)
                        changed = True
                if changed:
                    self._write_download_index(index)
        for track_id, _resolved in updates:
            result.add(track_id)
        return result

    def _remember_download(self, track_id: int, path: Path) -> None:
        track_id = int(track_id)
        resolved = str(Path(path).resolve())
        self._offline_tracks_cache = None
        with self._downloads_lock:
            index = self._read_download_index()
            paths = index.setdefault(track_id, [])
            if resolved not in paths:
                paths.append(resolved)
            if self._write_download_index(index):
                self.last_download_index_error = ""
            else:
                self.last_download_index_error = str(DOWNLOADS_INDEX)

    @staticmethod
    def _read_raw_downloads() -> dict[str, Any]:
        try:
            data = json.loads(
                DOWNLOADS_INDEX.read_text(encoding="utf-8")
            )
        except (OSError, ValueError) as exc:
            if DOWNLOADS_INDEX.exists():
                logger.warning("не удалось прочитать downloads.json: %s", exc)
            return {}
        return data if isinstance(data, dict) else {}

    @staticmethod
    def _write_raw_downloads(data: dict[str, Any]) -> bool:
        global _DOWNLOADS_WRITE_REVISION
        path = DOWNLOADS_INDEX
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            logger.warning("не удалось создать папку конфигурации: %s", exc)
            return False
        tmp = path.with_name(f"{path.name}.{uuid.uuid4().hex[:8]}.tmp")
        try:
            tmp.write_text(
                json.dumps(data, ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
            tmp.replace(path)
            _DOWNLOADS_WRITE_REVISION += 1
            return True
        except OSError as exc:
            logger.warning("не удалось сохранить downloads.json: %s", exc)
            try:
                tmp.unlink(missing_ok=True)
            except OSError:
                pass
            return False

    @staticmethod
    def _read_download_index() -> dict[int, list[str]]:
        raw = MusicService._read_raw_downloads().get("tracks")
        if not isinstance(raw, dict):
            return {}
        index: dict[int, list[str]] = {}
        for key, value in raw.items():
            try:
                track_id = int(key)
            except (TypeError, ValueError):
                continue
            if isinstance(value, list):
                paths = [str(item) for item in value if str(item)]
            else:
                text = str(value or "")
                paths = [text] if text else []
            if track_id and paths:
                index[track_id] = paths
        return index

    @staticmethod
    def _write_download_index(index: dict[int, list[str]]) -> bool:
        data = MusicService._read_raw_downloads()
        data["tracks"] = {
            str(key): list(value)
            for key, value in sorted(index.items())
        }
        return MusicService._write_raw_downloads(data)

    def album_download_records(self) -> dict[int, dict[str, Any]]:
        """Сохранённые загрузки альбомов с проверкой файлов."""
        result: dict[int, dict[str, Any]] = {}
        with self._downloads_lock:
            _index, _reverse, data = self._downloads_snapshot()
            raw = data.get("albums")
            if not isinstance(raw, dict):
                return {}
            changed = False
            clean: dict[str, Any] = {}
            for key, entry in raw.items():
                try:
                    album_id = int(key)
                except (TypeError, ValueError):
                    changed = True
                    continue
                if album_id <= 0 or not isinstance(entry, dict):
                    changed = True
                    continue
                folder_text = str(entry.get("folder") or "")
                tracks_raw = entry.get("tracks")
                if not folder_text or not isinstance(tracks_raw, dict):
                    changed = True
                    continue
                folder = Path(folder_text)
                if not folder.is_dir():
                    anchor = folder.anchor
                    if anchor and not Path(anchor).exists():
                        result[album_id] = {
                            "folder": folder,
                            "tracks": {},
                            "complete": False,
                        }
                        clean[str(album_id)] = entry
                        continue
                    changed = True
                    continue
                paths: dict[int, Path] = {}
                missing = False
                for sub_key, sub_value in tracks_raw.items():
                    try:
                        track_id = int(sub_key)
                    except (TypeError, ValueError):
                        changed = True
                        continue
                    path = Path(str(sub_value or ""))
                    try:
                        if track_id > 0 and path.is_file():
                            paths[track_id] = path
                        else:
                            missing = True
                            changed = True
                    except OSError:
                        missing = True
                        changed = True
                complete = bool(entry.get("complete")) and not missing
                result[album_id] = {
                    "folder": folder,
                    "tracks": paths,
                    "complete": complete,
                }
                clean[str(album_id)] = {
                    "folder": folder_text,
                    "tracks": {
                        str(track_id): str(path)
                        for track_id, path in paths.items()
                    },
                    "complete": complete,
                }
            if changed:
                data["albums"] = clean
                self._write_raw_downloads(data)
        return result

    def remember_album_download(
        self,
        album_id: int,
        folder: Path,
        tracks: dict[int, Path],
        complete: bool = False,
    ) -> None:
        """Запоминает файлы альбома в общем индексе загрузок."""
        album_id = int(album_id)
        if album_id <= 0 or not tracks:
            return
        with self._downloads_lock:
            data = self._read_raw_downloads()
            albums = data.get("albums")
            if not isinstance(albums, dict):
                albums = {}
            key = str(album_id)
            current = albums.get(key)
            merged: dict[str, str] = {}
            if isinstance(current, dict):
                raw_tracks = current.get("tracks")
                if isinstance(raw_tracks, dict):
                    merged = {
                        str(name): str(path)
                        for name, path in raw_tracks.items()
                    }
            for track_id, path in tracks.items():
                merged[str(int(track_id))] = str(Path(path).resolve())
            albums[key] = {
                "folder": str(Path(folder).resolve()),
                "tracks": merged,
                "complete": bool(complete),
            }
            data["albums"] = albums
            self._write_raw_downloads(data)

    @staticmethod
    def discard_download_parts(track_id: int) -> None:
        """Удаляет недокачанные куски трека из кэша."""
        track_id = int(track_id)
        for pattern in (
            f"{track_id}_*download*.part",
            f"{track_id}.download.part",
        ):
            for path in TRACK_CACHE_DIR.glob(pattern):
                try:
                    path.unlink(missing_ok=True)
                except OSError:
                    pass

    @staticmethod
    def _write_tags(path: Path, track: Track, cover: bytes) -> None:
        from mutagen.id3 import (
            APIC,
            ID3,
            TALB,
            TCON,
            TDRC,
            TIT2,
            TPE1,
            TRCK,
            TXXX,
            ID3NoHeaderError,
        )

        try:
            tags = ID3(str(path))
        except ID3NoHeaderError:
            tags = ID3()

        album = track.albums[0] if track.albums else None
        title = track_title(track)
        artists = [a.name for a in (track.artists or []) if a.name]
        album_title = track_album(track)

        tags["TIT2"] = TIT2(encoding=3, text=title)
        tags["TPE1"] = TPE1(encoding=3, text=artists or ["Неизвестный исполнитель"])
        tags["TXXX:KIROSHI_TRACK_ID"] = TXXX(
            encoding=3,
            desc="KIROSHI_TRACK_ID",
            text=[str(int(track.id))],
        )
        if album_title:
            tags["TALB"] = TALB(encoding=3, text=album_title)
        if album is not None:
            if album.genre:
                tags["TCON"] = TCON(encoding=3, text=album.genre)
            year = album.year or (album.release_date or "")[:4]
            if year:
                tags["TDRC"] = TDRC(encoding=3, text=str(year))
            position = getattr(album, "track_position", None)
            if position is not None and getattr(position, "index", None):
                tags["TRCK"] = TRCK(encoding=3, text=str(position.index))
        if cover:
            mime = "image/png" if cover.startswith(b"\x89PNG") else "image/jpeg"
            tags["APIC"] = APIC(
                encoding=3,
                mime=mime,
                type=3,
                desc="Cover",
                data=cover,
            )
        tags.save(str(path), v2_version=3)

    @staticmethod
    def _write_flac_tags(path: Path, track: Track, cover: bytes) -> None:
        from mutagen.flac import FLAC, Picture

        audio = FLAC(str(path))
        audio["title"] = track_title(track)
        artists = [
            artist.name
            for artist in (track.artists or [])
            if getattr(artist, "name", None)
        ]
        if artists:
            audio["artist"] = artists
        album_title = track_album(track)
        if album_title:
            audio["album"] = album_title
        audio["kiroshi_track_id"] = str(int(track.id))
        if cover:
            picture = Picture()
            picture.type = 3
            picture.mime = "image/png" if cover.startswith(b"\x89PNG") else "image/jpeg"
            picture.data = cover
            audio.clear_pictures()
            audio.add_picture(picture)
        audio.save()
