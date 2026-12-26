"""Хранение настроек и путей приложения."""

from __future__ import annotations

import copy
import json
import logging
import os
import platform
import time
from pathlib import Path
from typing import Any

from app import secure
from app.bookmarks import (
    empty_bookmarks,
    empty_string_bookmarks,
    normalize_bookmarks,
    normalize_string_bookmarks,
)
from app.downloads import (
    DEFAULT_TEMPLATE as DEFAULT_DOWNLOAD_TEMPLATE,
)
from app.downloads import (
    normalize_mode,
    normalize_template,
)

APP_ID = "KiroshiPlayer"
APP_NAME = "Kiroshi Player"
APP_VERSION = "1.0.0"
APP_AUTHOR = "Johnny Silverhand"
DEVICE_NAME_LIMIT = 48

logger = logging.getLogger("kiroshi.config")

# Настройки вида и навигации. Если запущен второй экземпляр приложения,
# его периодическое сохранение позиции не должно затирать свежий выбор
# вида, сделанный в другом окне.
VIEW_SETTING_KEYS = frozenset(
    {
        "likes_view",
        "likes_animated_covers",
        "likes_bookmarks_only",
        "likes_tiles_in_groups",
        "likes_tile_size",
        "search_tile_size",
        "search_tiles_in_groups",
        "search_animated_covers",
        "orbit_animated_covers",
        "albums_tile_size",
        "disk_view",
        "disk_animated_covers",
        "disk_tile_size",
        "disk_nav",
        "disk_tiles_in_groups",
        "disk_bookmarks_only",
        "disk_bookmark_sort",
        "disk_music_dir",
    }
)


REMOVED_SETTING_KEYS = frozenset({"per_tab_playback"})


def device_display_name() -> str:
    """Имя устройства для списка доверенных устройств Яндекс ID.

    Используем имя компьютера: оно уже уникально для устройства и
    выглядит как обычная запись вроде ``DESKTOP-PIDTBUM``. Если систему
    определить не удалось, остаётся нейтральное «Windows».
    """
    raw = (
        os.environ.get("COMPUTERNAME")
        or os.environ.get("HOSTNAME")
        or platform.node()
        or ""
    )
    host = " ".join(str(raw).split())
    host = "".join(char for char in host if char.isprintable())
    host = host.strip(" .")
    if not host:
        host = "Windows"
    return host[:DEVICE_NAME_LIMIT]


def _roaming_dir() -> Path:
    base = os.environ.get("APPDATA")
    return Path(base) if base else Path.home() / ".config"


def _local_dir() -> Path:
    base = os.environ.get("LOCALAPPDATA")
    return Path(base) if base else Path.home() / ".cache"


CONFIG_DIR = _roaming_dir() / APP_ID
CACHE_DIR = _local_dir() / APP_ID


CONFIG_PATH = CONFIG_DIR / "config.json"
RUNTIME_DIR = CACHE_DIR / "runtime"
COVER_CACHE_DIR = CACHE_DIR / "covers"
TRACK_CACHE_DIR = CACHE_DIR / "tracks"
DEFAULT_DOWNLOAD_DIR = Path.home() / "Downloads" / "KiroshiPlayer"

CACHE_LIMIT_BYTES = 1_500_000_000  # 1.5 ГБ
COVER_CACHE_LIMIT_BYTES = 120_000_000  # 120 МБ


def ensure_dirs() -> None:
    for path in (CONFIG_DIR, RUNTIME_DIR, COVER_CACHE_DIR, TRACK_CACHE_DIR):
        path.mkdir(parents=True, exist_ok=True)


