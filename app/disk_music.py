"""Локальная музыка с диска: сканирование папок и группировка."""

from __future__ import annotations

import base64
import hashlib
import json
import os
import re
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from app.config import CACHE_DIR
from app.textutil import (
    looks_broken_tag,
    parse_filename_tags,
    repair_mojibake,
)

AUDIO_SUFFIXES = {
    ".mp1",
    ".mp2",
    ".mp3",
    ".flac",
    ".m4a",
    ".wav",
    ".ogg",
    ".aac",
    ".wma",
    ".alac",
    ".aif",
    ".aiff",
}
PLAYLIST_SUFFIXES = {".m3u", ".m3u8"}
CUE_SUFFIXES = {".cue"}
COVER_SUFFIXES = {".jpg", ".jpeg", ".png", ".webp", ".bmp"}
_FOLDER_COVER_CACHE: dict[tuple[Path, bool], Path | None] = {}
_ANCESTOR_COVER_CACHE: dict[tuple[Path, Path], Path | None] = {}
DISK_COVER_DIR = CACHE_DIR / "disk_covers"
DISK_LIBRARY_CACHE = CACHE_DIR / "disk_library.json"
DISK_LIBRARY_VERSION = 9
_YEAR_PREFIX = re.compile(r"^\d{4}\s*-\s*")
_TRACK_PREFIX = re.compile(r"^\s*\d{1,3}[.\s-]+")
_ID_SUFFIX = re.compile(r"\s*\[[^\]]*\]\s*$")


@dataclass(slots=True)
class DiskArtist:
    name: str


@dataclass(slots=True)
class DiskAlbum:
    title: str
    version: str | None = None


@dataclass(slots=True)
class DiskTrack:
    id: int
    title: str
    artists: list[DiskArtist]
    albums: list[DiskAlbum]
    duration_ms: int
    path: Path
    folder: Path
    track_number: int = 0
    cover_path: Path | None = None
    version: str | None = None
    cover_uri: str = ""
    available: bool = True
    is_disk: bool = True
    stream_url: str = ""
    cue_path: Path | None = None
    cue_start_ms: int = 0
    cue_end_ms: int = 0
    cue_file_duration_ms: int = 0
    cue_markers_ms: tuple[int, ...] = ()

    def get_cover_url(self, size: str = "200x200") -> str:
        if self.cover_path is not None:
            return f"local-cover:{self.cover_path}"
        if self.stream_url:
            seed = f"stream|{self.title}|{self.stream_url}"
            return generated_cover_url(seed, self.title)
        artist = self.artists[0].name if self.artists else ""
        album = self.albums[0].title if self.albums else ""
        seed = f"{artist}|{album}|{self.folder}"
        return generated_cover_url(seed, album or self.title)

    @property
    def is_cue_segment(self) -> bool:
        return self.cue_path is not None

    @property
    def bookmark_key(self) -> str:
        """Ключ закладки: путь, а для CUE-сегмента ещё и начало."""
        key = str(self.path)
        if self.is_cue_segment:
            key = f"{key}#{int(self.cue_start_ms or 0)}"
        return key

    @property
    def timeline_duration_ms(self) -> int:
        if self.is_cue_segment:
            return max(
                int(self.cue_file_duration_ms),
                int(self.cue_end_ms),
                int(self.duration_ms),
            )
        return int(self.duration_ms)


def _initials(value: str) -> str:
    words = re.findall(r"[^\W\d_]+", value, re.UNICODE)
    if words:
        text = "".join(word[0] for word in words[:2])
    else:
        text = value.strip()[:2]
    return text.upper() or "♪"


def generated_cover_url(seed: str, label: str = "") -> str:
    digest = hashlib.md5(  # noqa: S324
        seed.casefold().encode("utf-8", "replace")
    ).hexdigest()[:12]
    return f"generated-cover:{digest}|{_initials(label)}"


@dataclass(slots=True)
class DiskGroup:
    key: str
    title: str
    subtitle: str
    cover_url: str
    tracks: list[DiskTrack] = field(default_factory=list)


