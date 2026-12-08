"""Локальные закладки Kiroshi Player."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

BOOKMARK_KINDS = ("tracks", "albums", "artists")


def _tracks(values: Any) -> list[int]:
    result: list[int] = []
    seen: set[int] = set()
    for value in values or []:
        try:
            track_id = int(value)
        except (TypeError, ValueError):
            continue
        if track_id <= 0 or track_id in seen:
            continue
        seen.add(track_id)
        result.append(track_id)
    return result[:20000]


def _keys(values: Any) -> list[str]:
    result: list[str] = []
    seen: set[str] = set()
    for value in values or []:
        key = str(value or "").strip()
        if not key or key in seen:
            continue
        seen.add(key)
        result.append(key)
    return result[:20000]


def empty_bookmarks() -> dict[str, list]:
    return {"tracks": [], "albums": [], "artists": []}


def normalize_bookmarks(raw: Any) -> dict[str, list]:
    if not isinstance(raw, dict):
        return empty_bookmarks()
    return {
        "tracks": _tracks(raw.get("tracks")),
        "albums": _keys(raw.get("albums")),
        "artists": _keys(raw.get("artists")),
    }


def empty_string_bookmarks() -> dict[str, list]:
    """Закладки диска: все ключи строковые (пути, альбомы, исполнители)."""
    return {"tracks": [], "albums": [], "artists": []}


def normalize_string_bookmarks(raw: Any) -> dict[str, list]:
    if not isinstance(raw, dict):
        return empty_string_bookmarks()
    return {
        "tracks": _keys(raw.get("tracks")),
        "albums": _keys(raw.get("albums")),
        "artists": _keys(raw.get("artists")),
    }


def merge_bookmarks(*items: Any) -> dict[str, list]:
    merged = empty_bookmarks()
    for item in items:
        data = normalize_bookmarks(item)
        merged["tracks"].extend(data["tracks"])
        merged["albums"].extend(data["albums"])
        merged["artists"].extend(data["artists"])
    return normalize_bookmarks(merged)


def merge_string_bookmarks(*items: Any) -> dict[str, list]:
    merged = empty_string_bookmarks()
    for item in items:
        data = normalize_string_bookmarks(item)
        merged["tracks"].extend(data["tracks"])
        merged["albums"].extend(data["albums"])
        merged["artists"].extend(data["artists"])
    return normalize_string_bookmarks(merged)


def bookmarks_count(bookmarks: Any) -> int:
    data = normalize_bookmarks(bookmarks)
    return sum(len(data[kind]) for kind in BOOKMARK_KINDS)


def string_bookmarks_count(bookmarks: Any) -> int:
    data = normalize_string_bookmarks(bookmarks)
    return sum(len(data[kind]) for kind in BOOKMARK_KINDS)


def _normalized_path(value: Any) -> str:
    try:
        return os.path.normcase(str(Path(value).resolve()))
    except OSError:
        return os.path.normcase(str(value))


def unique_bookmarks_count(
    bookmarks: Any,
    disk_bookmarks: Any,
    downloaded_paths: dict[int, Any] | None = None,
) -> int:
    """Считает одну закладку на скачанный трек, даже если она в двух списках."""
    data = normalize_bookmarks(bookmarks)
    disk = normalize_string_bookmarks(disk_bookmarks)
    disk_tracks = {
        _normalized_path(value)
        for value in disk["tracks"]
        if str(value or "").strip()
    }
    total = sum(len(data[kind]) for kind in BOOKMARK_KINDS)
    total += len(disk_tracks)
    total += len(disk["albums"]) + len(disk["artists"])
    if not downloaded_paths:
        return total
    counted: set[str] = set()
    for raw in data["tracks"]:
        path = downloaded_paths.get(int(raw))
        if path is None:
            continue
        key = _normalized_path(path)
        if key in disk_tracks and key not in counted:
            total -= 1
            counted.add(key)
    return max(0, total)