class Settings:
    """Небольшое JSON-хранилище настроек."""

    DEFAULTS: dict[str, Any] = {
        "token": None,
        "volume": 70,
        "download_dir": str(DEFAULT_DOWNLOAD_DIR),
        "likes_page_size": 200,
        "likes_view": "cover",
        "likes_animated_covers": True,
        "likes_tiles_in_groups": True,
        "likes_tile_size": 220,
        "search_tile_size": 220,
        "search_tiles_in_groups": True,
        "search_animated_covers": True,
        "orbit_animated_covers": True,
        "albums_tile_size": 220,
        "likes_bookmarks_only": False,
        "bookmarks": empty_bookmarks(),
        "stream_quality": "hi-res",
        "equalizer_visible": True,
        "theme": "dark",
        "animated_ambient": True,
        "use_monitor_refresh_rate": False,
        "wave_track_id": 0,
        "wave_position": 0,
        "wave_saved_at": 0,
        "wave_uid": "",
        "likes_track_id": 0,
        "likes_position": 0,
        "likes_saved_at": 0,
        "likes_uid": "",
        "stars_orbit_active": False,
        "stars_orbit_mode": "off",
        "disk_track_path": "",
        "disk_position": 0,
        "disk_saved_at": 0,
        "local_orbit_folder": "",
        "local_orbit_recursive": False,
        "local_orbit_track_path": "",
        "local_orbit_position": 0,
        "local_orbit_repeat": "off",
        "wave_repeat_mode": "off",
        "likes_repeat_mode": "off",
        "echo_repeat_mode": "off",
        "disk_repeat_mode": "off",
        "local_orbit_playing": False,
        "local_orbit_saved_at": 0,
        "last_local_playback": "",
        "wave_seed_id": 0,
        "wave_seed_title": "",
        "wave_mode": "track",
        "wave_artist_id": 0,
        "delete_unliked_downloads": False,
        "pinned_waves": [],
        "autostart": False,
        "autoplay_on_start": False,
        "remember_position": True,
        "download_likes_on_start": False,
        "offline_mode": False,
        "download_layout": "album",
        "download_template": DEFAULT_DOWNLOAD_TEMPLATE,
        "download_covers": True,
        "disk_music_dir": "",
        "disk_view": "folders",
        "disk_animated_covers": True,
        "disk_nav": [],
        "disk_tiles_in_groups": True,
        "disk_tile_size": 220,
        "disk_bookmarks": empty_string_bookmarks(),
        "disk_bookmark_added": {
            "tracks": {},
            "albums": {},
            "artists": {},
        },
        "disk_bookmark_sort": "alpha",
        "disk_bookmarks_only": False,
        "audio_device": "",
        "audio_tempo_engine": "auto",
    }

    def __init__(self, ephemeral: bool = False) -> None:
        self._ephemeral = ephemeral
        self._data: dict[str, Any] = dict(self.DEFAULTS)
        self.last_save_error = ""
        self._token_persisted = True
        self._touched_view_keys: set[str] = set()
        if not ephemeral:
            self.load()

    def load(self) -> None:
        self._touched_view_keys.clear()
        removed = False
        try:
            if CONFIG_PATH.exists():
                data = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
                if isinstance(data, dict):
                    self._data.update(data)
        except Exception:
            pass
        for key in REMOVED_SETTING_KEYS:
            if self._data.pop(key, None) is not None:
                removed = True
        self._seal_token()
        if removed:
            self.save()

    def _seal_token(self) -> None:
        """Шифрует токен, сохранённый старыми версиями открытым текстом."""
        token = self._data.get("token")
        if (
            not isinstance(token, str)
            or not token
            or secure.is_sealed(token)
        ):
            return
        sealed = secure.protect(token)
        if sealed:
            self._data["token"] = sealed
            if not self.save():
                self._drop_config_file()
            return
        logger.warning(
            "DPAPI недоступен: незашифрованный токен удалён из конфигурации"
        )
        self._token_persisted = False
        self._data["token"] = None
        if not self.save():
            self._drop_config_file()

    @staticmethod
    def _drop_config_file() -> None:
        """Последний рубеж: не оставлять открытый токен на диске."""
        try:
            CONFIG_PATH.unlink(missing_ok=True)
        except OSError as exc:
            logger.error(
                "не удалось удалить конфигурацию с незащищённым токеном: %s",
                exc,
            )

    def _merge_untouched_view_settings(self) -> None:
        if not CONFIG_PATH.exists():
            return
        try:
            disk_data = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
        except Exception:
            return
        if not isinstance(disk_data, dict):
            return
        for key in VIEW_SETTING_KEYS:
            if key in self._touched_view_keys:
                continue
            if key in disk_data:
                self._data[key] = disk_data[key]

    def save(self) -> bool:
        if self._ephemeral:
            self.last_save_error = ""
            return True
        try:
            CONFIG_DIR.mkdir(parents=True, exist_ok=True)
            self._merge_untouched_view_settings()
            tmp = CONFIG_PATH.with_name(
                f"{CONFIG_PATH.name}.{os.getpid()}.tmp"
            )
            tmp.write_text(
                json.dumps(self._data, ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
            tmp.replace(CONFIG_PATH)
            self.last_save_error = ""
            return True
        except Exception as exc:  # noqa: BLE001
            self.last_save_error = str(exc)
            logger.warning("не удалось сохранить настройки: %s", exc)
            return False

    RESET_KEEP = {
        "token",
        "bookmarks",
        "pinned_waves",
        "offline_mode",
        "download_dir",
        "download_layout",
        "download_template",
        "download_covers",
        "delete_unliked_downloads",
        "disk_music_dir",
        "disk_bookmarks",
        "disk_bookmark_added",
        "disk_bookmarks_only",
    }

    def reset_app_settings(self) -> None:
        """Сбрасывает параметры приложения, сохраняя вход и личные данные."""
        for key, value in self.DEFAULTS.items():
            if key in self.RESET_KEEP:
                continue
            self._data[key] = copy.deepcopy(value)
        self._touched_view_keys.update(VIEW_SETTING_KEYS)
        self.save()

    def get(self, key: str, default: Any = None) -> Any:
        return self._data.get(key, default)

    def set(self, key: str, value: Any, save: bool = True) -> bool:
        if self._data.get(key) == value:
            return True
        self._data[key] = value
        if key in VIEW_SETTING_KEYS:
            self._touched_view_keys.add(key)
        if save:
            return self.save()
        return True

    @property
    def token(self) -> str | None:
        token = self._data.get("token")
        if not isinstance(token, str) or not token:
            return None
        if secure.is_sealed(token):
            return secure.unprotect(token)
        return token

    @property
    def token_persisted(self) -> bool:
        return self._token_persisted

    @token.setter
    def token(self, value: str | None) -> None:
        if not value:
            self._token_persisted = True
            self.set("token", None)
            return
        sealed = secure.protect(value)
        if not sealed:
            # Никогда не пишем токен открытым текстом.
            self._token_persisted = False
            logger.warning(
                "DPAPI недоступен: токен не сохранён на диск"
            )
            self.set("token", None)
            if self.last_save_error:
                self._drop_config_file()
            return
        self._token_persisted = True
        self.set("token", sealed)
        if self.last_save_error:
            self._drop_config_file()

    @property
    def volume(self) -> int:
        try:
            return max(0, min(100, int(self._data.get("volume", 70))))
        except (TypeError, ValueError):
            return 70

    @volume.setter
    def volume(self, value: int) -> None:
        self.set("volume", max(0, min(100, int(value))))

    @property
    def download_dir(self) -> Path:
        raw = self._data.get("download_dir")
        return Path(raw) if raw else DEFAULT_DOWNLOAD_DIR

    @property
    def download_target(self) -> Path:
        # Строка настроек хранит полный путь загрузок. Если пользователь
        # убрал папку KiroshiPlayer, скачиваем прямо в указанную папку.
        return self.download_dir

    @download_dir.setter
    def download_dir(self, value: Path | str) -> None:
        self.set("download_dir", str(value))

    @property
    def stream_quality(self) -> str:
        value = self._data.get("stream_quality")
        if value == "high":
            return "mid"
        if value == "normal":
            return "low"
        if value in {"low", "mid", "hi-res"}:
            return value
        return "mid"

    @stream_quality.setter
    def stream_quality(self, value: str) -> None:
        if value not in {"low", "mid", "hi-res"}:
            value = "mid"
        self.set("stream_quality", value)

    @property
    def equalizer_visible(self) -> bool:
        return bool(self._data.get("equalizer_visible", True))

    @equalizer_visible.setter
    def equalizer_visible(self, value: bool) -> None:
        self.set("equalizer_visible", bool(value))

    @property
    def wave_track_id(self) -> int:
        try:
            return max(0, int(self._data.get("wave_track_id") or 0))
        except (TypeError, ValueError):
            return 0

    @wave_track_id.setter
    def wave_track_id(self, value: int) -> None:
        self.set("wave_track_id", max(0, int(value)))

    @property
    def wave_position(self) -> int:
        try:
            return max(0, int(self._data.get("wave_position") or 0))
        except (TypeError, ValueError):
            return 0

    @wave_position.setter
    def wave_position(self, value: int) -> None:
        self.set("wave_position", max(0, int(value)))

    @property
    def wave_saved_at(self) -> float:
        try:
            return max(0.0, float(self._data.get("wave_saved_at") or 0))
        except (TypeError, ValueError):
            return 0.0

    @wave_saved_at.setter
    def wave_saved_at(self, value: float) -> None:
        self.set("wave_saved_at", max(0.0, float(value)))

    @property
    def wave_uid(self) -> str:
        value = self._data.get("wave_uid")
        return value.strip() if isinstance(value, str) else ""

    @wave_uid.setter
    def wave_uid(self, value: str) -> None:
        self.set("wave_uid", (value or "").strip()[:64])

    @property
    def likes_track_id(self) -> int:
        try:
            return max(0, int(self._data.get("likes_track_id") or 0))
        except (TypeError, ValueError):
            return 0

    @likes_track_id.setter
    def likes_track_id(self, value: int) -> None:
        self.set("likes_track_id", max(0, int(value)))

    @property
    def likes_position(self) -> int:
        try:
            return max(0, int(self._data.get("likes_position") or 0))
        except (TypeError, ValueError):
            return 0

    @likes_position.setter
    def likes_position(self, value: int) -> None:
        self.set("likes_position", max(0, int(value)))

    @property
    def likes_saved_at(self) -> float:
        try:
            return max(0.0, float(self._data.get("likes_saved_at") or 0))
        except (TypeError, ValueError):
            return 0.0

    @likes_saved_at.setter
    def likes_saved_at(self, value: float) -> None:
        self.set("likes_saved_at", max(0.0, float(value)))

    @property
    def likes_uid(self) -> str:
        value = self._data.get("likes_uid")
        return value.strip() if isinstance(value, str) else ""

    @likes_uid.setter
    def likes_uid(self, value: str) -> None:
        self.set("likes_uid", (value or "").strip()[:64])

    @property
    def stars_orbit_active(self) -> bool:
        return bool(self._data.get("stars_orbit_active", False))

    @stars_orbit_active.setter
    def stars_orbit_active(self, value: bool) -> None:
        self.set("stars_orbit_active", bool(value))

    @property
    def stars_orbit_mode(self) -> str:
        value = self._data.get("stars_orbit_mode")
        if value in {"off", "track", "shuffle"}:
            return str(value)
        return "off"

    @stars_orbit_mode.setter
    def stars_orbit_mode(self, value: str) -> None:
        mode = value if value in {"off", "track", "shuffle"} else "off"
        self.set("stars_orbit_mode", mode)

    @property
    def disk_track_path(self) -> str:
        value = self._data.get("disk_track_path")
        return value.strip() if isinstance(value, str) else ""

    @disk_track_path.setter
    def disk_track_path(self, value: str) -> None:
        self.set("disk_track_path", str(value or "").strip())

    @property
    def disk_position(self) -> int:
        try:
            return max(0, int(self._data.get("disk_position") or 0))
        except (TypeError, ValueError):
            return 0

    @disk_position.setter
    def disk_position(self, value: int) -> None:
        self.set("disk_position", max(0, int(value)))

    @property
    def disk_saved_at(self) -> float:
        try:
            return max(0.0, float(self._data.get("disk_saved_at") or 0))
        except (TypeError, ValueError):
            return 0.0

    @disk_saved_at.setter
    def disk_saved_at(self, value: float) -> None:
        self.set("disk_saved_at", max(0.0, float(value)))

    @property
    def local_orbit_folder(self) -> str:
        value = self._data.get("local_orbit_folder")
        return value.strip() if isinstance(value, str) else ""

    @local_orbit_folder.setter
    def local_orbit_folder(self, value: str) -> None:
        self.set("local_orbit_folder", str(value or "").strip())

    @property
    def local_orbit_recursive(self) -> bool:
        return bool(self._data.get("local_orbit_recursive", False))

    @local_orbit_recursive.setter
    def local_orbit_recursive(self, value: bool) -> None:
        self.set("local_orbit_recursive", bool(value))

    @property
    def local_orbit_track_path(self) -> str:
        value = self._data.get("local_orbit_track_path")
        return value.strip() if isinstance(value, str) else ""

    @local_orbit_track_path.setter
    def local_orbit_track_path(self, value: str) -> None:
        self.set("local_orbit_track_path", str(value or "").strip())

    @property
    def local_orbit_position(self) -> int:
        try:
            return max(0, int(self._data.get("local_orbit_position") or 0))
        except (TypeError, ValueError):
            return 0

    @local_orbit_position.setter
    def local_orbit_position(self, value: int) -> None:
        self.set("local_orbit_position", max(0, int(value)))

    @property
    def local_orbit_repeat(self) -> str:
        value = self._data.get("local_orbit_repeat")
        if value in {"off", "track", "folder", "shuffle"}:
            return str(value)
        return "off"

    @local_orbit_repeat.setter
    def local_orbit_repeat(self, value: str) -> None:
        mode = value if value in {"off", "track", "folder", "shuffle"} else "off"
        self.set("local_orbit_repeat", mode)

    @staticmethod
    def _tab_repeat_value(value) -> str:
        return (
            str(value)
            if value in {"off", "track", "folder", "shuffle"}
            else "off"
        )

    @property
    def wave_repeat_mode(self) -> str:
        return self._tab_repeat_value(self._data.get("wave_repeat_mode"))

    @wave_repeat_mode.setter
    def wave_repeat_mode(self, value: str) -> None:
        self.set("wave_repeat_mode", self._tab_repeat_value(value))

    @property
    def likes_repeat_mode(self) -> str:
        return self._tab_repeat_value(self._data.get("likes_repeat_mode"))

    @likes_repeat_mode.setter
    def likes_repeat_mode(self, value: str) -> None:
        self.set("likes_repeat_mode", self._tab_repeat_value(value))

    @property
    def echo_repeat_mode(self) -> str:
        return self._tab_repeat_value(self._data.get("echo_repeat_mode"))

    @echo_repeat_mode.setter
    def echo_repeat_mode(self, value: str) -> None:
        self.set("echo_repeat_mode", self._tab_repeat_value(value))

    @property
    def disk_repeat_mode(self) -> str:
        return self._tab_repeat_value(self._data.get("disk_repeat_mode"))

    @disk_repeat_mode.setter
    def disk_repeat_mode(self, value: str) -> None:
        self.set("disk_repeat_mode", self._tab_repeat_value(value))

    @property
    def local_orbit_playing(self) -> bool:
        return bool(self._data.get("local_orbit_playing", False))

    @local_orbit_playing.setter
    def local_orbit_playing(self, value: bool) -> None:
        self.set("local_orbit_playing", bool(value))

    @property
    def local_orbit_saved_at(self) -> float:
        try:
            return max(0.0, float(self._data.get("local_orbit_saved_at") or 0))
        except (TypeError, ValueError):
            return 0.0

    @local_orbit_saved_at.setter
    def local_orbit_saved_at(self, value: float) -> None:
        self.set("local_orbit_saved_at", max(0.0, float(value)))

    @property
    def last_local_playback(self) -> str:
        """Последний источник: «Проводник», локальная орбита или другое."""
        value = self._data.get("last_local_playback")
        return value if value in {"disk", "local", "other"} else ""

    @last_local_playback.setter
    def last_local_playback(self, value: str) -> None:
        mode = value if value in {"disk", "local", "other"} else ""
        self.set("last_local_playback", mode)

    @property
    def wave_seed_id(self) -> int:
        try:
            return max(0, int(self._data.get("wave_seed_id") or 0))
        except (TypeError, ValueError):
            return 0

    @wave_seed_id.setter
    def wave_seed_id(self, value: int) -> None:
        self.set("wave_seed_id", max(0, int(value)))

    @property
    def wave_seed_title(self) -> str:
        value = self._data.get("wave_seed_title")
        return value.strip() if isinstance(value, str) else ""

    @wave_seed_title.setter
    def wave_seed_title(self, value: str) -> None:
        text = (value or "").strip()[:300]
        self.set("wave_seed_title", text)

    @property
    def wave_mode(self) -> str:
        value = self._data.get("wave_mode")
        if value in {"track", "artist_radio", "artist_only"}:
            return str(value)
        return "track"

    @wave_mode.setter
    def wave_mode(self, value: str) -> None:
        mode = value if value in {"track", "artist_radio", "artist_only"} else "track"
        self.set("wave_mode", mode)

    @property
    def wave_artist_id(self) -> int:
        try:
            return max(0, int(self._data.get("wave_artist_id") or 0))
        except (TypeError, ValueError):
            return 0

    @wave_artist_id.setter
    def wave_artist_id(self, value: int) -> None:
        self.set("wave_artist_id", max(0, int(value)))

    @property
    def pinned_waves(self) -> list[dict]:
        raw = self._data.get("pinned_waves")
        if not isinstance(raw, list):
            return []
        pins: list[dict] = []
        seen: set[int] = set()
        for item in raw:
            if not isinstance(item, dict):
                continue
            try:
                seed_id = max(0, int(item.get("id") or 0))
            except (TypeError, ValueError):
                continue
            if not seed_id or seed_id in seen:
                continue
            seen.add(seed_id)
            pins.append(
                {
                    "id": seed_id,
                    "title": str(item.get("title") or "")[:300],
                    "artist": str(item.get("artist") or "")[:300],
                    "cover": str(item.get("cover") or "")[:2000],
                }
            )
        return pins

    def set_pinned_waves(self, pins: list[dict]) -> None:
        self.set("pinned_waves", pins[:64])

    @property
    def theme(self) -> str:
        value = self._data.get("theme")
        return value if value in {"dark", "light"} else "dark"

    @theme.setter
    def theme(self, value: str) -> None:
        self.set("theme", value if value in {"dark", "light"} else "dark")

    @property
    def animated_ambient(self) -> bool:
        return bool(self._data.get("animated_ambient", True))

    @animated_ambient.setter
    def animated_ambient(self, value: bool) -> None:
        self.set("animated_ambient", bool(value))

    @property
    def use_monitor_refresh_rate(self) -> bool:
        return bool(self._data.get("use_monitor_refresh_rate", False))

    @use_monitor_refresh_rate.setter
    def use_monitor_refresh_rate(self, value: bool) -> None:
        self.set("use_monitor_refresh_rate", bool(value))

    @property
    def autostart(self) -> bool:
        return bool(self._data.get("autostart", False))

    @autostart.setter
    def autostart(self, value: bool) -> None:
        self.set("autostart", bool(value))

    @property
    def autoplay_on_start(self) -> bool:
        return bool(self._data.get("autoplay_on_start", False))

    @autoplay_on_start.setter
    def autoplay_on_start(self, value: bool) -> None:
        self.set("autoplay_on_start", bool(value))

    @property
    def remember_position(self) -> bool:
        return bool(self._data.get("remember_position", True))

    @remember_position.setter
    def remember_position(self, value: bool) -> None:
        self.set("remember_position", bool(value))
        if not value:
            self.clear_saved_track()

    @property
    def download_likes_on_start(self) -> bool:
        return bool(self._data.get("download_likes_on_start", False))

    @download_likes_on_start.setter
    def download_likes_on_start(self, value: bool) -> None:
        self.set("download_likes_on_start", bool(value))

    @property
    def delete_unliked_downloads(self) -> bool:
        return bool(self._data.get("delete_unliked_downloads", False))

    @delete_unliked_downloads.setter
    def delete_unliked_downloads(self, value: bool) -> None:
        self.set("delete_unliked_downloads", bool(value))

    @property
    def likes_view(self) -> str:
        value = str(self._data.get("likes_view") or "").strip().lower()
        return (
            value
            if value in {"list", "albums", "artists", "cover"}
            else "cover"
        )

    @likes_view.setter
    def likes_view(self, value: str) -> None:
        value = str(value or "").strip().lower()
        if value not in {"list", "albums", "artists", "cover"}:
            value = "cover"
        self.set("likes_view", value)

    @property
    def likes_animated_covers(self) -> bool:
        return bool(self._data.get("likes_animated_covers", True))

    @likes_animated_covers.setter
    def likes_animated_covers(self, value: bool) -> None:
        self.set("likes_animated_covers", bool(value))

    @property
    def likes_bookmarks_only(self) -> bool:
        return bool(self._data.get("likes_bookmarks_only", False))

    @likes_bookmarks_only.setter
    def likes_bookmarks_only(self, value: bool) -> None:
        self.set("likes_bookmarks_only", bool(value))

    @property
    def likes_tiles_in_groups(self) -> bool:
        return bool(self._data.get("likes_tiles_in_groups", True))

    @likes_tiles_in_groups.setter
    def likes_tiles_in_groups(self, value: bool) -> None:
        self.set("likes_tiles_in_groups", bool(value))

    @property
    def likes_tile_size(self) -> int:
        return max(
            150, min(420, int(self._data.get("likes_tile_size", 220)))
        )

    @likes_tile_size.setter
    def likes_tile_size(self, value: int) -> None:
        self.set("likes_tile_size", max(150, min(420, int(value))))

    @property
    def search_tile_size(self) -> int:
        return max(
            150, min(420, int(self._data.get("search_tile_size", 220)))
        )

    @search_tile_size.setter
    def search_tile_size(self, value: int) -> None:
        self.set("search_tile_size", max(150, min(420, int(value))))

    @property
    def search_tiles_in_groups(self) -> bool:
        return bool(self._data.get("search_tiles_in_groups", True))

    @search_tiles_in_groups.setter
    def search_tiles_in_groups(self, value: bool) -> None:
        self.set("search_tiles_in_groups", bool(value))

    @property
    def search_animated_covers(self) -> bool:
        return bool(self._data.get("search_animated_covers", True))

    @search_animated_covers.setter
    def search_animated_covers(self, value: bool) -> None:
        self.set("search_animated_covers", bool(value))

    @property
    def orbit_animated_covers(self) -> bool:
        return bool(self._data.get("orbit_animated_covers", True))

    @orbit_animated_covers.setter
    def orbit_animated_covers(self, value: bool) -> None:
        self.set("orbit_animated_covers", bool(value))

    @property
    def albums_tile_size(self) -> int:
        return max(
            150, min(420, int(self._data.get("albums_tile_size", 220)))
        )

    @albums_tile_size.setter
    def albums_tile_size(self, value: int) -> None:
        self.set("albums_tile_size", max(150, min(420, int(value))))

    @property
    def disk_view(self) -> str:
        value = str(self._data.get("disk_view") or "").strip().lower()
        return (
            value
            if value in {"list", "cover", "albums", "artists", "folders"}
            else "folders"
        )

    @disk_view.setter
    def disk_view(self, value: str) -> None:
        value = str(value or "").strip().lower()
        if value not in {"list", "cover", "albums", "artists", "folders"}:
            value = "folders"
        self.set("disk_view", value)

    @property
    def disk_animated_covers(self) -> bool:
        return bool(self._data.get("disk_animated_covers", True))

    @disk_animated_covers.setter
    def disk_animated_covers(self, value: bool) -> None:
        self.set("disk_animated_covers", bool(value))

    @property
    def disk_nav(self) -> list[dict]:
        value = self._data.get("disk_nav")
        if not isinstance(value, list):
            return []
        return [
            dict(item)
            for item in value
            if isinstance(item, dict)
        ]

    @property
    def disk_tiles_in_groups(self) -> bool:
        return bool(self._data.get("disk_tiles_in_groups", True))

    @disk_tiles_in_groups.setter
    def disk_tiles_in_groups(self, value: bool) -> None:
        self.set("disk_tiles_in_groups", bool(value))

    @property
    def disk_tile_size(self) -> int:
        return max(
            150, min(420, int(self._data.get("disk_tile_size", 220)))
        )

    @disk_tile_size.setter
    def disk_tile_size(self, value: int) -> None:
        self.set("disk_tile_size", max(150, min(420, int(value))))

    @disk_nav.setter
    def disk_nav(self, value) -> None:
        self.set(
            "disk_nav",
            [
                dict(item)
                for item in (value or [])
                if isinstance(item, dict)
            ],
        )

    @property
    def bookmarks(self) -> dict[str, list]:
        return normalize_bookmarks(self._data.get("bookmarks"))

    @bookmarks.setter
    def bookmarks(self, value: Any) -> None:
        self.set("bookmarks", normalize_bookmarks(value))

    @property
    def offline_mode(self) -> bool:
        return bool(self._data.get("offline_mode", False))

    @offline_mode.setter
    def offline_mode(self, value: bool) -> None:
        self.set("offline_mode", bool(value))

    def clear_saved_track(self) -> None:
        self._data["wave_track_id"] = 0
        self._data["wave_position"] = 0
        self._data["wave_saved_at"] = 0
        self._data["likes_track_id"] = 0
        self._data["likes_position"] = 0
        self._data["likes_saved_at"] = 0
        self._data["stars_orbit_active"] = False
        self._data["stars_orbit_mode"] = "off"
        self._data["disk_track_path"] = ""
        self._data["disk_position"] = 0
        self._data["disk_saved_at"] = 0
        self._data["local_orbit_folder"] = ""
        self._data["local_orbit_track_path"] = ""
        self._data["local_orbit_position"] = 0
        self._data["local_orbit_repeat"] = "off"
        self._data["wave_repeat_mode"] = "off"
        self._data["likes_repeat_mode"] = "off"
        self._data["echo_repeat_mode"] = "off"
        self._data["disk_repeat_mode"] = "off"
        self._data["local_orbit_playing"] = False
        self._data["local_orbit_saved_at"] = 0
        self._data["last_local_playback"] = ""
        self.save()

    @property
    def download_layout(self) -> str:
        return normalize_mode(str(self._data.get("download_layout") or ""))

    @download_layout.setter
    def download_layout(self, value: str) -> None:
        self.set("download_layout", normalize_mode(value))

    @property
    def download_template(self) -> str:
        return normalize_template(self._data.get("download_template"))

    @download_template.setter
    def download_template(self, value: str) -> None:
        self.set("download_template", normalize_template(value))

    @property
    def disk_music_dir(self) -> Path | None:
        raw = str(self._data.get("disk_music_dir") or "").strip()
        return Path(raw) if raw else None

    @disk_music_dir.setter
    def disk_music_dir(self, value: Path | str | None) -> None:
        self.set("disk_music_dir", str(value) if value else "")

    @property
    def disk_bookmarks(self) -> dict[str, list]:
        return normalize_string_bookmarks(self._data.get("disk_bookmarks"))

    @disk_bookmarks.setter
    def disk_bookmarks(self, value: Any) -> None:
        normalized = normalize_string_bookmarks(value)
        previous = normalize_string_bookmarks(self._data.get("disk_bookmarks"))
        added = self.disk_bookmark_added
        changed = False
        now = time.time()
        for kind in ("tracks", "albums", "artists"):
            old_keys = set(previous[kind])
            new_keys = set(normalized[kind])
            for key in new_keys - old_keys:
                if key not in added[kind]:
                    added[kind][key] = now
                    changed = True
            for key in old_keys - new_keys:
                if added[kind].pop(key, None) is not None:
                    changed = True
        if not changed and self._data.get("disk_bookmarks") == normalized:
            return
        self._data["disk_bookmarks"] = normalized
        if changed:
            self._data["disk_bookmark_added"] = added
        self.save()

    @property
    def disk_bookmark_added(self) -> dict[str, dict[str, float]]:
        raw = self._data.get("disk_bookmark_added")
        result: dict[str, dict[str, float]] = {
            "tracks": {},
            "albums": {},
            "artists": {},
        }
        if not isinstance(raw, dict):
            return result
        for kind in result:
            values = raw.get(kind)
            if not isinstance(values, dict):
                continue
            for key, value in values.items():
                try:
                    result[kind][str(key)] = float(value)
                except (TypeError, ValueError):
                    continue
        return result

    @disk_bookmark_added.setter
    def disk_bookmark_added(self, value: Any) -> None:
        raw = value if isinstance(value, dict) else {}
        normalized: dict[str, dict[str, float]] = {}
        for kind in ("tracks", "albums", "artists"):
            values = raw.get(kind)
            items: dict[str, float] = {}
            if isinstance(values, dict):
                for key, stamp in values.items():
                    try:
                        items[str(key)] = float(stamp)
                    except (TypeError, ValueError):
                        continue
            normalized[kind] = items
        self.set("disk_bookmark_added", normalized)

    @property
    def disk_bookmark_sort(self) -> str:
        value = str(self._data.get("disk_bookmark_sort") or "alpha")
        return value if value in {"alpha", "artist", "added"} else "alpha"

    @disk_bookmark_sort.setter
    def disk_bookmark_sort(self, value: str) -> None:
        value = str(value)
        if value not in {"alpha", "artist", "added"}:
            value = "alpha"
        self.set("disk_bookmark_sort", value)

    @property
    def disk_bookmarks_only(self) -> bool:
        return bool(self._data.get("disk_bookmarks_only", False))

    @disk_bookmarks_only.setter
    def disk_bookmarks_only(self, value: bool) -> None:
        self.set("disk_bookmarks_only", bool(value))

    @property
    def download_covers(self) -> bool:
        return bool(self._data.get("download_covers", True))

    @download_covers.setter
    def download_covers(self, value: bool) -> None:
        self.set("download_covers", bool(value))

    @property
    def tempo_engine(self) -> str:
        value = self._data.get("audio_tempo_engine")
        return value if value in {"auto", "bass", "qt"} else "auto"

    @tempo_engine.setter
    def tempo_engine(self, value: str) -> None:
        if value not in {"auto", "bass", "qt"}:
            value = "auto"
        self.set("audio_tempo_engine", value)

    @property
    def audio_device(self) -> str:
        value = self._data.get("audio_device")
        return value if isinstance(value, str) else ""

    @audio_device.setter
    def audio_device(self, value: str) -> None:
        self.set("audio_device", (value or "").strip()[:256])


def trim_track_cache(limit: int = CACHE_LIMIT_BYTES) -> None:
    """Удаляет самые старые файлы кэша, если он превысил лимит."""
    _trim_dir(TRACK_CACHE_DIR, "*", limit)


def trim_cover_cache(limit: int = COVER_CACHE_LIMIT_BYTES) -> None:
    """То же для кэша обложек."""
    _trim_dir(COVER_CACHE_DIR, "*.img", limit)


def _trim_dir(directory: Path, pattern: str, limit: int) -> None:
    try:
        files = [p for p in directory.glob(pattern) if p.is_file()]
        total = sum(p.stat().st_size for p in files)
        if total <= limit:
            return
        files.sort(key=lambda p: p.stat().st_mtime)
        for path in files:
            if total <= limit:
                break
            try:
                size = path.stat().st_size
                path.unlink()
                total -= size
            except OSError:
                pass
    except OSError:
        pass