def _first(values: Any) -> str:
    if not values:
        return ""
    if isinstance(values, str):
        return repair_mojibake(values.strip())
    try:
        return repair_mojibake(str(values[0] or "").strip())
    except (IndexError, TypeError):
        return ""


def _values(values: Any) -> list[str]:
    if not values:
        return []
    if isinstance(values, str):
        return [
            repair_mojibake(part.strip())
            for part in values.split(";")
            if part.strip()
        ]
    result: list[str] = []
    for value in values:
        text = repair_mojibake(str(value).strip())
        if text:
            result.append(text)
    return result


def clean_name(value: str) -> str:
    text = _ID_SUFFIX.sub("", _TRACK_PREFIX.sub("", value.strip()))
    return text.replace("_", " ").strip() or value.strip()


_STANDARD_COVER_NAMES = {
    "albumart.jpg",
    "albumartlarge.jpg",
    "album.jpg",
    "cover.jpg",
    "cover.png",
    "folder.jpg",
    "folder.png",
    "front.jpg",
    "front.png",
}
_COVER_NAME_ORDER = (
    "cover.jpg",
    "cover.jpeg",
    "cover.png",
    "cover.webp",
    "folder.jpg",
    "folder.jpeg",
    "folder.png",
    "folder.webp",
    "front.jpg",
    "front.jpeg",
    "front.png",
    "front.webp",
    "album.jpg",
    "album.jpeg",
    "album.png",
    "album.webp",
    "albumart.jpg",
    "albumart.png",
    "albumartlarge.jpg",
    "albumartlarge.png",
)


def _named_cover(folder: Path) -> Path | None:
    """Ищет обложку с одним из стандартных имён прямо в папке."""
    for name in _COVER_NAME_ORDER:
        candidate = folder / name
        try:
            if candidate.is_file():
                return candidate
        except OSError:
            pass
    return None


def _ancestor_cover(folder: Path, root: Path) -> Path | None:
    """Обложка из родительской папки вверх до корня библиотеки."""
    folder = Path(folder)
    root = Path(root)
    key = (folder, root)
    if key in _ANCESTOR_COVER_CACHE:
        return _ANCESTOR_COVER_CACHE[key]
    cover: Path | None = None
    current = folder.parent
    while True:
        try:
            current.relative_to(root)
        except ValueError:
            break
        cover = _named_cover(current)
        if cover is not None:
            break
        if current == root or current.parent == current:
            break
        current = current.parent
    _ANCESTOR_COVER_CACHE[key] = cover
    return cover


def _cover_priority(path: Path, folder: Path) -> tuple[int, int, int, str]:
    """Выбирает самую полезную обложку из вложенных папок.

    Раньше сортировка шла только по пути, поэтому для папки с интернет-
    радио могла достаться крошечная AlbumArtSmall.jpg, растянутая на
    всю плитку. Теперь предпочитаем стандартные имена и крупные файлы.
    """
    try:
        depth = len(path.relative_to(folder).parts)
    except ValueError:
        depth = 99
    name = path.name.casefold()
    if name in _STANDARD_COVER_NAMES:
        kind = 0
    elif "small" in name or "thumb" in name:
        kind = 2
    else:
        kind = 1
    try:
        size = path.stat().st_size
    except OSError:
        size = 0
    return depth, kind, -size, str(path).casefold()


def _folder_cover(folder: Path, recursive: bool = True) -> Path | None:
    cache_key = (folder, bool(recursive))
    if cache_key in _FOLDER_COVER_CACHE:
        return _FOLDER_COVER_CACHE[cache_key]
    cover: Path | None = _named_cover(folder)
    if cover is None:
        candidates: list[Path] = []
        try:
            entries = folder.rglob("*") if recursive else folder.iterdir()
            for candidate in entries:
                try:
                    if (
                        candidate.is_file()
                        and not candidate.name.startswith(".")
                        and candidate.suffix.lower() in COVER_SUFFIXES
                    ):
                        candidates.append(candidate)
                except OSError:
                    continue
        except OSError:
            candidates = []
        if candidates:
            candidates.sort(
                key=lambda path: _cover_priority(path, folder)
            )
            cover = candidates[0]
    _FOLDER_COVER_CACHE[cache_key] = cover
    return cover


