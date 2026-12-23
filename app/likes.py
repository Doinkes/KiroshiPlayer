"""Группировка треков «Звёзд» по исполнителям и альбомам.

Данные берутся из самих треков: ``track.artists`` и ``track.albums``.
Если идентификатора нет (например, офлайн-трек собран из тегов файла),
используется нормализованное имя. Это позволяет строить одинаковые
плитки и для онлайн-списка, и для скачанной библиотеки.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import Any

UNKNOWN_ARTIST = "Неизвестный исполнитель"
NO_ALBUM = "Без альбома"


def _text(value: Any) -> str:
    return str(value or "").strip()


def _as_int(value: Any) -> int:
    try:
        return int(value or 0)
    except (TypeError, ValueError):
        return 0


def _normalized(value: Any) -> str:
    return " ".join(_text(value).casefold().split())


def _fixed_url(value: Any, size: str = "400x400") -> str:
    url = _text(value)
    if not url:
        return ""
    if url.startswith(("local-cover:", "generated-cover:")):
        return url
    if url.startswith(("http://", "https://")):
        return url
    if "%%" in url:
        return f"https://{url.replace('%%', size)}"
    return ""


def _track_artists(track: Any) -> list[Any]:
    artists = getattr(track, "artists", None) or []
    return [artist for artist in artists if _text(getattr(artist, "name", ""))]


def _track_album(track: Any) -> Any | None:
    albums = getattr(track, "albums", None) or []
    return albums[0] if albums else None


def _track_cover(track: Any, size: str) -> str:
    try:
        url = _fixed_url(track.get_cover_url(size), size)
    except Exception:  # noqa: BLE001
        url = ""
    if url:
        return url
    if track is None:
        return ""
    try:
        from app.generated_covers import missing_track_cover_url

        return missing_track_cover_url(track)
    except Exception:  # noqa: BLE001
        return ""


def _album_cover(album: Any, track: Any, size: str) -> str:
    url = ""
    if album is not None:
        raw_uri = getattr(album, "cover_uri", None)
        empty_uri = isinstance(raw_uri, str) and not raw_uri.strip()
        if not empty_uri:
            try:
                url = _fixed_url(album.get_cover_url(size), size)
            except Exception:  # noqa: BLE001
                url = ""
        if not url and raw_uri:
            url = _fixed_url(raw_uri, size)
    return url or _track_cover(track, size)


def _artist_cover(artist: Any, size: str) -> str:
    if artist is None:
        return ""
    cover = getattr(artist, "cover", None)
    uri = getattr(cover, "uri", "") if cover is not None else ""
    url = _fixed_url(uri, size)
    if url:
        return url
    return _fixed_url(getattr(artist, "og_image", ""), size)


def _resize_cover_url(url: str, size: str) -> str:
    if not url or url.startswith(("local-cover:", "generated-cover:")):
        return url
    if size and "400x400" in url:
        return url.replace("400x400", size)
    if size and "%%" in url:
        return url.replace("%%", size)
    return url


def _artist_name(artist: Any) -> str:
    return _text(getattr(artist, "name", "")) or UNKNOWN_ARTIST


def _album_title(album: Any) -> str:
    if album is None:
        return NO_ALBUM
    title = _text(getattr(album, "title", "")) or NO_ALBUM
    version = _text(getattr(album, "version", ""))
    return f"{title} ({version})" if version else title


def _artist_key(artist: Any, name: str) -> str:
    artist_id = _as_int(getattr(artist, "id", 0))
    if artist_id > 0:
        return f"artist:{artist_id}"
    return f"artist-name:{_normalized(name)}"


def _album_key(album: Any, title: str, artist_key: str, year: int) -> str:
    album_id = _as_int(getattr(album, "id", 0))
    if album_id > 0:
        return f"album:{album_id}"
    if title == NO_ALBUM:
        return f"single:{artist_key}"
    return (
        f"album-name:{artist_key}|{_normalized(title)}|{int(year)}"
    )


@dataclass(slots=True)
class LikesAlbum:
    """Альбом внутри «Звёзд» — только отмеченные треки."""

    key: str
    album_id: int
    title: str
    year: int
    cover_url: str
    artist_key: str
    artist_name: str
    tracks: list[Any] = field(default_factory=list)
    track_ids: list[int] = field(default_factory=list)

    @property
    def id(self) -> int:
        return self.album_id

    @property
    def track_count(self) -> int:
        return len(self.tracks)

    @property
    def version(self) -> str:
        return ""

    def get_cover_url(self, size: str = "400x400") -> str:
        return _resize_cover_url(self.cover_url, size)


@dataclass(slots=True)
class LikesArtist:
    """Исполнитель внутри «Звёзд»."""

    key: str
    artist_id: int
    name: str
    cover_url: str
    album_keys: list[str] = field(default_factory=list)
    track_ids: list[int] = field(default_factory=list)

    @property
    def id(self) -> int:
        return self.artist_id

    @property
    def album_count(self) -> int:
        return len(self.album_keys)

    @property
    def track_count(self) -> int:
        return len(self.track_ids)

    def get_cover_url(self, size: str = "400x400") -> str:
        return _resize_cover_url(self.cover_url, size)


@dataclass(slots=True)
class LikesGroups:
    albums: dict[str, LikesAlbum] = field(default_factory=dict)
    artists: dict[str, LikesArtist] = field(default_factory=dict)

    def sorted_albums(
        self, artist_key: str = ""
    ) -> list[LikesAlbum]:
        albums = list(self.albums.values())
        if artist_key:
            artist = self.artists.get(artist_key)
            if artist is None:
                return []
            allowed = set(artist.album_keys)
            albums = [album for album in albums if album.key in allowed]
            albums.sort(
                key=lambda album: (
                    album.year > 0,
                    album.year,
                    album.title.casefold(),
                )
            )
            return albums
        albums.sort(
            key=lambda album: (
                album.artist_name.casefold(),
                album.year > 0,
                album.year,
                album.title.casefold(),
            )
        )
        return albums

    def sorted_artists(self) -> list[LikesArtist]:
        return sorted(
            self.artists.values(),
            key=lambda artist: artist.name.casefold(),
        )


def build_likes_groups(tracks: Iterable[Any]) -> LikesGroups:
    """Строит альбомы и исполнителей из списка треков."""
    groups = LikesGroups()
    seen_tracks: set[int] = set()

    for track in tracks:
        track_id = _as_int(getattr(track, "id", 0))
        if track_id <= 0 or track_id in seen_tracks:
            continue
        seen_tracks.add(track_id)

        album = _track_album(track)
        artists = _track_artists(track)
        primary = artists[0] if artists else None
        album_artists = getattr(album, "artists", None) or []
        album_artist = None
        for entry in album_artists:
            if _text(getattr(entry, "name", "")):
                album_artist = entry
                break

        owner = primary or album_artist
        artist_name = _artist_name(owner)
        artist_key = _artist_key(owner, artist_name)
        title = _album_title(album)
        year = _as_int(getattr(album, "year", 0))
        album_key = _album_key(album, title, artist_key, year)

        artist = groups.artists.get(artist_key)
        if artist is None:
            artist = LikesArtist(
                key=artist_key,
                artist_id=_as_int(getattr(owner, "id", 0)),
                name=artist_name,
                cover_url=_artist_cover(owner, "400x400"),
            )
            groups.artists[artist_key] = artist
        if track_id not in artist.track_ids:
            artist.track_ids.append(track_id)

        item = groups.albums.get(album_key)
        if item is None:
            item = LikesAlbum(
                key=album_key,
                album_id=_as_int(getattr(album, "id", 0)),
                title=title,
                year=year,
                cover_url=_album_cover(album, track, "400x400"),
                artist_key=artist_key,
                artist_name=(
                    _artist_name(album_artist)
                    if album_artist is not None
                    else artist_name
                ),
            )
            groups.albums[album_key] = item
        elif not item.cover_url:
            item.cover_url = _album_cover(album, track, "400x400")
        if album_key not in artist.album_keys:
            artist.album_keys.append(album_key)
        if track_id not in item.track_ids:
            item.track_ids.append(track_id)
            item.tracks.append(track)

    # Если у исполнителя не было обложки, берём обложку первого альбома.
    for artist in groups.artists.values():
        if artist.cover_url:
            continue
        for album_key in artist.album_keys:
            album = groups.albums.get(album_key)
            if album is not None and album.cover_url:
                artist.cover_url = album.cover_url
                break

    return groups