def _cover_cache_path(path: Path) -> Path:
    digest = hashlib.md5(  # noqa: S324
        str(path).casefold().encode("utf-8", "replace")
    ).hexdigest()
    return DISK_COVER_DIR / f"{digest}.img"


def _embedded_cover(path: Path) -> Path | None:
    """Достаёт встроенную обложку из тегов и кэширует её файлом."""
    cache = _cover_cache_path(path)
    try:
        if cache.is_file() and cache.stat().st_mtime >= path.stat().st_mtime:
            return cache
    except OSError:
        pass
    data: bytes | None = None
    try:
        from mutagen import File as MutagenFile

        audio = MutagenFile(str(path))
        if audio is None:
            return None
        pictures = getattr(audio, "pictures", None)
        if pictures:
            picture = pictures[0]
            data = bytes(getattr(picture, "data", b"") or b"")
        tags = getattr(audio, "tags", None)
        if data is None and tags is not None:
            getall = getattr(tags, "getall", None)
            if callable(getall):
                pictures = getall("APIC")
                if pictures:
                    data = bytes(getattr(pictures[0], "data", b"") or b"")
            if data is None:
                cover = tags.get("covr")
                if cover:
                    data = bytes(cover[0])
            if data is None:
                block = tags.get("metadata_block_picture")
                if block:
                    from mutagen.flac import Picture

                    if isinstance(block, (list, tuple)):
                        block = block[0]
                    data = Picture(base64.b64decode(block)).data
    except Exception:  # noqa: BLE001
        return None
    if not data:
        return None
    try:
        DISK_COVER_DIR.mkdir(parents=True, exist_ok=True)
        cache.write_bytes(data)
    except OSError:
        return None
    return cache


def _read_track(path: Path, track_id: int, root: Path) -> DiskTrack:
    title = ""
    artists: list[str] = []
    album = ""
    track_number = 0
    duration_ms = 0
    try:
        from mutagen import File as MutagenFile

        audio = MutagenFile(str(path), easy=True)
        tags = getattr(audio, "tags", None) or {}
        title = _first(tags.get("title"))
        artists = _values(tags.get("artist"))
        album = _first(tags.get("album"))
        number_text = _first(tags.get("tracknumber"))
        if number_text:
            match = re.match(r"\d+", number_text)
            if match:
                track_number = int(match.group(0))
        info = getattr(audio, "info", None)
        if info is not None:
            duration_ms = max(0, int(float(getattr(info, "length", 0) or 0) * 1000))
    except Exception:  # noqa: BLE001
        pass

    parsed_artist, parsed_album, parsed_title, parsed_number = (
        parse_filename_tags(path.stem)
    )
    if not title or looks_broken_tag(title):
        title = parsed_title or clean_name(path.stem)
    artists = [
        name for name in artists if not looks_broken_tag(name)
    ]
    if not artists and parsed_artist:
        artists = [parsed_artist]
    if not artists:
        parent_name = path.parent.name
        if _YEAR_PREFIX.match(parent_name) or _folder_cover(path.parent):
            artist_name = path.parent.parent.name
        else:
            artist_name = parent_name
        artists = [clean_name(artist_name) or "Неизвестный исполнитель"]
    if not album or looks_broken_tag(album):
        album = parsed_album
    if not album:
        album = clean_name(path.parent.name)
    if not album:
        album = clean_name(root.name)
    if track_number <= 0 and parsed_number > 0:
        track_number = parsed_number
    cover = _embedded_cover(path)
    if cover is None:
        cover = _folder_cover(path.parent)
    if cover is None:
        cover = _ancestor_cover(path.parent, root)
    if cover is None and path.parent != root:
        try:
            candidate = path.parent.parent / "artist.jpg"
            if candidate.is_file():
                cover = candidate
        except OSError:
            pass

    return DiskTrack(
        id=track_id,
        title=title,
        artists=[DiskArtist(name) for name in artists],
        albums=[DiskAlbum(album)] if album else [],
        duration_ms=duration_ms,
        path=path,
        folder=path.parent,
        track_number=track_number,
        cover_path=cover,
    )


def _playlist_streams(path: Path) -> list[tuple[str, str]]:
    """Возвращает пары (название, URL) из m3u/m3u8."""
    try:
        text = path.read_text(encoding="utf-8-sig", errors="replace")
    except OSError:
        return []
    result: list[tuple[str, str]] = []
    title = ""
    for raw in text.splitlines():
        line = raw.strip()
        if not line:
            continue
        if line.upper().startswith("#EXTINF:"):
            payload = line.split(":", 1)[1]
            title = payload.rsplit(",", 1)[-1].strip()
            continue
        if line.startswith("#"):
            continue
        if line.startswith(("http://", "https://")):
            result.append((title or line, line))
        title = ""
    return result


def _read_playlist(path: Path, root: Path) -> list[DiskTrack]:
    folder = path.parent
    # У интернет-радио не берём случайную картинку из вложенной папки:
    # она относится к другим трекам и обычно слишком мелкая для плитки.
    cover = _folder_cover(folder, recursive=False)
    album = clean_name(path.stem) or folder.name
    tracks: list[DiskTrack] = []
    for title, url in _playlist_streams(path):
        tracks.append(
            DiskTrack(
                id=0,
                title=title,
                artists=[DiskArtist("Интернет-радио")],
                albums=[DiskAlbum(album)] if album else [],
                duration_ms=0,
                path=path,
                folder=folder,
                cover_path=cover,
                stream_url=url,
            )
        )
    return tracks


def _cue_text_usable(text: str) -> bool:
    value = str(text or "").strip()
    if not value or looks_broken_tag(value):
        return False
    if value[0] in ".?":
        return False
    return any(char.isalnum() for char in value)


def _decode_cue(path: Path) -> str:
    data = path.read_bytes()
    try:
        from charset_normalizer import from_bytes

        best = from_bytes(data).best()
        if best is not None:
            return str(best)
    except Exception:  # noqa: BLE001
        pass
    for encoding in ("utf-8-sig", "cp932", "shift_jis", "cp1251", "latin-1"):
        try:
            return data.decode(encoding)
        except UnicodeDecodeError:
            continue
    return data.decode("utf-8", "replace")


def _cue_time_ms(value: str) -> int:
    parts = value.strip().split(":")
    try:
        minutes = int(parts[0])
        seconds = int(parts[1]) if len(parts) > 1 else 0
        frames = int(parts[2]) if len(parts) > 2 else 0
    except (IndexError, TypeError, ValueError):
        return 0
    return max(0, (minutes * 60 + seconds) * 1000 + round(frames * 1000 / 75))


def _cue_audio_path(cue_path: Path, raw: str) -> Path | None:
    name = raw.strip().replace("\\", "/")
    if not name:
        return None
    candidate = Path(name)
    if not candidate.is_absolute():
        candidate = cue_path.parent / candidate
    try:
        if candidate.is_file():
            return candidate
    except OSError:
        pass
    # Регистр в CUE часто не совпадает с реальным именем файла.
    wanted = Path(name).name.casefold()
    try:
        for entry in cue_path.parent.iterdir():
            if entry.is_file() and entry.name.casefold() == wanted:
                return entry
    except OSError:
        pass
    # ExactAudioCopy часто ссылается на .wav, а рядом лежат .flac.
    wanted_stem = Path(name).stem.casefold()
    try:
        for entry in cue_path.parent.iterdir():
            if (
                entry.is_file()
                and entry.suffix.lower() in AUDIO_SUFFIXES
                and entry.stem.casefold() == wanted_stem
            ):
                return entry
    except OSError:
        pass
    # Если в CUE испорчена кодировка имени, ориентируемся на номер трека.
    prefix_match = re.match(r"\s*(\d{1,3})[.\s_-]", wanted_stem)
    if prefix_match is not None:
        prefix = prefix_match.group(1)
        try:
            matches = [
                entry
                for entry in cue_path.parent.iterdir()
                if entry.is_file()
                and entry.suffix.lower() in AUDIO_SUFFIXES
                and re.match(
                    rf"\s*0*{int(prefix)}(?:[.\s_-]|$)",
                    entry.stem,
                )
            ]
        except OSError:
            matches = []
        if len(matches) == 1:
            return matches[0]
    return None


def _cue_fallback_audio(cue_path: Path) -> Path | None:
    try:
        candidates = [
            entry
            for entry in cue_path.parent.iterdir()
            if entry.is_file() and entry.suffix.lower() in AUDIO_SUFFIXES
        ]
    except OSError:
        return None
    if not candidates:
        return None
    for entry in candidates:
        if entry.stem.casefold() == cue_path.stem.casefold():
            return entry
    return sorted(
        candidates, key=lambda item: len(str(item))
    )[0]


def _audio_length_ms(path: Path) -> int:
    try:
        from mutagen import File as MutagenFile

        audio = MutagenFile(str(path))
        info = getattr(audio, "info", None)
        if info is not None:
            return max(
                0,
                int(float(getattr(info, "length", 0) or 0) * 1000),
            )
    except Exception:  # noqa: BLE001
        pass
    return 0


def _read_cue(
    cue_path: Path, root: Path
) -> tuple[list[DiskTrack], set[Path]]:
    """Разбирает CUE-лист в набор виртуальных треков одного файла."""
    try:
        text = _decode_cue(cue_path)
    except OSError:
        return [], set()
    album_title = ""
    album_performer = ""
    current_file: Path | None = None
    current: dict | None = None
    entries: list[dict] = []
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        upper = line.upper()
        if upper.startswith("FILE "):
            payload = line[5:].strip()
            if payload.startswith('"'):
                end = payload.find('"', 1)
                name = payload[1:end] if end > 1 else payload[1:]
            else:
                name = payload.split()[0] if payload else ""
            current_file = _cue_audio_path(cue_path, name)
            # EAC в многотрековых CUE пишет INDEX 00 текущего трека
            # в предыдущем файле, а INDEX 01 — уже в следующем. Не
            # теряем такой трек при смене FILE: его файл уточнится
            # ниже по INDEX 01.
            if current is not None and current.get("has_index1"):
                current = None
            continue
        if upper.startswith("TRACK "):
            match = re.match(r"TRACK\s+(\d+)", line, re.IGNORECASE)
            if match is None:
                continue
            current = {
                "file": current_file,
                "number": int(match.group(1)),
                "title": "",
                "performer": "",
                "start_ms": 0,
                "has_index1": False,
            }
            entries.append(current)
            continue
        if upper.startswith("TITLE "):
            payload = line[6:].strip().strip('"')
            if current is not None:
                current["title"] = payload
            else:
                album_title = payload
            continue
        if upper.startswith("PERFORMER "):
            payload = line[10:].strip().strip('"')
            if current is not None:
                current["performer"] = payload
            else:
                album_performer = payload
            continue
        if upper.startswith("INDEX "):
            match = re.match(
                r"INDEX\s+(\d+)\s+([0-9:.]+)", line, re.IGNORECASE
            )
            if match is not None and current is not None:
                if int(match.group(1)) == 1:
                    current["start_ms"] = _cue_time_ms(match.group(2))
                    # Для EAC-разметки именно INDEX 01 указывает,
                    # в каком файле реально начинается трек.
                    if current_file is not None:
                        current["file"] = current_file
                    current["has_index1"] = True
    if not entries:
        return [], set()
    fallback = _cue_fallback_audio(cue_path)
    grouped: dict[Path, list[dict]] = {}
    for entry in entries:
        audio = entry.get("file") or fallback
        if audio is None:
            continue
        try:
            if not audio.is_file():
                continue
        except OSError:
            continue
        entry["file"] = audio
        grouped.setdefault(audio, []).append(entry)
    if not grouped:
        return [], set()
    result: list[DiskTrack] = []
    used_files: set[Path] = set()
    for audio, items in grouped.items():
        items.sort(key=lambda item: int(item.get("start_ms") or 0))
        duration = _audio_length_ms(audio)
        file_meta = (
            _read_track(audio, 0, root) if len(items) == 1 else None
        )
        markers = tuple(
            sorted(
                int(item.get("start_ms") or 0)
                for item in items
            )
        )
        cover = _embedded_cover(audio)
        if cover is None and file_meta is not None:
            cover = file_meta.cover_path
        if cover is None:
            cover = _folder_cover(audio.parent)
        if cover is None:
            cover = _ancestor_cover(audio.parent, root)
        if cover is None and audio.parent != root:
            try:
                candidate = audio.parent.parent / "artist.jpg"
                if candidate.is_file():
                    cover = candidate
            except OSError:
                pass
        album = (
            album_title.strip()
            or clean_name(audio.parent.name)
            or clean_name(cue_path.stem)
        )
        performers = [
            str(item.get("performer") or "").strip() for item in items
        ]
        common_performer = next(
            (name for name in performers if _cue_text_usable(name)),
            album_performer if _cue_text_usable(album_performer) else "",
        )
        if not common_performer and file_meta is not None:
            common_performer = (
                file_meta.artists[0].name if file_meta.artists else ""
            )
        if not common_performer:
            parent_name = audio.parent.name
            if _YEAR_PREFIX.match(parent_name) or _folder_cover(audio.parent):
                parent_name = audio.parent.parent.name
            common_performer = clean_name(parent_name) or (
                "Неизвестный исполнитель"
            )
        for index, item in enumerate(items):
            start = max(0, int(item.get("start_ms") or 0))
            end = (
                int(items[index + 1].get("start_ms") or 0)
                if index + 1 < len(items)
                else duration
            )
            if end <= start:
                end = duration
            length = max(0, end - start)
            title = str(item.get("title") or "").strip()
            if not _cue_text_usable(title) and file_meta is not None:
                title = file_meta.title
            if not _cue_text_usable(title):
                title = f"Трек {int(item.get('number') or index + 1):02d}"
            performer = (
                str(item.get("performer") or "").strip()
                if _cue_text_usable(str(item.get("performer") or ""))
                else common_performer
            )
            result.append(
                DiskTrack(
                    id=0,
                    title=title,
                    artists=[DiskArtist(performer)],
                    albums=[DiskAlbum(album)] if album else [],
                    duration_ms=length,
                    path=audio,
                    folder=audio.parent,
                    track_number=int(item.get("number") or index + 1),
                    cover_path=cover,
                    cue_path=cue_path,
                    cue_start_ms=start,
                    cue_end_ms=end,
                    cue_file_duration_ms=duration,
                    cue_markers_ms=markers,
                )
            )
        used_files.add(audio)
    return result, used_files


def scan_music_folder(
    root: Path,
    progress: Callable[[int, int, str], None] | None = None,
    cancelled: Callable[[], bool] | None = None,
) -> list[DiskTrack]:
    _FOLDER_COVER_CACHE.clear()
    _ANCESTOR_COVER_CACHE.clear()
    """Рекурсивно сканирует папку и возвращает локальные треки."""
    root = Path(root)
    files: list[Path] = []
    for current, dirs, names in os.walk(root, onerror=lambda _e: None):
        dirs[:] = [name for name in dirs if not name.startswith(".")]
        base = Path(current)
        for name in names:
            path = base / name
            suffix = path.suffix.lower()
            if (
                suffix in AUDIO_SUFFIXES
                or suffix in PLAYLIST_SUFFIXES
                or suffix in CUE_SUFFIXES
            ):
                files.append(path)
    files.sort(key=lambda item: str(item).casefold())
    cue_tracks: dict[Path, list[DiskTrack]] = {}
    cue_audio: set[Path] = set()
    for path in files:
        if path.suffix.lower() not in CUE_SUFFIXES:
            continue
        try:
            parsed, audio_files = _read_cue(path, root)
        except Exception:  # noqa: BLE001
            continue
        if parsed:
            cue_tracks[path] = parsed
            cue_audio.update(audio_files)
    tracks: list[DiskTrack] = []
    total = len(files)
    track_id = 1
    for index, path in enumerate(files, start=1):
        if cancelled is not None and cancelled():
            return []
        suffix = path.suffix.lower()
        try:
            if suffix in CUE_SUFFIXES:
                for track in cue_tracks.get(path, []):
                    track.id = track_id
                    track_id += 1
                    tracks.append(track)
            elif suffix in PLAYLIST_SUFFIXES:
                for track in _read_playlist(path, root):
                    track.id = track_id
                    track_id += 1
                    tracks.append(track)
            elif path not in cue_audio:
                tracks.append(_read_track(path, track_id, root))
                track_id += 1
        except Exception:  # noqa: BLE001
            pass
        if progress is not None:
            progress(index, total, path.name)
    return tracks


def save_library_cache(root: Path, tracks: list[DiskTrack]) -> None:
    """Сохраняет результат сканирования, чтобы не сканировать при запуске."""
    payload = {
        "version": DISK_LIBRARY_VERSION,
        "folder": str(root),
        "tracks": [
            {
                "id": int(track.id),
                "title": track.title,
                "artists": [artist.name for artist in track.artists],
                "albums": [
                    {"title": album.title, "version": album.version}
                    for album in track.albums
                ],
                "duration_ms": int(track.duration_ms),
                "path": str(track.path),
                "folder": str(track.folder),
                "track_number": int(track.track_number),
                "cover_path": (
                    str(track.cover_path)
                    if track.cover_path is not None
                    else None
                ),
                "version": track.version,
                "cover_uri": track.cover_uri,
                "available": bool(track.available),
                "stream_url": track.stream_url,
                "cue_path": (
                    str(track.cue_path)
                    if track.cue_path is not None
                    else None
                ),
                "cue_start_ms": int(track.cue_start_ms),
                "cue_end_ms": int(track.cue_end_ms),
                "cue_file_duration_ms": int(track.cue_file_duration_ms),
                "cue_markers_ms": list(track.cue_markers_ms),
            }
            for track in tracks
        ],
    }
    try:
        CACHE_DIR.mkdir(parents=True, exist_ok=True)
        temporary = DISK_LIBRARY_CACHE.with_suffix(".json.tmp")
        temporary.write_text(
            json.dumps(payload, ensure_ascii=False),
            encoding="utf-8",
        )
        temporary.replace(DISK_LIBRARY_CACHE)
    except OSError:
        pass


def load_library_cache(root: Path) -> list[DiskTrack] | None:
    """Возвращает сохранённую библиотеку для этой папки или None."""
    try:
        data = json.loads(
            DISK_LIBRARY_CACHE.read_text(encoding="utf-8")
        )
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict):
        return None
    if int(data.get("version") or 0) != DISK_LIBRARY_VERSION:
        return None
    if str(data.get("folder") or "") != str(root):
        return None
    result: list[DiskTrack] = []
    for item in data.get("tracks") or []:
        if not isinstance(item, dict):
            continue
        try:
            path = Path(str(item["path"]))
            folder = Path(str(item["folder"]))
            artists = [
                DiskArtist(str(name))
                for name in item.get("artists") or []
                if str(name).strip()
            ]
            albums = [
                DiskAlbum(
                    str(album.get("title") or ""),
                    album.get("version") or None,
                )
                for album in item.get("albums") or []
                if isinstance(album, dict)
                and str(album.get("title") or "").strip()
            ]
            cover_raw = item.get("cover_path")
            cover_path = Path(str(cover_raw)) if cover_raw else None
            if cover_path is not None and not cover_path.is_file():
                # В старом кэше могли остаться пути к прежнему каталогу
                # обложек (например, после смены имени приложения).
                if cover_path.parent.name == "disk_covers":
                    candidate = DISK_COVER_DIR / cover_path.name
                    cover_path = candidate if candidate.is_file() else None
                else:
                    cover_path = None
            result.append(
                DiskTrack(
                    id=int(item["id"]),
                    title=str(item.get("title") or ""),
                    artists=artists,
                    albums=albums,
                    duration_ms=int(item.get("duration_ms") or 0),
                    path=path,
                    folder=folder,
                    track_number=int(
                        item.get("track_number") or 0
                    ),
                    cover_path=cover_path,
                    version=item.get("version") or None,
                    cover_uri=str(item.get("cover_uri") or ""),
                    available=bool(item.get("available", True)),
                    stream_url=str(item.get("stream_url") or ""),
                    cue_path=(
                        Path(str(item["cue_path"]))
                        if item.get("cue_path")
                        else None
                    ),
                    cue_start_ms=int(item.get("cue_start_ms") or 0),
                    cue_end_ms=int(item.get("cue_end_ms") or 0),
                    cue_file_duration_ms=int(
                        item.get("cue_file_duration_ms") or 0
                    ),
                    cue_markers_ms=tuple(
                        int(value)
                        for value in (item.get("cue_markers_ms") or [])
                    ),
                )
            )
        except (KeyError, TypeError, ValueError):
            continue
    return result


def plural_ru(count: int, one: str, few: str, many: str) -> str:
    if count % 10 == 1 and count % 100 != 11:
        return one
    if count % 10 in (2, 3, 4) and count % 100 not in (12, 13, 14):
        return few
    return many


def group_tracks(
    tracks: list[DiskTrack],
    kind: str,
    root: Path | None = None,
) -> list[DiskGroup]:
    groups: dict[str, DiskGroup] = {}
    for track in tracks:
        if kind == "folders":
            folder = track.folder
            key = str(folder)
            try:
                relative = folder.relative_to(root) if root is not None else folder
            except ValueError:
                relative = folder
            title = folder.name or (root.name if root is not None else "Музыка")
            subtitle = str(relative)
        elif kind == "artists":
            title = track.artists[0].name if track.artists else "Неизвестный исполнитель"
            key = title.casefold()
            subtitle = ""
        else:
            title = (
                track.albums[0].title if track.albums else "Без альбома"
            )
            artist = track.artists[0].name if track.artists else ""
            key = f"{artist.casefold()}|{title.casefold()}"
            subtitle = artist
        group = groups.get(key)
        if group is None:
            cover = track.get_cover_url("300x300")
            group = DiskGroup(
                key=key,
                title=title,
                subtitle=subtitle,
                cover_url=cover,
            )
            groups[key] = group
        group.tracks.append(track)
    result = list(groups.values())
    result.sort(key=lambda item: item.title.casefold())
    for group in result:
        cover_track = next(
            (
                track
                for track in group.tracks
                if track.cover_path is not None
            ),
            None,
        )
        if cover_track is not None:
            group.cover_url = cover_track.get_cover_url("300x300")
        count = len(group.tracks)
        tracks_word = plural_ru(count, "трек", "трека", "треков")
        if kind == "artists":
            albums = len(
                {
                    track.albums[0].title
                    for track in group.tracks
                    if track.albums
                }
            )
            albums_word = plural_ru(
                albums, "альбом", "альбома", "альбомов"
            )
            group.subtitle = (
                f"{albums} {albums_word} · {count} {tracks_word}"
            )
        else:
            group.subtitle = f"{count} {tracks_word}" + (
                f" · {group.subtitle}" if group.subtitle else ""
            )
    return result
