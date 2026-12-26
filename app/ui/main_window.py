"""Главное окно: сайдбар, «Орбита», «Звёзды» и плеер."""

from __future__ import annotations

import base64
import ctypes
import logging
import os
import queue
import random
import subprocess
import sys
import threading
import time
from ctypes import wintypes
from functools import lru_cache
from pathlib import Path

from PySide6.QtCore import (
    QAbstractAnimation,
    QEvent,
    QObject,
    QPoint,
    QProcess,
    QRect,
    Qt,
    QTimer,
    QUrl,
    Signal,
)
from PySide6.QtGui import (
    QCursor,
    QDesktopServices,
    QGuiApplication,
    QKeySequence,
    QPainter,
    QPalette,
    QPixmap,
    QShortcut,
)
from PySide6.QtWidgets import (
    QApplication,
    QDialog,
    QFileDialog,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLayout,
    QMainWindow,
    QMenu,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QStackedWidget,
    QSystemTrayIcon,
    QVBoxLayout,
    QWidget,
)

from app import autostart
from app.animated_cover import (
    reset_spin_boost,
    set_playback_rate,
    trigger_spin_boost,
)
from app.animation_rate import set_high_refresh_enabled
from app.bookmarks import empty_string_bookmarks
from app.config import (
    APP_NAME,
    CACHE_DIR,
    CONFIG_DIR,
    DEFAULT_DOWNLOAD_DIR,
    TRACK_CACHE_DIR,
    Settings,
    trim_cover_cache,
    trim_track_cache,
)
from app.covers import CoverLoader, CoverView
from app.disk_music import AUDIO_SUFFIXES
from app.downloads import MODE_FLAT
from app.likes import (
    LikesAlbum,
    LikesArtist,
    LikesGroups,
    build_likes_groups,
)
from app.player import Player, create_player
from app.service import (
    WAVE_STATION,
    MusicService,
    Track,
    format_duration,
    track_artists,
    track_meta,
    track_title,
)
from app.tray_hook import TrayWheelHook, monitor_physical_rects
from app.ui.auth import AuthPage
from app.ui.disk_page import DiskPage
from app.ui.login import WebLoginPage
from app.ui.radio_page import TILE_MAX, RadioPage
from app.ui.theme import (
    apply_theme,
    apply_title_bar,
    current_theme,
    restyle,
)
from app.ui.tray_mini import TrayMiniPlayer
from app.ui.widgets import (
    LAZY_TILE_MAX,
    LAZY_TILE_MIN,
    LAZY_TILE_TARGET,
    ElidedLabel,
    EmptyState,
    LazyTileGrid,
    LocalSearchBar,
    PlayingBars,
    RoundButton,
    RoundedScrollBar,
    RowActionButton,
    RowPlayGlyph,
    ScreenFreeze,
    SeekSlider,
    SmoothWheelScroller,
    TitleTooltip,
    TrackList,
    add_tile_size_submenu,
    confirm_action,
    cover_url,
    make_icon_button,
    make_popup_menu,
    resolved_tile_metrics,
    text_button,
)
from app.ui.widgets import cover_url as track_cover_url
from app.workers import run_task, shutdown_tasks

logger = logging.getLogger("kiroshi")


def _sleep_computer() -> None:
    try:
        ctypes.windll.powrprof.SetSuspendState(0, 0, 0)
    except Exception:
        pass


def _shutdown_computer() -> None:
    try:
        subprocess.Popen(["shutdown", "/s", "/t", "0"])
    except Exception:
        pass


WM_HOTKEY = 0x0312
MOD_NOREPEAT = 0x4000
VK_MEDIA_NEXT_TRACK = 0xB0
VK_MEDIA_PREV_TRACK = 0xB1
VK_MEDIA_STOP = 0xB2
VK_MEDIA_PLAY_PAUSE = 0xB3

MEDIA_HOTKEYS = {
    0x9011: (VK_MEDIA_PLAY_PAUSE, "play/pause"),
    0x9012: (VK_MEDIA_NEXT_TRACK, "next"),
    0x9013: (VK_MEDIA_PREV_TRACK, "previous"),
    0x9014: (VK_MEDIA_STOP, "stop"),
}


@lru_cache(maxsize=16384)
def _normalized_local_path_cached(value: str) -> str:
    try:
        return os.path.normcase(str(Path(value).resolve()))
    except OSError:
        return os.path.normcase(value)


def _plural(count: int, one: str, few: str, many: str) -> str:
    count = abs(count)
    if count % 10 == 1 and count % 100 != 11:
        return one
    if 2 <= count % 10 <= 4 and not 12 <= count % 100 <= 14:
        return few
    return many


class LikesListProxy(QObject):
    """Единая точка для списков «Звёзд»: основной и треков альбома.

    Главное окно обращается к ``likes_page.list`` и не должно думать,
    какой именно список сейчас виден. Прокси повторяет нужные методы
    ``TrackList`` и передаёт состояние всем спискам сразу.
    """

    playRequested = Signal(object)
    likeRequested = Signal(object, bool)
    bookmarkRequested = Signal(object, bool)
    downloadRequested = Signal(object, object)
    loadMoreRequested = Signal()

    def __init__(self, page: TrackPage) -> None:
        super().__init__(page)
        self._page = page
        self._root = page.root_list
        self._group: TrackList | None = None
        self._cover: TrackCoverPage | None = None
        self._bookmarks: LikesBookmarksView | None = None
        self._liked_callback = None
        self._downloaded_ids: set[int] = set()
        self._bookmarked_ids: set[int] = set()
        self._loading_ids: set[int] = set()
        self._downloading: dict[int, int | None] = {}
        self._current_id: int | None = None
        self._playing = False
        self._likes_enabled = True
        self._likes_visible = True
        self._bind(self._root, load_more=True)

    def _bind(self, listing: TrackList, load_more: bool = False) -> None:
        listing.playRequested.connect(self.playRequested.emit)
        listing.likeRequested.connect(self.likeRequested.emit)
        listing.bookmarkRequested.connect(self.bookmarkRequested.emit)
        listing.downloadRequested.connect(self.downloadRequested.emit)
        if load_more:
            listing.loadMoreRequested.connect(self.loadMoreRequested.emit)

    def set_group(self, listing: TrackList) -> None:
        if self._group is listing:
            return
        self._group = listing
        self._bind(listing)
        self.apply_state(listing)

    def set_cover(self, page: TrackCoverPage) -> None:
        self._cover = page
        self._apply_cover_state()
        page.set_current(self._current_id)
        page.set_playing(self._playing)

    def set_bookmarks(self, page: LikesBookmarksView) -> None:
        self._bookmarks = page
        self._apply_bookmarks_state()

    def _apply_bookmarks_state(self) -> None:
        page = self._bookmarks
        if page is None:
            return
        page.set_liked_callback(self._liked_callback)
        page.set_bookmarked_tracks(self._bookmarked_ids)
        page.set_downloaded_ids(self._downloaded_ids)
        page.set_likes_enabled(self._likes_enabled)
        page.set_likes_visible(self._likes_visible)
        page.set_current(self._current_id)
        page.set_playing(self._playing)

    def _apply_cover_state(self) -> None:
        cover = self._cover
        if cover is None:
            return
        cover.set_bookmarked_ids(self._bookmarked_ids)
        cover.set_liked_callback(self._liked_callback)
        cover.set_downloaded_ids(self._downloaded_ids)
        cover.set_likes_enabled(self._likes_enabled)
        cover.set_likes_visible(self._likes_visible)

    def _lists(self) -> tuple[TrackList, ...]:
        if self._group is None:
            return (self._root,)
        return (self._root, self._group)

    @property
    def liked_callback(self):
        return self._liked_callback

    @property
    def current_id(self) -> int | None:
        return self._current_id

    @property
    def tracks(self) -> list[Track]:
        return self._root.tracks

    @property
    def visible_tracks(self) -> list[Track]:
        if self._page.uses_group:
            return self._page.group_list.tracks
        return self._root.tracks

    def apply_state(self, listing: TrackList) -> None:
        listing.set_likes_enabled(self._likes_enabled)
        listing.set_likes_visible(self._likes_visible)
        listing.set_downloaded_ids(self._downloaded_ids)
        listing.set_bookmarked_ids(self._bookmarked_ids)
        listing.set_playing(self._current_id)
        listing.set_play_state(self._playing)
        for track_id in self._loading_ids:
            listing.set_loading(track_id, True)
        for track_id, progress in self._downloading.items():
            listing.set_downloading(track_id, True, progress)

    def set_tracks(self, tracks, liked) -> None:
        self._liked_callback = liked
        if self._cover is not None:
            self._cover.set_liked_callback(liked)
        if self._bookmarks is not None:
            self._bookmarks.set_liked_callback(liked)
        self._root.set_tracks(tracks, liked)
        self._page.on_root_reset()

    def append_tracks(self, tracks, liked) -> None:
        self._liked_callback = liked
        if self._cover is not None:
            self._cover.set_liked_callback(liked)
        if self._bookmarks is not None:
            self._bookmarks.set_liked_callback(liked)
        self._root.append_tracks(tracks, liked)
        self._page.on_root_changed()

    def prepend_track(self, track, liked) -> None:
        self._liked_callback = liked
        if self._cover is not None:
            self._cover.set_liked_callback(liked)
        if self._bookmarks is not None:
            self._bookmarks.set_liked_callback(liked)
        self._root.prepend_track(track, liked)
        self._page.on_root_changed()

    def remove_track(self, track_id: int) -> None:
        track_id = int(track_id)
        self._root.remove_track(track_id)
        if self._group is not None:
            self._group.remove_track(track_id)
        self._page.on_root_changed()

    def clear_tracks(self) -> None:
        for listing in self._lists():
            listing.clear_tracks()
        self._liked_callback = None
        self._page.on_root_reset()

    def refresh_covers(self, tracks) -> None:
        for listing in self._lists():
            listing.refresh_covers(tracks)

    def set_liked(self, track_id: int, liked: bool) -> None:
        for listing in self._lists():
            listing.set_liked(track_id, liked)
        if self._cover is not None:
            self._cover.set_liked(track_id, liked)
        if self._bookmarks is not None:
            self._bookmarks.set_liked(track_id, liked)

    def set_likes_enabled(self, enabled: bool) -> None:
        self._likes_enabled = bool(enabled)
        for listing in self._lists():
            listing.set_likes_enabled(self._likes_enabled)
        if self._cover is not None:
            self._cover.set_likes_enabled(self._likes_enabled)
        if self._bookmarks is not None:
            self._bookmarks.set_likes_enabled(self._likes_enabled)

    def set_likes_visible(self, visible: bool) -> None:
        self._likes_visible = bool(visible)
        for listing in self._lists():
            listing.set_likes_visible(self._likes_visible)
        if self._cover is not None:
            self._cover.set_likes_visible(self._likes_visible)
        if self._bookmarks is not None:
            self._bookmarks.set_likes_visible(self._likes_visible)

    def set_playing(self, track_id: int | None) -> None:
        self._current_id = None if track_id is None else int(track_id)
        for listing in self._lists():
            listing.set_playing(self._current_id)
        if hasattr(self._page, "cover_page"):
            self._page.cover_page.set_current(self._current_id)
        if self._bookmarks is not None:
            self._bookmarks.set_current(self._current_id)
        self._page.set_playback(self._current_id, self._playing)

    def set_play_state(self, playing: bool) -> None:
        self._playing = bool(playing)
        for listing in self._lists():
            listing.set_play_state(self._playing)
        if hasattr(self._page, "cover_page"):
            self._page.cover_page.set_playing(self._playing)
        if self._bookmarks is not None:
            self._bookmarks.set_playing(self._playing)
        self._page.set_playback(self._current_id, self._playing)

    def set_loading(self, track_id: int | None, loading: bool) -> None:
        if track_id is None:
            return
        track_id = int(track_id)
        if loading:
            self._loading_ids.add(track_id)
        else:
            self._loading_ids.discard(track_id)
        for listing in self._lists():
            listing.set_loading(track_id, loading)

    def is_loading(self, track_id: int) -> bool:
        return int(track_id) in self._loading_ids

    def set_downloading(
        self,
        track_id: int,
        downloading: bool,
        progress: int | None = None,
    ) -> None:
        track_id = int(track_id)
        if downloading:
            self._downloading[track_id] = progress
        else:
            self._downloading.pop(track_id, None)
        for listing in self._lists():
            listing.set_downloading(track_id, downloading, progress)
        if self._cover is not None:
            self._cover.set_downloading(track_id, downloading)
        if self._bookmarks is not None:
            self._bookmarks.set_downloading(track_id, downloading)

    def set_download_progress(self, track_id: int, percent: int) -> None:
        track_id = int(track_id)
        self._downloading[track_id] = int(percent)
        for listing in self._lists():
            listing.set_download_progress(track_id, percent)

    def mark_downloaded(self, track_id: int) -> None:
        track_id = int(track_id)
        self._downloaded_ids.add(track_id)
        self._downloading.pop(track_id, None)
        for listing in self._lists():
            listing.mark_downloaded(track_id)
        if self._cover is not None:
            self._cover.mark_downloaded(track_id)
        if self._bookmarks is not None:
            self._bookmarks.mark_downloaded(track_id)

    def set_downloaded_ids(self, ids) -> None:
        self._downloaded_ids = {int(value) for value in (ids or [])}
        for track_id in self._downloaded_ids:
            self._downloading.pop(track_id, None)
        for listing in self._lists():
            listing.set_downloaded_ids(self._downloaded_ids)
        if self._cover is not None:
            self._cover.set_downloaded_ids(self._downloaded_ids)
        if self._bookmarks is not None:
            self._bookmarks.set_downloaded_ids(self._downloaded_ids)

    def is_downloaded(self, track_id: int) -> bool:
        return int(track_id) in self._downloaded_ids

    def set_bookmarked_ids(self, ids) -> None:
        self._bookmarked_ids = {int(value) for value in (ids or [])}
        for listing in self._lists():
            listing.set_bookmarked_ids(self._bookmarked_ids)
        if self._cover is not None:
            self._cover.set_bookmarked_ids(self._bookmarked_ids)
        if self._bookmarks is not None:
            self._bookmarks.set_bookmarked_tracks(self._bookmarked_ids)

    def set_bookmarked(self, track_id: int, bookmarked: bool) -> None:
        track_id = int(track_id)
        if bookmarked:
            self._bookmarked_ids.add(track_id)
        else:
            self._bookmarked_ids.discard(track_id)
        for listing in self._lists():
            listing.set_bookmarked(track_id, bookmarked)
        if self._cover is not None:
            self._cover.set_bookmarked(track_id, bookmarked)
        if self._bookmarks is not None:
            self._bookmarks.set_bookmarked_track(track_id, bookmarked)

    def reset_download(self, track_id: int) -> None:
        track_id = int(track_id)
        self._downloading.pop(track_id, None)
        for listing in self._lists():
            listing.reset_download(track_id)
        if self._cover is not None:
            self._cover.reset_download(track_id)
        if self._bookmarks is not None:
            self._bookmarks.reset_download(track_id)

    @property
    def bookmarked_ids(self) -> set[int]:
        return set(self._bookmarked_ids)

    def scroll_to_track(
        self, track_id: int, animated: bool = True
    ) -> None:
        self._root.scroll_to_track(track_id, animated=animated)
        if self._group is not None:
            self._group.scroll_to_track(
                track_id, animated=animated
            )

    def row_for(self, track_id: int):
        if self._group is not None and self._group.contains(track_id):
            return self._group.row_for(track_id)
        return self._root.row_for(track_id)

    def contains(self, track_id: int) -> bool:
        return self._root.contains(track_id) or (
            self._group is not None and self._group.contains(track_id)
        )

    def index_of(self, track_id: int) -> int:
        return self._root.index_of(track_id)


class TrackCoverCard(QWidget):
    """Плитка трека с обложкой и кнопкой play/pause."""

    playRequested = Signal(object)
    bookmarkToggled = Signal(object, bool)
    likeToggled = Signal(object, bool)
    downloadRequested = Signal(object)

    def __init__(
        self,
        loader: CoverLoader,
        track: Track,
        bookmarked: bool = False,
        liked: bool = False,
        downloaded: bool = False,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.track = track
        self._bookmarked = bool(bookmarked)
        self._liked = bool(liked)
        self._downloaded = bool(downloaded)
        self._downloading = False
        self._likes_enabled = True
        self._likes_visible = True
        self._current = False
        self._playing = False
        self._animated_covers = False
        self._width = 170
        self.setObjectName("trackCoverCard")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFixedWidth(self._width)
        self.setFixedHeight(self._width + 74)
        self.setSizePolicy(
            QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed
        )

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)

        self.cover_holder = QWidget(self)
        self.cover_holder.setAttribute(
            Qt.WidgetAttribute.WA_TransparentForMouseEvents, True
        )
        self.cover_holder.setFixedSize(self._width, self._width)
        self.cover = CoverView(
            loader, self._cover_side(False), 14, self.cover_holder
        )
        self.cover.setAttribute(
            Qt.WidgetAttribute.WA_TransparentForMouseEvents, True
        )
        self.play_glyph = RowPlayGlyph(self.cover)
        self.bookmark_button = RowActionButton(
            "bookmark", 30, self, cover=True
        )
        self.bookmark_button.set_on(self._bookmarked)
        self.bookmark_button.setToolTip(
            "Убрать из закладок" if self._bookmarked else "В закладки"
        )
        self.bookmark_button.clicked.connect(self._on_bookmark)
        self.like_button = RowActionButton("heart", 30, self, cover=True)
        self.like_button.set_on(self._liked)
        self.like_button.setToolTip(
            "Убрать из «Звёзд»" if self._liked else "В «Звёзды»"
        )
        self.like_button.clicked.connect(self._on_like)
        self.download_button = RowActionButton(
            "download", 30, self, cover=True
        )
        self.download_button.set_on(self._downloaded)
        self.download_button.clicked.connect(
            lambda *_: self.downloadRequested.emit(self.track)
        )
        self._refresh_download_state()
        self._place_cover(False)
        self.cover.set_url(cover_url(track, "200x200"), "200x200")
        layout.addWidget(
            self.cover_holder, 0, Qt.AlignmentFlag.AlignHCenter
        )

        text = QWidget(self)
        text.setAttribute(
            Qt.WidgetAttribute.WA_TransparentForMouseEvents, True
        )
        text_layout = QVBoxLayout(text)
        text_layout.setContentsMargins(10, 10, 10, 6)
        text_layout.setSpacing(6)
        self.title_label = QLabel(track_title(track), text)
        self.title_label.setObjectName("albumCardTitle")
        self.title_label.setWordWrap(True)
        self.title_label.setAttribute(
            Qt.WidgetAttribute.WA_TransparentForMouseEvents, True
        )
        self.meta_label = QLabel(track_artists(track), text)
        self.meta_label.setObjectName("albumCardMeta")
        self.meta_label.setAttribute(
            Qt.WidgetAttribute.WA_TransparentForMouseEvents, True
        )
        text_layout.addWidget(self.title_label)
        text_layout.addWidget(self.meta_label)
        layout.addWidget(text)
        TitleTooltip(
            self,
            text,
            self.title_label,
            track_title(track),
            lambda: self.playRequested.emit(self.track),
        )
        self._sync_play_glyph()

    def _cover_side(self, hover: bool = False) -> int:
        # Обложка не меняет размер при наведении: выделяется плитка,
        # а рамка вокруг обложки остаётся одинаковой.
        return max(64, self._width - 20)

    def set_tile_width(self, width: int) -> None:
        width = max(120, min(TILE_MAX, int(width)))
        if width == self._width:
            return
        self._width = width
        self.setFixedWidth(width)
        self.setFixedHeight(width + 74)
        self.cover_holder.setFixedSize(width, width)
        self._place_cover(False)

    def _place_cover(self, hover: bool) -> None:
        side = self._cover_side(hover)
        offset = (self._width - side) // 2
        self.cover.setFixedSize(side, side)
        self.cover.move(offset, offset)
        self.play_glyph.move(
            (side - self.play_glyph.width()) // 2,
            (side - self.play_glyph.height()) // 2,
        )
        self.play_glyph.raise_()
        pad = 6
        self.download_button.move(offset + pad, offset + pad)
        self.bookmark_button.move(
            offset + side - self.bookmark_button.width() - pad,
            offset + pad,
        )
        self.like_button.move(
            offset + (side - self.like_button.width()) // 2,
            offset + pad,
        )
        for button in (
            self.bookmark_button,
            self.like_button,
            self.download_button,
        ):
            button.raise_()

    def set_animated(self, animated: bool) -> None:
        animated = bool(animated)
        self._animated_covers = animated
        self.cover.set_animated_mode("disc" if animated else None)
        self._sync_play_glyph()

    def _sync_play_glyph(self) -> None:
        self.cover.set_spinning(self._current and self._playing)
        if self._current or self.underMouse():
            self.play_glyph.set_playing(self._playing)
            self.play_glyph.show()
            self.play_glyph.raise_()
        else:
            self.play_glyph.hide()

    def enterEvent(self, event) -> None:  # noqa: N802, ANN001
        self._place_cover(True)
        self._sync_play_glyph()
        super().enterEvent(event)

    def leaveEvent(self, event) -> None:  # noqa: N802, ANN001
        self._place_cover(False)
        self._sync_play_glyph()
        super().leaveEvent(event)

    def set_current(self, current: bool) -> None:
        current = bool(current)
        if self._current == current:
            return
        self._current = current
        value = "true" if current else "false"
        self.setProperty("current", value)
        self.title_label.setProperty("current", value)
        restyle(self)
        restyle(self.title_label)
        self._sync_play_glyph()

    def set_playing(self, playing: bool) -> None:
        self._playing = bool(playing)
        self._sync_play_glyph()

    def set_bookmarked(self, bookmarked: bool) -> None:
        self._bookmarked = bool(bookmarked)
        self.bookmark_button.set_on(self._bookmarked)
        self.bookmark_button.setToolTip(
            "Убрать из закладок" if self._bookmarked else "В закладки"
        )

    def set_liked(self, liked: bool) -> None:
        self._liked = bool(liked)
        self.like_button.set_on(self._liked)
        self.like_button.setToolTip(
            "Убрать из «Звёзд»" if self._liked else "В «Звёзды»"
        )

    def set_likes_enabled(self, enabled: bool) -> None:
        self._likes_enabled = bool(enabled)
        self.like_button.setEnabled(self._likes_enabled)
        self.like_button.setCursor(
            Qt.CursorShape.PointingHandCursor
            if self._likes_enabled
            else Qt.CursorShape.ArrowCursor
        )

    def set_likes_visible(self, visible: bool) -> None:
        self._likes_visible = bool(visible)
        self.like_button.setVisible(self._likes_visible)

    def set_downloaded(self, downloaded: bool) -> None:
        self._downloaded = bool(downloaded)
        if self._downloaded:
            self._downloading = False
        self._refresh_download_state()

    def mark_downloaded(self) -> None:
        self._downloaded = True
        self._downloading = False
        self._refresh_download_state()

    def set_downloading(self, downloading: bool) -> None:
        self._downloading = bool(downloading)
        self._refresh_download_state()

    def reset_download(self) -> None:
        self._downloading = False
        self._refresh_download_state()

    def _refresh_download_state(self) -> None:
        self.download_button.set_on(self._downloaded)
        enabled = not self._downloaded and not self._downloading
        self.download_button.setEnabled(enabled)
        self.download_button.setCursor(
            Qt.CursorShape.PointingHandCursor
            if enabled
            else Qt.CursorShape.ArrowCursor
        )
        if self._downloaded:
            text = "Уже скачано"
        elif self._downloading:
            text = "Скачивается…"
        else:
            text = "Скачать"
        self.download_button.setToolTip(text)

    def _on_bookmark(self) -> None:
        self._bookmarked = not self._bookmarked
        self.set_bookmarked(self._bookmarked)
        self.bookmarkToggled.emit(self.track, self._bookmarked)

    def _on_like(self) -> None:
        self._liked = not self._liked
        self.set_liked(self._liked)
        self.likeToggled.emit(self.track, self._liked)

    def mousePressEvent(self, event) -> None:  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton:
            point = event.position().toPoint()
            for button in (
                self.bookmark_button,
                self.like_button,
                self.download_button,
            ):
                if button.isVisible() and button.geometry().contains(point):
                    event.accept()
                    return
            event.accept()
            self.playRequested.emit(self.track)
            return
        super().mousePressEvent(event)


class TrackCoverPage(QWidget):
    """Сетка обложек треков для вида «Обложка»."""

    playRequested = Signal(object)
    bookmarkRequested = Signal(object, bool)
    likeRequested = Signal(object, bool)
    downloadRequested = Signal(object)

    def __init__(
        self, loader: CoverLoader, parent: QWidget | None = None
    ) -> None:
        super().__init__(parent)
        self._loader = loader
        self._tracks: list[Track] = []
        self._bookmarked_ids: set[int] = set()
        self._downloaded_ids: set[int] = set()
        self._downloading_ids: set[int] = set()
        self._liked_callback = None
        self._liked_override: dict[int, bool] = {}
        self._likes_enabled = True
        self._likes_visible = True
        self._visible_ids: set[int] | None = None
        self._signature: tuple | None = None
        self._current_id: int | None = None
        self._playing = False
        self._animated_covers = False

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        self.grid_view = LazyTileGrid(
            self,
            left_inset=0,
            right_inset=8,
            gap=14,
            scroll_name="albumsScroll",
            content_name="albumsScrollContent",
        )
        self.scroll = self.grid_view.scroll
        self.content = self.grid_view.content
        layout.addWidget(self.grid_view, 1)

    @property
    def animated_covers(self) -> bool:
        return self._animated_covers

    def set_animated_covers(self, animated: bool) -> None:
        animated = bool(animated)
        self._animated_covers = animated
        for card in self.grid_view.materialized_cards():
            card.set_animated(animated)

    @property
    def tracks(self) -> list[Track]:
        if self._visible_ids is None:
            return list(self._tracks)
        return [
            track
            for track in self._tracks
            if int(track.id) in self._visible_ids
        ]

    def scroll_to_track(
        self, track_id: int, animated: bool | None = True
    ) -> None:
        ids = [int(track.id) for track in self.tracks]
        try:
            index = ids.index(int(track_id))
        except ValueError:
            return
        self.grid_view.scroll_to_index(index, animated=animated)

    def set_tracks(
        self,
        tracks,
        bookmarked_ids: set[int],
        visible_ids: set[int] | None = None,
    ) -> None:
        data = list(tracks or [])
        signature = tuple(
            (int(track.id), track_title(track), track_artists(track))
            for track in data
        )
        new_visible = (
            None if visible_ids is None else set(visible_ids)
        )
        rebuilt = signature != self._signature
        visible_changed = new_visible != self._visible_ids
        self._tracks = data
        self._signature = signature
        self._bookmarked_ids = {
            int(value) for value in (bookmarked_ids or [])
        }
        self._visible_ids = new_visible
        if rebuilt or visible_changed:
            self._refresh_items(reset_scroll=rebuilt)
            return
        self._sync_bookmarks()
        self._sync_likes()
        self._sync_downloads()

    def set_bookmarked_ids(self, ids) -> None:
        self._bookmarked_ids = {
            int(value) for value in (ids or [])
        }
        self._sync_bookmarks()

    def set_bookmarked(self, track_id: int, bookmarked: bool) -> None:
        track_id = int(track_id)
        if bookmarked:
            self._bookmarked_ids.add(track_id)
        else:
            self._bookmarked_ids.discard(track_id)
        card = self._card_for(track_id)
        if card is not None:
            card.set_bookmarked(bookmarked)

    def set_liked_callback(self, liked) -> None:
        self._liked_callback = liked
        self._liked_override.clear()
        self._sync_likes()

    def set_liked(self, track_id: int, liked: bool) -> None:
        track_id = int(track_id)
        self._liked_override[track_id] = bool(liked)
        card = self._card_for(track_id)
        if card is not None:
            card.set_liked(liked)

    def set_likes_enabled(self, enabled: bool) -> None:
        self._likes_enabled = bool(enabled)
        for card in self.grid_view.materialized_cards():
            card.set_likes_enabled(self._likes_enabled)

    def set_likes_visible(self, visible: bool) -> None:
        self._likes_visible = bool(visible)
        for card in self.grid_view.materialized_cards():
            card.set_likes_visible(self._likes_visible)

    def set_downloaded_ids(self, ids) -> None:
        self._downloaded_ids = {int(value) for value in (ids or [])}
        for track_id in self._downloaded_ids:
            self._downloading_ids.discard(track_id)
        self._sync_downloads()

    def set_downloading(self, track_id: int, downloading: bool) -> None:
        track_id = int(track_id)
        if downloading:
            self._downloading_ids.add(track_id)
        else:
            self._downloading_ids.discard(track_id)
        card = self._card_for(track_id)
        if card is not None:
            card.set_downloading(downloading)

    def mark_downloaded(self, track_id: int) -> None:
        track_id = int(track_id)
        self._downloaded_ids.add(track_id)
        self._downloading_ids.discard(track_id)
        card = self._card_for(track_id)
        if card is not None:
            card.mark_downloaded()

    def reset_download(self, track_id: int) -> None:
        track_id = int(track_id)
        self._downloading_ids.discard(track_id)
        card = self._card_for(track_id)
        if card is not None:
            card.reset_download()

    def _card_for(self, track_id: int) -> TrackCoverCard | None:
        track_id = int(track_id)
        for card in self.grid_view.materialized_cards():
            if int(card.track.id) == track_id:
                return card
        return None

    def _is_liked(self, track_id: int) -> bool:
        track_id = int(track_id)
        if track_id in self._liked_override:
            return self._liked_override[track_id]
        if self._liked_callback is None:
            return False
        try:
            return bool(self._liked_callback(track_id))
        except Exception:  # noqa: BLE001
            return False

    def _sync_bookmarks(self) -> None:
        items = self.tracks
        for index, card in self.grid_view.cards.items():
            if index < len(items):
                card.set_bookmarked(
                    int(items[index].id) in self._bookmarked_ids
                )

    def _sync_likes(self) -> None:
        items = self.tracks
        for index, card in self.grid_view.cards.items():
            if index < len(items):
                card.set_liked(self._is_liked(items[index].id))

    def _sync_downloads(self) -> None:
        items = self.tracks
        for index, card in self.grid_view.cards.items():
            if index < len(items):
                track_id = int(items[index].id)
                card.set_downloading(track_id in self._downloading_ids)
                card.set_downloaded(track_id in self._downloaded_ids)

    def _refresh_items(self, *, reset_scroll: bool) -> None:
        self.grid_view.set_items(
            self.tracks,
            self._make_card,
            reset_scroll=reset_scroll,
        )

    def _make_card(self, track: Track, parent: QWidget) -> TrackCoverCard:
        track_id = int(track.id)
        card = TrackCoverCard(
            self._loader,
            track,
            bookmarked=track_id in self._bookmarked_ids,
            liked=self._is_liked(track_id),
            downloaded=track_id in self._downloaded_ids,
            parent=parent,
        )
        card.playRequested.connect(self.playRequested.emit)
        card.bookmarkToggled.connect(self.bookmarkRequested.emit)
        card.likeToggled.connect(self.likeRequested.emit)
        card.downloadRequested.connect(self.downloadRequested.emit)
        card.set_animated(self._animated_covers)
        card.set_likes_enabled(self._likes_enabled)
        card.set_likes_visible(self._likes_visible)
        card.set_downloading(track_id in self._downloading_ids)
        card.set_current(track_id == self._current_id)
        card.set_playing(track_id == self._current_id and self._playing)
        return card

    def set_filter(self, visible_ids: set[int] | None) -> None:
        new_visible = (
            None if visible_ids is None else set(visible_ids)
        )
        if new_visible == self._visible_ids:
            return
        self._visible_ids = new_visible
        self._refresh_items(reset_scroll=False)

    def set_current(self, track_id: int | None) -> None:
        self._current_id = None if track_id is None else int(track_id)
        for card in self.grid_view.materialized_cards():
            card_id = int(card.track.id)
            card.set_current(card_id == self._current_id)
            card.set_playing(
                card_id == self._current_id and self._playing
            )

    def set_playing(self, playing: bool) -> None:
        self._playing = bool(playing)
        for card in self.grid_view.materialized_cards():
            card.set_playing(
                int(card.track.id) == self._current_id
                and self._playing
            )


class LikesCard(QWidget):
    """Плитка альбома или исполнителя в «Звёздах»."""

    clicked = Signal()
    bookmarkToggled = Signal(bool)

    def __init__(
        self,
        loader: CoverLoader,
        title: str,
        subtitle: str,
        cover_url: str,
        bookmarked: bool = False,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._bookmarked = bool(bookmarked)
        self._contains_current = False
        self._playing = False
        self._animated_covers = False
        self.setObjectName("albumCard")
        self.setProperty("active", "false")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self._width = 170
        self.setFixedWidth(self._width)
        self.setFixedHeight(self._width + 74)
        self.setSizePolicy(
            QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed
        )

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)

        self.cover_holder = QWidget(self)
        self.cover_holder.setAttribute(
            Qt.WidgetAttribute.WA_TransparentForMouseEvents, True
        )
        self.cover_holder.setFixedSize(self._width, self._width)
        self.cover = CoverView(
            loader, self._cover_side(False), 14, self.cover_holder
        )
        self.cover.setAttribute(
            Qt.WidgetAttribute.WA_TransparentForMouseEvents, True
        )
        self.bookmark_button = RowActionButton(
            "bookmark", 30, self, cover=True
        )
        self.bookmark_button.set_on(self._bookmarked)
        self.bookmark_button.setToolTip(
            "Убрать из закладок" if self._bookmarked else "В закладки"
        )
        self.bookmark_button.clicked.connect(self._on_bookmark)
        self.play_bars = PlayingBars(self.cover)
        self._place_cover(False)
        self.cover.set_url(cover_url, "200x200")
        layout.addWidget(
            self.cover_holder, 0, Qt.AlignmentFlag.AlignHCenter
        )

        text = QWidget(self)
        text.setAttribute(
            Qt.WidgetAttribute.WA_TransparentForMouseEvents, True
        )
        text_layout = QVBoxLayout(text)
        text_layout.setContentsMargins(10, 10, 10, 6)
        text_layout.setSpacing(6)
        self.title_label = QLabel(title or "Без названия", text)
        self.title_label.setObjectName("albumCardTitle")
        self.title_label.setWordWrap(True)
        self.title_label.setAttribute(
            Qt.WidgetAttribute.WA_TransparentForMouseEvents, True
        )
        self.meta_label = QLabel(subtitle, text)
        self.meta_label.setObjectName("albumCardMeta")
        self.meta_label.setAttribute(
            Qt.WidgetAttribute.WA_TransparentForMouseEvents, True
        )
        text_layout.addWidget(self.title_label)
        text_layout.addWidget(self.meta_label)
        layout.addWidget(text)
        TitleTooltip(
            self,
            text,
            self.title_label,
            title or "Без названия",
            lambda: self.clicked.emit(),
        )

    def _cover_side(self, hover: bool = False) -> int:
        # Обложка не меняет размер при наведении: выделяется плитка,
        # а рамка вокруг обложки остаётся одинаковой.
        return max(64, self._width - 20)

    def set_tile_width(self, width: int) -> None:
        width = max(120, min(TILE_MAX, int(width)))
        if width == self._width:
            return
        self._width = width
        self.setFixedWidth(width)
        self.setFixedHeight(width + 74)
        self.cover_holder.setFixedSize(width, width)
        self._place_cover(False)

    def _place_cover(self, hover: bool) -> None:
        side = self._cover_side(hover)
        offset = (self._width - side) // 2
        self.cover.setFixedSize(side, side)
        self.cover.move(offset, offset)
        self.play_bars.move(
            (side - self.play_bars.width()) // 2,
            (side - self.play_bars.height()) // 2,
        )
        self.play_bars.raise_()
        self._place_bookmark()

    def set_animated(self, animated: bool) -> None:
        self._animated_covers = bool(animated)
        self.cover.set_animated_mode(
            "case" if self._animated_covers else None
        )
        active = self._contains_current and self._playing
        self.cover.set_spinning(active)
        # В анимированном виде играющий диск/бокс сам показывает
        # вращение, кружок эквалайзера поверх него не нужен.
        self.play_bars.set_active(active and not self._animated_covers)

    def set_playback(self, contains_current: bool, playing: bool) -> None:
        self._contains_current = bool(contains_current)
        self._playing = bool(playing)
        value = "true" if self._contains_current else "false"
        if self.property("active") != value:
            self.setProperty("active", value)
            restyle(self)
        active = self._contains_current and self._playing
        self.play_bars.set_active(active and not self._animated_covers)
        self.cover.set_spinning(active)

    def _place_bookmark(self) -> None:
        side = self._cover_side(self.underMouse())
        offset = (self._width - side) // 2
        self.bookmark_button.move(
            offset + side - self.bookmark_button.width() - 6,
            offset + 6,
        )
        self.bookmark_button.raise_()

    def _on_bookmark(self) -> None:
        self._bookmarked = not self._bookmarked
        self.bookmark_button.set_on(self._bookmarked)
        self.bookmark_button.setToolTip(
            "Убрать из закладок" if self._bookmarked else "В закладки"
        )
        self.bookmarkToggled.emit(self._bookmarked)

    def set_bookmarked(self, bookmarked: bool) -> None:
        self._bookmarked = bool(bookmarked)
        self.bookmark_button.set_on(self._bookmarked)
        self.bookmark_button.setToolTip(
            "Убрать из закладок" if self._bookmarked else "В закладки"
        )

    def enterEvent(self, event) -> None:  # noqa: N802, ANN001
        self._place_cover(True)
        super().enterEvent(event)

    def leaveEvent(self, event) -> None:  # noqa: N802, ANN001
        self._place_cover(False)
        super().leaveEvent(event)

    def mousePressEvent(self, event) -> None:  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton:
            if self.bookmark_button.geometry().contains(
                event.position().toPoint()
            ):
                event.accept()
                return
            event.accept()
            self.clicked.emit()
            return
        super().mousePressEvent(event)


class LikesGridPage(QWidget):
    """Сетка плиток альбомов или исполнителей внутри «Звёзд»."""

    backRequested = Signal()
    albumRequested = Signal(str)
    artistRequested = Signal(str)
    albumBookmarkRequested = Signal(str, bool)
    artistBookmarkRequested = Signal(str, bool)

    def __init__(
        self, loader: CoverLoader, parent: QWidget | None = None
    ) -> None:
        super().__init__(parent)
        self._loader = loader
        self._items: list = []
        self._mode = "albums"
        self._bookmarked_keys: set[str] = set()
        self._visible_keys: set[str] | None = None
        self._signature: tuple | None = None
        self._playback_id: int | None = None
        self._playback_playing = False
        self._animated_covers = False
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(14)

        header = QWidget(self)
        header_layout = QHBoxLayout(header)
        # Заголовок и обложки начинаются от одной левой грани — так же,
        # как в «Поиске»: без дополнительного отступа внутри контента.
        self._left_inset = 0
        header_layout.setContentsMargins(
            self._left_inset, 0, 0, 0
        )
        header_layout.setSpacing(10)
        self.back_button = make_icon_button(
            "‹", "Назад", "ghost", 26, header
        )
        font = self.back_button.font()
        font.setPixelSize(19)
        self.back_button.setFont(font)
        self.back_button.clicked.connect(self.backRequested.emit)
        self.back_button.hide()
        header_layout.addWidget(
            self.back_button, 0, Qt.AlignmentFlag.AlignVCenter
        )
        titles = QVBoxLayout()
        titles.setContentsMargins(0, 0, 0, 0)
        titles.setSpacing(2)
        self.title_label = QLabel("", header)
        self.title_label.setObjectName("albumsTitle")
        self.subtitle_label = QLabel("", header)
        self.subtitle_label.setObjectName("albumArtist")
        titles.addWidget(self.title_label)
        titles.addWidget(self.subtitle_label)
        header_layout.addLayout(titles, 1)
        layout.addWidget(header)

        self.grid_view = LazyTileGrid(
            self,
            left_inset=self._left_inset,
            right_inset=8,
            gap=14,
            scroll_name="albumsScroll",
            content_name="albumsScrollContent",
        )
        self.scroll = self.grid_view.scroll
        self.content = self.grid_view.content
        layout.addWidget(self.grid_view, 1)

    @property
    def animated_covers(self) -> bool:
        return self._animated_covers

    def set_animated_covers(self, animated: bool) -> None:
        animated = bool(animated)
        self._animated_covers = animated
        for card in self.grid_view.materialized_cards():
            card.set_animated(animated)

    def set_items(
        self,
        albums: list[LikesAlbum],
        title: str,
        subtitle: str,
        *,
        show_back: bool,
        bookmarked_keys: set[str] | None = None,
        visible_keys: set[str] | None = None,
    ) -> None:
        bookmarked = bookmarked_keys or set()
        signature = (
            "albums",
            tuple(
                (
                    album.key,
                    album.title,
                    album.year,
                    album.track_count,
                    album.cover_url,
                )
                for album in albums
            ),
        )
        self._mode = "albums"
        self._items = list(albums)
        self._bookmarked_keys = set(bookmarked)
        self.title_label.setText(title)
        self.subtitle_label.setText(subtitle)
        self.back_button.setVisible(show_back)
        if signature == self._signature and self.grid_view.count:
            self.set_filter(visible_keys)
            self.sync_bookmarks(self._bookmarked_keys)
            return
        self._signature = signature
        self._visible_keys = (
            None if visible_keys is None else set(visible_keys)
        )
        self._refresh_items(reset_scroll=True)

    def set_artists(
        self,
        artists: list[LikesArtist],
        title: str,
        subtitle: str,
        *,
        show_back: bool,
        bookmarked_keys: set[str] | None = None,
        visible_keys: set[str] | None = None,
    ) -> None:
        bookmarked = bookmarked_keys or set()
        signature = (
            "artists",
            tuple(
                (
                    artist.key,
                    artist.name,
                    artist.album_count,
                    artist.track_count,
                    artist.cover_url,
                )
                for artist in artists
            ),
        )
        self._mode = "artists"
        self._items = list(artists)
        self._bookmarked_keys = set(bookmarked)
        self.title_label.setText(title)
        self.subtitle_label.setText(subtitle)
        self.back_button.setVisible(show_back)
        if signature == self._signature and self.grid_view.count:
            self.set_filter(visible_keys)
            self.sync_bookmarks(self._bookmarked_keys)
            return
        self._signature = signature
        self._visible_keys = (
            None if visible_keys is None else set(visible_keys)
        )
        self._refresh_items(reset_scroll=True)

    @staticmethod
    def _album_meta(album: LikesAlbum) -> str:
        parts: list[str] = []
        if album.year > 0:
            parts.append(str(album.year))
        count = album.track_count
        if count > 0:
            parts.append(
                f"{count} {_plural(count, 'трек', 'трека', 'треков')}"
            )
        return " · ".join(parts)

    @staticmethod
    def _artist_meta(artist: LikesArtist) -> str:
        albums = artist.album_count
        tracks = artist.track_count
        parts: list[str] = []
        if albums > 0:
            parts.append(
                f"{albums} {_plural(albums, 'альбом', 'альбома', 'альбомов')}"
            )
        if tracks > 0:
            parts.append(
                f"{tracks} {_plural(tracks, 'трек', 'трека', 'треков')}"
            )
        return " · ".join(parts)

    def _filtered_items(self) -> list:
        if self._visible_keys is None:
            return list(self._items)
        return [
            item
            for item in self._items
            if item.key in self._visible_keys
        ]

    def _refresh_items(self, *, reset_scroll: bool) -> None:
        self.grid_view.set_items(
            self._filtered_items(),
            self._make_card,
            reset_scroll=reset_scroll,
        )

    def _make_card(self, item, parent: QWidget) -> LikesCard:
        if self._mode == "albums":
            album: LikesAlbum = item
            card = LikesCard(
                self._loader,
                album.title,
                self._album_meta(album),
                album.get_cover_url("200x200"),
                bookmarked=album.key in self._bookmarked_keys,
                parent=parent,
            )
            card.clicked.connect(
                lambda key=album.key: self.albumRequested.emit(key)
            )
            card.bookmarkToggled.connect(
                lambda checked, key=album.key: (
                    self.albumBookmarkRequested.emit(key, checked)
                )
            )
            card.set_animated(self._animated_covers)
            card.set_playback(
                self._contains_track(album), self._playback_playing
            )
            return card
        artist: LikesArtist = item
        card = LikesCard(
            self._loader,
            artist.name,
            self._artist_meta(artist),
            artist.get_cover_url("200x200"),
            bookmarked=artist.key in self._bookmarked_keys,
            parent=parent,
        )
        card.clicked.connect(
            lambda key=artist.key: self.artistRequested.emit(key)
        )
        card.bookmarkToggled.connect(
            lambda checked, key=artist.key: (
                self.artistBookmarkRequested.emit(key, checked)
            )
        )
        card.set_animated(self._animated_covers)
        card.set_playback(
            self._contains_track(artist), self._playback_playing
        )
        return card

    def set_playback(self, track_id: int | None, playing: bool) -> None:
        self._playback_id = None if track_id is None else int(track_id)
        self._playback_playing = bool(playing)
        items = self._filtered_items()
        for index, card in self.grid_view.cards.items():
            if index < len(items):
                card.set_playback(
                    self._contains_track(items[index]),
                    self._playback_playing,
                )

    def _contains_track(self, item) -> bool:  # noqa: ANN001
        if self._playback_id is None:
            return False
        return self._playback_id in {
            int(track_id) for track_id in (item.track_ids or [])
        }

    def sync_bookmarks(self, keys: set[str]) -> None:
        self._bookmarked_keys = set(keys)
        items = self._filtered_items()
        for index, card in self.grid_view.cards.items():
            if index < len(items):
                card.set_bookmarked(
                    items[index].key in self._bookmarked_keys
                )

    def scroll_to_key(self, key: str, animated: bool | None = True) -> None:
        """Прокручивает сетку к плитке альбома или исполнителя."""
        keys = [item.key for item in self._filtered_items()]
        try:
            index = keys.index(str(key))
        except ValueError:
            return
        self.grid_view.scroll_to_index(index, animated=animated)

    def set_filter(self, visible_keys: set[str] | None) -> None:
        new_keys = (
            None if visible_keys is None else set(visible_keys)
        )
        if new_keys == self._visible_keys:
            return
        self._visible_keys = new_keys
        self._refresh_items(reset_scroll=False)

    def visible_cards(self) -> list[LikesCard]:
        return list(self.grid_view.materialized_cards())

    def _clear_cards(self) -> None:
        self.grid_view.clear()


class LikesBookmarkSection(QWidget):
    """Одна категория закладок «Звёзд»: заголовок и плитки под ним."""

    def __init__(
        self,
        title: str,
        kind: str,
        entries: list,
        card_factory,  # noqa: ANN001
        parent: QWidget | None = None,
        target: int = LAZY_TILE_TARGET,
    ) -> None:
        super().__init__(parent)
        self.kind = kind
        self.entries = list(entries)
        self._card_factory = card_factory
        self._tiles: list[QWidget] = []
        self._columns = 0
        self._tile_width = 0
        self._tile_target = max(
            LAZY_TILE_MIN, min(LAZY_TILE_MAX, int(target))
        )
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(8)
        self.title_label = QLabel(title, self)
        self.title_label.setObjectName("bookmarksSection")
        layout.addWidget(self.title_label)
        self.grid = QWidget(self)
        self.grid_layout = QGridLayout(self.grid)
        self.grid_layout.setContentsMargins(0, 0, 0, 0)
        self.grid_layout.setSpacing(14)
        self.grid_layout.setAlignment(
            Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop
        )
        layout.addWidget(self.grid)
        for entry in self.entries:
            card = self._card_factory(kind, entry, self.grid)
            card.set_tile_width(self._tile_target)
            self._tiles.append(card)
        self._reflow()

    def _reflow(self) -> None:
        columns, tile_width = resolved_tile_metrics(
            self.width(), self._tile_target, gap=14
        )
        if columns == self._columns and tile_width == self._tile_width:
            return
        self._columns = columns
        self._tile_width = tile_width
        for card in self._tiles:
            self.grid_layout.removeWidget(card)
            card.set_tile_width(tile_width)
        for index, card in enumerate(self._tiles):
            self.grid_layout.addWidget(
                card, index // columns, index % columns
            )

    def set_tile_target(self, target: int) -> None:
        target = max(LAZY_TILE_MIN, min(LAZY_TILE_MAX, int(target)))
        if target == self._tile_target:
            return
        self._tile_target = target
        self._columns = 0
        self._reflow()

    def prepare_for_focus(self) -> None:
        self._reflow()
        layout = self.layout()
        if layout is not None:
            layout.activate()
        self.grid_layout.activate()

    def resizeEvent(self, event) -> None:  # noqa: N802, ANN001
        super().resizeEvent(event)
        self._reflow()

    def entry_key(self, entry) -> str:  # noqa: ANN001
        if self.kind == "tracks":
            return str(int(getattr(entry, "id", 0) or 0))
        return str(getattr(entry, "key", "") or "")


class LikesBookmarksView(QWidget):
    """Все закладки «Звёзд», сгруппированные по категориям."""

    playRequested = Signal(object)
    likeRequested = Signal(object, bool)
    downloadRequested = Signal(object)
    bookmarkTrackRequested = Signal(object, bool)
    bookmarkAlbumRequested = Signal(str, bool)
    bookmarkArtistRequested = Signal(str, bool)
    albumRequested = Signal(str)
    artistRequested = Signal(str)

    def __init__(
        self, loader: CoverLoader, parent: QWidget | None = None
    ) -> None:
        super().__init__(parent)
        self._loader = loader
        self._sections: list[LikesBookmarkSection] = []
        self._tile_target = LAZY_TILE_TARGET
        self._current_id: int | None = None
        self._playing = False
        self._bookmarked_tracks: set[int] = set()
        self._bookmarked_albums: set[str] = set()
        self._bookmarked_artists: set[str] = set()
        self._liked_callback = None
        self._liked_override: dict[int, bool] = {}
        self._downloaded_ids: set[int] = set()
        self._downloading_ids: set[int] = set()
        self._likes_enabled = True
        self._likes_visible = True
        self._track_cards: dict[int, TrackCoverCard] = {}
        self._album_cards: dict[str, LikesCard] = {}
        self._artist_cards: dict[str, LikesCard] = {}
        self._animated_covers = False
        self._content_token = 0

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        self.scroll = QScrollArea(self)
        self.scroll.setObjectName("diskScroll")
        self.scroll.setWidgetResizable(True)
        self.scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.scroll.setHorizontalScrollBarPolicy(
            Qt.ScrollBarPolicy.ScrollBarAlwaysOff
        )
        self.scroll.setVerticalScrollBarPolicy(
            Qt.ScrollBarPolicy.ScrollBarAlwaysOn
        )
        self.scroll.setVerticalScrollBar(RoundedScrollBar(self.scroll))
        self.content = QWidget(self.scroll)
        self.content.setObjectName("diskScrollContent")
        self.scroll.setAttribute(
            Qt.WidgetAttribute.WA_TranslucentBackground, False
        )
        viewport = self.scroll.viewport()
        viewport.setObjectName("diskViewport")
        viewport.setAutoFillBackground(True)
        viewport.setBackgroundRole(QPalette.ColorRole.Window)
        viewport.setAttribute(
            Qt.WidgetAttribute.WA_OpaquePaintEvent, True
        )
        self.content.setAttribute(
            Qt.WidgetAttribute.WA_TranslucentBackground, False
        )
        self.content.setAutoFillBackground(True)
        self.content.setBackgroundRole(QPalette.ColorRole.Window)
        self.scroll.setWidget(self.content)
        self._content_layout = QVBoxLayout(self.content)
        self._content_layout.setContentsMargins(0, 4, 8, 8)
        self._content_layout.setSpacing(18)
        self._content_layout.addStretch(1)
        self._wheel_scroller = SmoothWheelScroller(self.scroll, 96)
        layout.addWidget(self.scroll, 1)
        self._saved_scroll = 0
        self._at_bottom = False
        self._restoring_scroll = False
        self._scroll_restore_left = 0
        self._scroll_anchor: tuple[str, str, int] | None = None
        self._scroll_restore_timer = QTimer(self)
        self._scroll_restore_timer.setSingleShot(True)
        self._scroll_restore_timer.timeout.connect(
            self._step_scroll_restore
        )
        self.scroll.verticalScrollBar().valueChanged.connect(
            self._on_scroll_changed
        )

    @property
    def entries(self) -> list:
        return [
            entry
            for section in self._sections
            for entry in section.entries
        ]

    @property
    def sections(self) -> list[tuple[str, list]]:
        return [
            (section.title_label.text(), list(section.entries))
            for section in self._sections
        ]

    @property
    def section_kinds(self) -> list[str]:
        return [section.kind for section in self._sections]

    @property
    def track_tracks(self) -> list:
        tracks: list = []
        for section in self._sections:
            if section.kind == "tracks":
                tracks.extend(section.entries)
        return tracks

    @property
    def tracks(self) -> list:
        return self.track_tracks

    @property
    def section_tiles(self) -> list[tuple[str, list[QWidget]]]:
        return [
            (section.kind, list(section._tiles))
            for section in self._sections
        ]

    def is_settled(self) -> bool:
        return not self._scroll_restore_timer.isActive()

    def _is_liked(self, track_id: int) -> bool:
        track_id = int(track_id)
        if track_id in self._liked_override:
            return self._liked_override[track_id]
        if self._liked_callback is None:
            return False
        try:
            return bool(self._liked_callback(track_id))
        except Exception:  # noqa: BLE001
            return False

    def _contains_track(self, track_ids) -> bool:  # noqa: ANN001
        if self._current_id is None:
            return False
        return int(self._current_id) in {
            int(track_id) for track_id in (track_ids or [])
        }

    @property
    def animated_covers(self) -> bool:
        return self._animated_covers

    def set_animated_covers(self, animated: bool) -> None:
        animated = bool(animated)
        self._animated_covers = animated
        for card in self._track_cards.values():
            card.set_animated(animated)
        for card in self._album_cards.values():
            card.set_animated(animated)
        for card in self._artist_cards.values():
            card.set_animated(animated)

    def _make_card(
        self, kind: str, entry, parent: QWidget  # noqa: ANN001
    ) -> QWidget:
        if kind == "tracks":
            track = entry
            track_id = int(track.id)
            card = TrackCoverCard(
                self._loader,
                track,
                bookmarked=track_id in self._bookmarked_tracks,
                liked=self._is_liked(track_id),
                downloaded=track_id in self._downloaded_ids,
                parent=parent,
            )
            card.playRequested.connect(self.playRequested.emit)
            card.likeToggled.connect(self.likeRequested.emit)
            card.bookmarkToggled.connect(
                self.bookmarkTrackRequested.emit
            )
            card.downloadRequested.connect(self.downloadRequested.emit)
            card.set_animated(self._animated_covers)
            card.set_likes_enabled(self._likes_enabled)
            card.set_likes_visible(self._likes_visible)
            card.set_downloading(track_id in self._downloading_ids)
            card.set_current(track_id == self._current_id)
            card.set_playing(track_id == self._current_id and self._playing)
            self._track_cards[track_id] = card
            return card
        if kind == "albums":
            album: LikesAlbum = entry
            card = LikesCard(
                self._loader,
                album.title,
                LikesGridPage._album_meta(album),
                album.get_cover_url("200x200"),
                bookmarked=album.key in self._bookmarked_albums,
                parent=parent,
            )
            card.clicked.connect(
                lambda key=album.key: self.albumRequested.emit(key)
            )
            card.bookmarkToggled.connect(
                lambda checked, key=album.key: (
                    self.bookmarkAlbumRequested.emit(key, checked)
                )
            )
            card.set_animated(self._animated_covers)
            card.set_playback(
                self._contains_track(album.track_ids), self._playing
            )
            self._album_cards[album.key] = card
            return card
        artist: LikesArtist = entry
        card = LikesCard(
            self._loader,
            artist.name,
            LikesGridPage._artist_meta(artist),
            artist.get_cover_url("200x200"),
            bookmarked=artist.key in self._bookmarked_artists,
            parent=parent,
        )
        card.clicked.connect(
            lambda key=artist.key: self.artistRequested.emit(key)
        )
        card.bookmarkToggled.connect(
            lambda checked, key=artist.key: (
                self.bookmarkArtistRequested.emit(key, checked)
            )
        )
        card.set_animated(self._animated_covers)
        card.set_playback(
            self._contains_track(artist.track_ids), self._playing
        )
        self._artist_cards[artist.key] = card
        return card

    def set_content(
        self,
        tracks: list,
        albums: list,
        artists: list,
        *,
        preserve_scroll: bool = False,
    ) -> None:
        self._content_token += 1
        token = self._content_token
        if preserve_scroll:
            bar = self.scroll.verticalScrollBar()
            if not self._restoring_scroll:
                self._saved_scroll = max(0, int(bar.value()))
                self._at_bottom = (
                    bar.maximum() > 0
                    and int(bar.value()) >= bar.maximum() - 2
                )
                self._scroll_anchor = self._capture_scroll_anchor()
            self._restoring_scroll = True
        else:
            self._scroll_restore_timer.stop()
            self._scroll_restore_left = 0
            self._saved_scroll = 0
            self._at_bottom = False
            self._scroll_anchor = None
            self._restoring_scroll = False
        # Собираем новую сетку без промежуточной отрисовки: старые
        # секции скрываются, новые получают геометрию до включения
        # обновлений, поэтому при переключении закладки нет мерцания.
        self.setUpdatesEnabled(False)
        for section in self._sections:
            self._content_layout.removeWidget(section)
            section.hide()
            section.deleteLater()
        self._sections = []
        self._track_cards = {}
        self._album_cards = {}
        self._artist_cards = {}
        sections_data = [
            ("Треки", "tracks", tracks),
            ("Альбомы", "albums", albums),
            ("Исполнители", "artists", artists),
        ]
        for title, kind, entries in sections_data:
            if not entries:
                continue
            section = LikesBookmarkSection(
                title,
                kind,
                list(entries),
                self._make_card,
                self.content,
                target=self._tile_target,
            )
            self._content_layout.insertWidget(
                self._content_layout.count() - 1, section
            )
            self._sections.append(section)
        self.content.updateGeometry()
        self._content_layout.activate()
        for section in self._sections:
            section.prepare_for_focus()
        self.content.updateGeometry()
        if preserve_scroll:
            self._restore_scroll()
            self._scroll_restore_left = 2
            self._scroll_restore_timer.start(0)
        else:
            self.scroll.verticalScrollBar().setValue(0)
        QTimer.singleShot(
            0,
            lambda token=token, keep_scroll=preserve_scroll: (
                self._finish_content_render(token, keep_scroll)
            ),
        )

    def _finish_content_render(
        self, token: int, preserve_scroll: bool
    ) -> None:
        if token != self._content_token:
            return
        self.content.updateGeometry()
        self._content_layout.activate()
        for section in self._sections:
            section.prepare_for_focus()
        if preserve_scroll:
            self._restore_scroll()
            self._scroll_restore_left = max(
                1, self._scroll_restore_left
            )
            self._scroll_restore_timer.start(0)
        self.setUpdatesEnabled(True)
        self.content.update()
        self.scroll.viewport().update()
        self.update()

    def _capture_scroll_anchor(self) -> tuple[str, str, int] | None:
        viewport = self.scroll.viewport()
        for section in self._sections:
            title = section.title_label.text()
            for entry, card in zip(
                section.entries, section._tiles, strict=False
            ):
                pos = card.mapTo(viewport, QPoint(0, 0))
                if pos.y() + card.height() > 0:
                    return title, section.entry_key(entry), pos.y()
        return None

    def _anchor_tile(
        self, anchor: tuple[str, str, int]
    ) -> QWidget | None:
        title, key, _offset = anchor
        for section in self._sections:
            if section.title_label.text() != title:
                continue
            for entry, card in zip(
                section.entries, section._tiles, strict=False
            ):
                if section.entry_key(entry) == key:
                    return card
        return None

    def _on_scroll_changed(self, value: int) -> None:
        if self._restoring_scroll:
            return
        bar = self.scroll.verticalScrollBar()
        self._saved_scroll = max(0, int(value))
        self._at_bottom = (
            bar.maximum() > 0 and int(value) >= bar.maximum() - 2
        )

    def _restore_scroll(self) -> None:
        bar = self.scroll.verticalScrollBar()
        if self._at_bottom:
            target = bar.maximum()
        else:
            target = min(self._saved_scroll, bar.maximum())
            if self._scroll_anchor is not None:
                card = self._anchor_tile(self._scroll_anchor)
                if card is not None:
                    viewport = self.scroll.viewport()
                    pos = card.mapTo(viewport, QPoint(0, 0))
                    target = (
                        bar.value() + pos.y() - self._scroll_anchor[2]
                    )
        bar.setValue(max(0, min(target, bar.maximum())))

    def _step_scroll_restore(self) -> None:
        if self._scroll_restore_left <= 0:
            self._restoring_scroll = False
            return
        self._restore_scroll()
        self._scroll_restore_left -= 1
        if self._scroll_restore_left <= 0:
            self._restoring_scroll = False
            return
        self._scroll_restore_timer.start(50)

    def prepare_for_focus(self) -> None:
        self._scroll_restore_timer.stop()
        self._scroll_restore_left = 0
        self._restoring_scroll = False
        self.content.updateGeometry()
        self._content_layout.activate()
        for section in self._sections:
            section.prepare_for_focus()
        self.content.updateGeometry()
        self._content_layout.activate()

    def scroll_to_track(
        self, track_id: int, animated: bool | None = True
    ) -> bool:
        card = self._track_cards.get(int(track_id))
        if card is None:
            return False
        self.prepare_for_focus()
        bar = self.scroll.verticalScrollBar()
        viewport = self.scroll.viewport()
        pos = card.mapTo(self.content, QPoint(0, 0))
        target = (
            pos.y()
            + card.height() // 2
            - max(1, viewport.height()) // 2
        )
        bar.setValue(max(bar.minimum(), min(bar.maximum(), target)))
        return True

    def set_tile_target(self, target: int) -> None:
        target = max(LAZY_TILE_MIN, min(LAZY_TILE_MAX, int(target)))
        if target == self._tile_target:
            return
        self._tile_target = target
        for section in self._sections:
            section.set_tile_target(target)

    def set_current(self, track_id: int | None) -> None:
        self._current_id = None if track_id is None else int(track_id)
        self._apply_playback()

    def set_playing(self, playing: bool) -> None:
        self._playing = bool(playing)
        self._apply_playback()

    def set_playback(
        self, track_id: int | None, playing: bool
    ) -> None:
        new_id = None if track_id is None else int(track_id)
        new_playing = bool(playing)
        if new_id == self._current_id and new_playing == self._playing:
            return
        self._current_id = new_id
        self._playing = new_playing
        self._apply_playback()

    def _apply_playback(self) -> None:
        for track_id, card in self._track_cards.items():
            current = track_id == self._current_id
            card.set_current(current)
            card.set_playing(current and self._playing)
        for section in self._sections:
            if section.kind == "albums":
                for album in section.entries:
                    card = self._album_cards.get(album.key)
                    if card is not None:
                        card.set_playback(
                            self._contains_track(album.track_ids),
                            self._playing,
                        )
            elif section.kind == "artists":
                for artist in section.entries:
                    card = self._artist_cards.get(artist.key)
                    if card is not None:
                        card.set_playback(
                            self._contains_track(artist.track_ids),
                            self._playing,
                        )

    def set_bookmarked_tracks(self, ids) -> None:
        self._bookmarked_tracks = {
            int(value) for value in (ids or [])
        }
        for track_id, card in self._track_cards.items():
            card.set_bookmarked(track_id in self._bookmarked_tracks)

    def set_bookmarked_track(
        self, track_id: int, bookmarked: bool
    ) -> None:
        track_id = int(track_id)
        if bookmarked:
            self._bookmarked_tracks.add(track_id)
        else:
            self._bookmarked_tracks.discard(track_id)
        card = self._track_cards.get(track_id)
        if card is not None:
            card.set_bookmarked(bool(bookmarked))

    def set_bookmarked_albums(self, keys) -> None:
        self._bookmarked_albums = {
            str(value) for value in (keys or []) if str(value)
        }
        for key, card in self._album_cards.items():
            card.set_bookmarked(key in self._bookmarked_albums)

    def set_bookmarked_artists(self, keys) -> None:
        self._bookmarked_artists = {
            str(value) for value in (keys or []) if str(value)
        }
        for key, card in self._artist_cards.items():
            card.set_bookmarked(key in self._bookmarked_artists)

    def set_liked_callback(self, liked) -> None:  # noqa: ANN001
        self._liked_callback = liked
        self._liked_override.clear()
        self._sync_likes()

    def set_liked(self, track_id: int, liked: bool) -> None:
        track_id = int(track_id)
        self._liked_override[track_id] = bool(liked)
        card = self._track_cards.get(track_id)
        if card is not None:
            card.set_liked(liked)

    def _sync_likes(self) -> None:
        for track_id, card in self._track_cards.items():
            card.set_liked(self._is_liked(track_id))

    def set_likes_enabled(self, enabled: bool) -> None:
        self._likes_enabled = bool(enabled)
        for card in self._track_cards.values():
            card.set_likes_enabled(self._likes_enabled)

    def set_likes_visible(self, visible: bool) -> None:
        self._likes_visible = bool(visible)
        for card in self._track_cards.values():
            card.set_likes_visible(self._likes_visible)

    def set_downloaded_ids(self, ids) -> None:
        self._downloaded_ids = {int(value) for value in (ids or [])}
        for track_id in self._downloaded_ids:
            self._downloading_ids.discard(track_id)
        for track_id, card in self._track_cards.items():
            card.set_downloading(track_id in self._downloading_ids)
            card.set_downloaded(track_id in self._downloaded_ids)

    def set_downloading(self, track_id: int, downloading: bool) -> None:
        track_id = int(track_id)
        if downloading:
            self._downloading_ids.add(track_id)
        else:
            self._downloading_ids.discard(track_id)
        card = self._track_cards.get(track_id)
        if card is not None:
            card.set_downloading(downloading)

    def mark_downloaded(self, track_id: int) -> None:
        track_id = int(track_id)
        self._downloaded_ids.add(track_id)
        self._downloading_ids.discard(track_id)
        card = self._track_cards.get(track_id)
        if card is not None:
            card.mark_downloaded()

    def reset_download(self, track_id: int) -> None:
        track_id = int(track_id)
        self._downloading_ids.discard(track_id)
        card = self._track_cards.get(track_id)
        if card is not None:
            card.reset_download()


class TrackPage(QWidget):
    """«Звёзды»: список, плитки альбомов и плитки исполнителей."""

    viewChanged = Signal(str)
    animatedCoversChanged = Signal(bool)
    tracksViewChanged = Signal(bool)
    groupTilesChanged = Signal(bool)
    tileSizeChanged = Signal(int)
    bookmarksFilterChanged = Signal(bool)
    bookmarkTrackRequested = Signal(int, bool)
    bookmarkAlbumRequested = Signal(str, bool)
    bookmarkArtistRequested = Signal(str, bool)
    clearBookmarksRequested = Signal()
    shuffleOrbitRequested = Signal()
    changeCatalogRequested = Signal()
    refreshRequested = Signal()

    def __init__(self, loader: CoverLoader) -> None:
        super().__init__()
        self._loader = loader
        self._tracks_view_visible = True
        self._bookmarked_tracks: set[int] = set()
        self._bookmarked_albums: set[str] = set()
        self._bookmarked_artists: set[str] = set()
        self._bookmark_icons_albums: set[str] = set()
        self._bookmark_icons_artists: set[str] = set()
        self._bookmarks_only = False
        self._search_query = ""
        self._tiles_in_groups = False
        self._animated_covers = False
        self._tile_target = LAZY_TILE_TARGET
        self._view_mode = "list"
        self._nav_stack: list[tuple[str, str]] = []
        self._groups = LikesGroups()
        self._group_tracks: list[Track] = []
        self._group_source_is_all = False
        self._total_count = 0
        self._pending_focus_id: int | None = None
        self._pending_focus_animated: bool | None = False
        self._focus_timer = QTimer(self)
        self._focus_timer.setSingleShot(True)
        self._focus_timer.setInterval(0)
        self._focus_timer.timeout.connect(self._apply_pending_focus)
        self._render_timer = QTimer(self)
        self._render_timer.setSingleShot(True)
        self._render_timer.setInterval(24)
        self._render_timer.timeout.connect(self._flush_scheduled_render)
        self._render_pending = False

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 6)
        layout.setSpacing(8)

        self.top_bar = QWidget(self)
        self.top_bar.setFixedHeight(46)
        top_layout = QVBoxLayout(self.top_bar)
        top_layout.setContentsMargins(0, 12, 0, 12)
        top_layout.setSpacing(0)
        self.total_label = QLabel("", self.top_bar)
        self.total_label.setObjectName("likesTotal")
        self.total_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.total_label.setFixedHeight(22)
        top_layout.addWidget(self.total_label)
        layout.addWidget(self.top_bar)

        self.view_button = RoundButton(
            "more", 42, "Вид «Звёзд»", style="bare", parent=self.top_bar
        )
        self.view_button.clicked.connect(self._open_view_menu)
        self.back_button = RoundButton(
            "back", 42, "Назад", style="bare", parent=self.top_bar
        )
        self.back_button.clicked.connect(self.go_back)
        self.back_button.hide()
        self.change_button = RoundButton(
            "folder",
            42,
            "Сменить каталог",
            style="bare",
            parent=self.top_bar,
        )
        self.change_button.clicked.connect(self.changeCatalogRequested.emit)
        self.refresh_button = RoundButton(
            "refresh",
            42,
            "Обновить",
            style="bare",
            parent=self.top_bar,
        )
        self.refresh_button.clicked.connect(self.refreshRequested.emit)
        self.search_bar = LocalSearchBar(
            self.top_bar, "трек, альбом, исполнитель..."
        )
        self.search_bar.textChanged.connect(self._on_search_changed)
        self._top_timer = QTimer(self)
        self._top_timer.setSingleShot(True)
        self._top_timer.setInterval(16)
        self._top_timer.timeout.connect(self._place_top_buttons)

        self.stack = QStackedWidget(self)
        self.loading_label = QLabel("Загрузка…", self)
        self.loading_label.setObjectName("loadingLabel")
        self.loading_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.empty = EmptyState("♪", "Пока пусто", "", self)
        # Отдельные страницы для каждого плиточного уровня: при возврате
        # назад плитки уже готовы и не пересоздаются.
        self.grid_page = LikesGridPage(loader, self)
        self.artists_grid_page = LikesGridPage(loader, self)
        self.artist_grid_page = LikesGridPage(loader, self)
        self.cover_page = TrackCoverPage(loader, self)
        self.bookmarks_view = LikesBookmarksView(loader, self)

        self.list_page = QWidget(self.stack)
        list_layout = QVBoxLayout(self.list_page)
        list_layout.setContentsMargins(0, 0, 0, 0)
        list_layout.setSpacing(0)
        self.list_stack = QStackedWidget(self.list_page)
        self.root_list = TrackList(
            loader,
            self.list_stack,
            large=True,
            columns=2,
            show_bookmark=True,
        )
        self.group_list = TrackList(
            loader,
            self.list_stack,
            large=True,
            columns=2,
            show_bookmark=True,
        )
        self.list_stack.addWidget(self.root_list)
        self.list_stack.addWidget(self.group_list)
        list_layout.addWidget(self.list_stack)
        self.list = LikesListProxy(self)
        self.list.set_group(self.group_list)
        self.list.set_cover(self.cover_page)
        self.list.set_bookmarks(self.bookmarks_view)

        self.stack.addWidget(self.loading_label)
        self.stack.addWidget(self.list_page)
        self.stack.addWidget(self.empty)
        self.stack.addWidget(self.grid_page)
        self.stack.addWidget(self.artists_grid_page)
        self.stack.addWidget(self.artist_grid_page)
        self.stack.addWidget(self.cover_page)
        self.stack.addWidget(self.bookmarks_view)
        layout.addWidget(self.stack, 1)

        self.grid_page.backRequested.connect(self.go_back)
        self.grid_page.albumRequested.connect(self.open_album)
        self.artists_grid_page.backRequested.connect(self.go_back)
        self.artists_grid_page.artistRequested.connect(self.open_artist)
        self.artist_grid_page.backRequested.connect(self.go_back)
        self.artist_grid_page.albumRequested.connect(self.open_album)
        self.list.bookmarkRequested.connect(
            lambda track, value: self.bookmarkTrackRequested.emit(
                int(track.id), bool(value)
            )
        )
        self.cover_page.playRequested.connect(self.list.playRequested.emit)
        self.cover_page.likeRequested.connect(self.list.likeRequested.emit)
        self.cover_page.downloadRequested.connect(
            lambda track: self.list.downloadRequested.emit(track, None)
        )
        self.cover_page.bookmarkRequested.connect(
            lambda track, value: self.bookmarkTrackRequested.emit(
                int(track.id), bool(value)
            )
        )
        self.bookmarks_view.playRequested.connect(
            self.list.playRequested.emit
        )
        self.bookmarks_view.likeRequested.connect(
            self.list.likeRequested.emit
        )
        self.bookmarks_view.downloadRequested.connect(
            lambda track: self.list.downloadRequested.emit(track, None)
        )
        self.bookmarks_view.bookmarkTrackRequested.connect(
            lambda track, value: self.bookmarkTrackRequested.emit(
                int(track.id), bool(value)
            )
        )
        self.bookmarks_view.bookmarkAlbumRequested.connect(
            self.bookmarkAlbumRequested.emit
        )
        self.bookmarks_view.bookmarkArtistRequested.connect(
            self.bookmarkArtistRequested.emit
        )
        self.bookmarks_view.albumRequested.connect(self.open_album)
        self.bookmarks_view.artistRequested.connect(self.open_artist)
        for grid in (
            self.grid_page,
            self.artists_grid_page,
            self.artist_grid_page,
        ):
            grid.albumBookmarkRequested.connect(
                self.bookmarkAlbumRequested.emit
            )
            grid.artistBookmarkRequested.connect(
                self.bookmarkArtistRequested.emit
            )

    # ------------------------------------------------------------------ views

    @property
    def view_mode(self) -> str:
        return self._view_mode

    @property
    def animated_covers(self) -> bool:
        return self._animated_covers

    def set_animated_covers(
        self, active: bool, notify: bool = False
    ) -> None:
        active = bool(active)
        changed = active != self._animated_covers
        self._animated_covers = active
        self.cover_page.set_animated_covers(active)
        for page in (
            self.grid_page,
            self.artists_grid_page,
            self.artist_grid_page,
        ):
            page.set_animated_covers(active)
        bookmarks = getattr(self, "bookmarks_view", None)
        if bookmarks is not None:
            bookmarks.set_animated_covers(active)
        if notify and changed:
            self.animatedCoversChanged.emit(active)

    @property
    def bookmarks_only(self) -> bool:
        return bool(getattr(self, "_bookmarks_only", False))

    @property
    def uses_group(self) -> bool:
        return (
            self.stack.currentWidget() is self.list_page
            and self.list_stack.currentWidget() is self.group_list
        )

    @property
    def playback_tracks(self) -> list[Track]:
        bookmarks = getattr(self, "bookmarks_view", None)
        if (
            bookmarks is not None
            and self.stack.currentWidget() is bookmarks
        ):
            return bookmarks.track_tracks
        if self.stack.currentWidget() is self.cover_page:
            return self.cover_page.tracks
        if self.uses_group:
            return self.group_list.tracks
        return self.root_list.tracks

    def scroll_to_track(
        self, track_id: int, animated: bool | None = True
    ) -> None:
        self._focus_track(int(track_id), animated=animated)

    def set_playback(self, track_id: int | None, playing: bool) -> None:
        for page in (
            self.grid_page,
            self.artists_grid_page,
            self.artist_grid_page,
        ):
            page.set_playback(track_id, playing)
        self.bookmarks_view.set_playback(track_id, playing)

    def has_pending_focus(self) -> bool:
        return self._pending_focus_id is not None

    def request_focus(
        self, track_id: int | None, animated: bool = False
    ) -> None:
        if track_id is None:
            return
        self._pending_focus_id = int(track_id)
        self._pending_focus_animated = bool(animated)
        self._focus_timer.start(0)

    def settle_pending_focus(self, instant: bool = False) -> bool:
        self._focus_timer.stop()
        return self._apply_pending_focus(instant=instant)

    def _apply_pending_focus(self, instant: bool = False) -> bool:
        track_id = self._pending_focus_id
        if track_id is None:
            return True
        if not self.isVisible():
            return False
        self.layout().activate()
        current = self.stack.currentWidget()
        layout = getattr(current, "layout", None)
        if callable(layout):
            child_layout = layout()
            if child_layout is not None:
                child_layout.activate()
        if current is self.list_page:
            listing = self.group_list if self.uses_group else self.root_list
            prepare = getattr(listing, "prepare_for_focus", None)
            if callable(prepare):
                prepare()
        elif (
            getattr(self, "bookmarks_view", None) is not None
            and current is self.bookmarks_view
        ):
            self.bookmarks_view.prepare_for_focus()
        else:
            grid = getattr(current, "grid_view", None)
            if grid is not None:
                layout_timer = getattr(grid, "_layout_timer", None)
                if layout_timer is not None:
                    layout_timer.stop()
                relayout = getattr(grid, "_relayout", None)
                if callable(relayout):
                    relayout(force=True)
        self._focus_track(
            track_id,
            animated=False if instant else self._pending_focus_animated,
        )
        self._pending_focus_id = None
        self._pending_focus_animated = False
        return True

    def is_view_settled(self) -> bool:
        if self._pending_focus_id is not None:
            return False
        current = self.stack.currentWidget()
        if current is self.loading_label:
            return False
        if (
            getattr(self, "bookmarks_view", None) is not None
            and current is self.bookmarks_view
        ):
            return True
        listing = None
        grid = None
        if current is self.list_page:
            listing = self.group_list if self.uses_group else self.root_list
        else:
            grid = getattr(current, "grid_view", None)
        if listing is not None:
            anim = getattr(listing, "_scroll_anim", None)
            if (
                anim is not None
                and anim.state() == QAbstractAnimation.State.Running
            ):
                return False
            timer = getattr(listing, "_materialize_timer", None)
            if timer is not None and timer.isActive():
                return False
        if grid is not None:
            anim = getattr(grid, "_scroll_anim", None)
            if (
                anim is not None
                and anim.state() == QAbstractAnimation.State.Running
            ):
                return False
            timer = getattr(grid, "_materialize_timer", None)
            if timer is not None and timer.isActive():
                return False
        return True

    def _album_key_for_track(self, track_id: int) -> str:
        for key, album in self._groups.albums.items():
            if int(track_id) in album.track_ids:
                return key
        return ""

    def _artist_key_for_track(self, track_id: int) -> str:
        for key, artist in self._groups.artists.items():
            if int(track_id) in artist.track_ids:
                return key
        return ""

    def _schedule_focus_current(self, animated: bool = True) -> None:
        """После смены вида прокручивает к текущему треку (и альбому)."""
        if self.list.current_id is None:
            return
        if not animated:
            self.request_focus(self.list.current_id, animated=False)
            return
        QTimer.singleShot(
            0, lambda: self._focus_current(animated=animated)
        )
        QTimer.singleShot(
            60, lambda: self._focus_current(animated=animated)
        )

    def _focus_current(self, animated: bool = True) -> None:
        track_id = self.list.current_id
        if track_id is None:
            return
        self._focus_track(track_id, animated=animated)

    def _focus_track(self, track_id: int, animated: bool | None = True) -> None:
        track_id = int(track_id)
        if self._nav_stack:
            kind, _key = self._nav_stack[-1]
            if kind == "album":
                if self._tiles_in_groups:
                    self.cover_page.scroll_to_track(
                        track_id, animated=animated
                    )
                else:
                    self.list.scroll_to_track(
                        track_id, animated=animated
                    )
            else:
                album_key = self._album_key_for_track(track_id)
                if album_key:
                    self.artist_grid_page.scroll_to_key(
                        album_key, animated=animated
                    )
            return
        if self.bookmarks_only:
            self.bookmarks_view.scroll_to_track(
                track_id, animated=animated
            )
            return
        if self._view_mode == "cover":
            self.cover_page.scroll_to_track(
                track_id, animated=animated
            )
        elif self._view_mode == "list":
            self.list.scroll_to_track(track_id, animated=animated)
        elif self._view_mode == "albums":
            album_key = self._album_key_for_track(track_id)
            if album_key:
                self.grid_page.scroll_to_key(
                    album_key, animated=animated
                )
        elif self._view_mode == "artists":
            artist_key = self._artist_key_for_track(track_id)
            if artist_key:
                self.artists_grid_page.scroll_to_key(
                    artist_key, animated=animated
                )

    @property
    def groups(self) -> LikesGroups:
        return self._groups

    def set_tiles_in_groups(
        self, active: bool, notify: bool = False
    ) -> None:
        active = bool(active)
        changed = active != self._tiles_in_groups
        self._tiles_in_groups = active
        if self._nav_stack:
            self.render()
            self._schedule_focus_current(animated=False)
        if notify and changed:
            self.groupTilesChanged.emit(active)

    def set_tile_target(self, value: int) -> None:
        value = max(LAZY_TILE_MIN, min(LAZY_TILE_MAX, int(value)))
        if value == self._tile_target:
            return
        self._tile_target = value
        for page in (
            self.grid_page,
            self.artists_grid_page,
            self.artist_grid_page,
            self.cover_page,
        ):
            page.grid_view.set_tile_target(value)
        bookmarks = getattr(self, "bookmarks_view", None)
        if bookmarks is not None:
            bookmarks.set_tile_target(value)
        self.tileSizeChanged.emit(value)
        self._schedule_focus_current(animated=False)

    def set_view_mode(self, mode: str, notify: bool = False) -> None:
        mode = (
            mode
            if mode in {"list", "albums", "artists", "cover"}
            else "list"
        )
        changed = mode != self._view_mode
        self._view_mode = mode
        self._nav_stack.clear()
        self.render()
        self._schedule_focus_current(animated=False)
        if notify and changed:
            self.viewChanged.emit(mode)

    def set_group_tracks(self, tracks) -> None:
        self._group_tracks = list(tracks or [])
        self._group_source_is_all = bool(tracks)
        self._groups = build_likes_groups(self._group_tracks)
        self._repair_navigation()
        self.render()
        self._schedule_focus_current(animated=False)

    def set_bookmarks(
        self,
        tracks,
        albums,
        artists,
        *,
        only: bool | None = None,
    ) -> None:
        self._bookmarked_tracks = {int(value) for value in (tracks or [])}
        self._bookmarked_albums = {
            str(value) for value in (albums or []) if str(value)
        }
        self._bookmarked_artists = {
            str(value) for value in (artists or []) if str(value)
        }
        self._bookmark_icons_albums = set(self._bookmarked_albums)
        self._bookmark_icons_artists = set(self._bookmarked_artists)
        was_bookmarks_only = self._bookmarks_only
        if only is not None:
            self._bookmarks_only = bool(only)
        self.list.set_bookmarked_ids(self._bookmarked_tracks)
        self.grid_page.sync_bookmarks(self._bookmarked_albums)
        self.artist_grid_page.sync_bookmarks(self._bookmarked_albums)
        self.artists_grid_page.sync_bookmarks(self._bookmarked_artists)
        self.bookmarks_view.set_bookmarked_albums(
            self._bookmark_icons_albums
        )
        self.bookmarks_view.set_bookmarked_artists(
            self._bookmark_icons_artists
        )
        # Вне фильтра закладок состав плиток не меняется — достаточно
        # обновить значки на месте, без полной перерисовки раздела.
        if self._bookmarks_only or was_bookmarks_only:
            self.render()

    def apply_bookmark(
        self,
        kind: str,
        value: int | str,
        enabled: bool,
        *,
        keep_visible: bool = False,
    ) -> None:
        """Мгновенно обновляет отметку на уже показанных карточках.

        ``keep_visible`` оставляет запись в фильтре закладок, пока
        отложенное удаление ещё не выполнено.
        """
        if kind == "tracks":
            track_id = int(value)
            if enabled:
                self._bookmarked_tracks.add(track_id)
            elif not keep_visible:
                self._bookmarked_tracks.discard(track_id)
            self.list.set_bookmarked(track_id, bool(enabled))
            if keep_visible and not enabled:
                self.cover_page.set_bookmarked(track_id, False)
        elif kind == "albums":
            key = str(value)
            if enabled:
                self._bookmarked_albums.add(key)
            elif not keep_visible:
                self._bookmarked_albums.discard(key)
            icon_keys = set(self._bookmarked_albums)
            if keep_visible and not enabled:
                icon_keys.discard(key)
            self._bookmark_icons_albums = set(icon_keys)
            self.grid_page.sync_bookmarks(icon_keys)
            self.artist_grid_page.sync_bookmarks(icon_keys)
            self.bookmarks_view.set_bookmarked_albums(icon_keys)
        elif kind == "artists":
            key = str(value)
            if enabled:
                self._bookmarked_artists.add(key)
            elif not keep_visible:
                self._bookmarked_artists.discard(key)
            icon_keys = set(self._bookmarked_artists)
            if keep_visible and not enabled:
                icon_keys.discard(key)
            self._bookmark_icons_artists = set(icon_keys)
            self.artists_grid_page.sync_bookmarks(icon_keys)
            self.bookmarks_view.set_bookmarked_artists(icon_keys)
        if self._bookmarks_only and not (keep_visible and not enabled):
            self._schedule_render()

    def _schedule_render(self) -> None:
        """Объединяет частые переключения закладок в один кадр."""
        self._render_pending = True
        self._render_timer.start()

    def _flush_scheduled_render(self) -> None:
        if not self._render_pending:
            return
        self._render_pending = False
        self.render()

    def set_bookmarks_only(
        self,
        only: bool,
        notify: bool = False,
        *,
        reset_to_root: bool = False,
    ) -> None:
        only = bool(only)
        changed = only != self._bookmarks_only
        self._bookmarks_only = only
        if reset_to_root:
            # «Закладки» всегда открывают свой корень, а не текущий
            # альбом или исполнителя.
            self._nav_stack.clear()
        if not changed and not reset_to_root:
            return
        self.render()
        self._schedule_focus_current()
        if notify:
            self.bookmarksFilterChanged.emit(only)

    @staticmethod
    def _search_key(text: str) -> str:
        return " ".join(
            str(text or "").casefold().replace("ё", "е").split()
        )

    def _track_matches_search(self, track: Track) -> bool:
        if not self._search_query:
            return True
        parts = [
            getattr(track, "title", ""),
            getattr(track, "version", "") or "",
        ]
        for artist in getattr(track, "artists", None) or []:
            parts.append(getattr(artist, "name", ""))
        for album in getattr(track, "albums", None) or []:
            parts.append(getattr(album, "title", ""))
            parts.append(getattr(album, "version", "") or "")
        return self._search_query in self._search_key(" ".join(parts))

    def _album_matches_search(self, album) -> bool:  # noqa: ANN001
        if not self._search_query:
            return True
        text = self._search_key(
            f"{getattr(album, 'title', '')} "
            f"{getattr(album, 'artist_name', '')}"
        )
        if self._search_query in text:
            return True
        return any(
            self._track_matches_search(track)
            for track in getattr(album, "tracks", None) or []
        )

    def _artist_matches_search(self, artist) -> bool:  # noqa: ANN001
        if not self._search_query:
            return True
        if self._search_query in self._search_key(
            getattr(artist, "name", "")
        ):
            return True
        for key in getattr(artist, "album_keys", None) or []:
            album = self._groups.albums.get(key)
            if album is not None and self._album_matches_search(album):
                return True
        return False

    def _on_search_changed(self, text: str) -> None:
        query = self._search_key(text)
        if query == self._search_query:
            return
        self._search_query = query
        self.render()
        self._schedule_focus_current(animated=False)

    def _bookmarked_root_tracks(self) -> list[Track]:
        source = (
            self._group_tracks
            if self._group_source_is_all
            else self.root_list.tracks
        )
        return [
            track
            for track in source
            if int(track.id) in self._bookmarked_tracks
        ]

    def _albums_with_bookmarks(self) -> set[str]:
        keys = set(self._bookmarked_albums)
        for key, album in self._groups.albums.items():
            if any(
                int(track_id) in self._bookmarked_tracks
                for track_id in album.track_ids
            ):
                keys.add(key)
        return keys

    def _artists_with_bookmarks(self) -> set[str]:
        keys = set(self._bookmarked_artists)
        album_keys = self._albums_with_bookmarks()
        for key, artist in self._groups.artists.items():
            if any(album in album_keys for album in artist.album_keys):
                keys.add(key)
        return keys

    def track_liked(self, track: Track, liked: bool) -> None:
        track_id = int(track.id)
        if liked:
            if not any(int(item.id) == track_id for item in self._group_tracks):
                self._group_tracks.insert(0, track)
        else:
            self._group_tracks = [
                item
                for item in self._group_tracks
                if int(item.id) != track_id
            ]
        if self._group_source_is_all:
            self._groups = build_likes_groups(self._group_tracks)
            self._repair_navigation()
            if (
                self.bookmarks_only
                or self._view_mode != "list"
                or self._nav_stack
            ):
                self.render()

    def on_root_reset(self) -> None:
        self._schedule_top_buttons()
        if not self._group_source_is_all:
            self._groups = build_likes_groups(self.root_list.tracks)
            self._repair_navigation()
            if self.bookmarks_only or self._view_mode != "list":
                self.render()

    def on_root_changed(self) -> None:
        self._schedule_top_buttons()
        if not self._group_source_is_all:
            self._groups = build_likes_groups(self.root_list.tracks)
            self._repair_navigation()
            if self.bookmarks_only or self._view_mode != "list":
                self.render()

    def _repair_navigation(self) -> None:
        while self._nav_stack:
            kind, key = self._nav_stack[-1]
            exists = (
                key in self._groups.albums
                if kind == "album"
                else key in self._groups.artists
            )
            if exists:
                return
            self._nav_stack.pop()

    def _notify_tracks_view(self, visible: bool) -> None:
        visible = bool(visible)
        if visible == self._tracks_view_visible:
            return
        self._tracks_view_visible = visible
        self.tracksViewChanged.emit(visible)

    def render(self) -> None:
        if self._render_timer.isActive():
            self._render_timer.stop()
        self._render_pending = False
        if self._nav_stack:
            kind, key = self._nav_stack[-1]
            if kind == "album":
                self._render_album(key)
            else:
                self._render_artist(key)
            return
        if self.bookmarks_only:
            self._render_bookmarks_root()
        elif self._view_mode == "albums":
            self._render_albums_root()
        elif self._view_mode == "artists":
            self._render_artists_root()
        elif self._view_mode == "cover":
            self._render_covers_root()
        else:
            self._render_list_root()

    @staticmethod
    def _bookmarks_total_text(
        tracks: list, albums: list, artists: list
    ) -> str:
        parts: list[str] = []
        if tracks:
            count = len(tracks)
            parts.append(
                f"{count} {_plural(count, 'трек', 'трека', 'треков')}"
            )
        if albums:
            count = len(albums)
            parts.append(
                f"{count} {_plural(count, 'альбом', 'альбома', 'альбомов')}"
            )
        if artists:
            count = len(artists)
            parts.append(
                f"{count} "
                f"{_plural(count, 'исполнитель', 'исполнителя', 'исполнителей')}"
            )
        return " · ".join(parts)

    def _render_bookmarks_root(self) -> None:
        self._notify_tracks_view(False)
        tracks = self._bookmarked_root_tracks()
        if self._search_query:
            tracks = [
                track
                for track in tracks
                if self._track_matches_search(track)
            ]
        albums = [
            album
            for album in self._groups.sorted_albums()
            if album.key in self._bookmarked_albums
        ]
        if self._search_query:
            albums = [
                album
                for album in albums
                if self._album_matches_search(album)
            ]
        artists = [
            artist
            for artist in self._groups.sorted_artists()
            if artist.key in self._bookmarked_artists
        ]
        if self._search_query:
            artists = [
                artist
                for artist in artists
                if self._artist_matches_search(artist)
            ]
        if not (tracks or albums or artists):
            self.total_label.setText("")
            self.bookmarks_view.set_content([], [], [])
            if self._search_query:
                self.show_empty(
                    "Ничего не найдено",
                    "Попробуйте изменить запрос.",
                )
            else:
                self.show_empty(
                    "В закладках пусто",
                    "Отметьте трек, альбом или исполнителя закладкой — "
                    "они появятся здесь.",
                )
            return
        preserve_scroll = (
            self.stack.currentWidget() is self.bookmarks_view
            and self.bookmarks_view.isVisible()
        )
        self.bookmarks_view.set_content(
            tracks,
            albums,
            artists,
            preserve_scroll=preserve_scroll,
        )
        self.stack.setCurrentWidget(self.bookmarks_view)
        summary = self._bookmarks_total_text(tracks, albums, artists)
        self.total_label.setText(
            f"Найдено: {summary}" if self._search_query else summary
        )
        self.view_button.show()
        self.back_button.hide()
        self._place_top_buttons()
        self._schedule_top_buttons()

    def _render_list_root(self) -> None:
        self._notify_tracks_view(True)
        if self._search_query or self._bookmarks_only:
            source = (
                self._group_tracks
                if self._group_source_is_all
                else self.root_list.tracks
            )
            tracks = list(source)
            if self._bookmarks_only:
                tracks = [
                    track
                    for track in tracks
                    if int(track.id) in self._bookmarked_tracks
                ]
            if self._search_query:
                tracks = [
                    track
                    for track in tracks
                    if self._track_matches_search(track)
                ]
            if not tracks:
                self.show_empty(
                    "Ничего не найдено"
                    if self._search_query
                    else "В закладках нет треков",
                    "Попробуйте изменить запрос."
                    if self._search_query
                    else "Отметьте треки закладкой — они появятся здесь.",
                )
                return
            self.group_list.set_tracks(tracks, self.list.liked_callback)
            self.list.apply_state(self.group_list)
            self.list_stack.setCurrentWidget(self.group_list)
            count = len(tracks)
            title = (
                f"Найдено: {count}"
                if self._search_query
                else f"Закладки: {count}"
            )
        else:
            self.list_stack.setCurrentWidget(self.root_list)
            count = self._total_count or len(self.root_list.tracks)
            title = f"Всего треков: {count}" if count else ""
        self.stack.setCurrentWidget(self.list_page)
        self.total_label.setText(title)
        self.view_button.show()
        self.back_button.hide()
        self._place_top_buttons()
        self._schedule_top_buttons()

    def _render_covers_root(self) -> None:
        self._notify_tracks_view(True)
        source = (
            self._group_tracks
            if self._group_source_is_all
            else self.root_list.tracks
        )
        if self._search_query:
            source = [
                track
                for track in source
                if self._track_matches_search(track)
            ]
        visible = (
            {
                int(track.id)
                for track in source
                if int(track.id) in self._bookmarked_tracks
            }
            if self._bookmarks_only
            else None
        )
        shown = (
            len(visible)
            if visible is not None
            else len(source)
        )
        if source:
            self.cover_page.set_tracks(
                source,
                self._bookmarked_tracks,
                visible_ids=visible,
            )
        if not shown:
            self.show_empty(
                "Ничего не найдено"
                if self._search_query
                else (
                    "В закладках нет треков"
                    if self._bookmarks_only
                    else "В «Звёздах» пока нет треков"
                ),
                "Попробуйте изменить запрос."
                if self._search_query
                else (
                    "Отметьте треки закладкой — они появятся здесь."
                    if self._bookmarks_only
                    else "Добавьте треки сердечком — они появятся здесь."
                ),
            )
            return
        self.stack.setCurrentWidget(self.cover_page)
        self.total_label.setText(
            f"Найдено: {shown}"
            if self._search_query
            else (
                f"Закладки: {shown}"
                if self._bookmarks_only
                else f"Всего треков: {shown}"
            )
        )
        self.view_button.show()
        self.back_button.hide()
        self._place_top_buttons()

    def _render_albums_root(self) -> None:
        self._notify_tracks_view(False)
        albums = self._groups.sorted_albums()
        if self._search_query:
            albums = [
                album
                for album in albums
                if self._album_matches_search(album)
            ]
        visible = self._albums_with_bookmarks() if self._bookmarks_only else None
        shown = [
            album
            for album in albums
            if visible is None or album.key in visible
        ]
        if albums:
            self.grid_page.set_items(
                albums,
                "Альбомы",
                f"{len(shown)} {_plural(len(shown), 'альбом', 'альбома', 'альбомов')}",
                show_back=False,
                bookmarked_keys=self._bookmarked_albums,
                visible_keys=visible,
            )
        if not shown:
            self.show_empty(
                "Ничего не найдено"
                if self._search_query
                else (
                    "В закладках нет альбомов"
                    if self._bookmarks_only
                    else "В «Звёздах» пока нет альбомов"
                ),
                "Попробуйте изменить запрос."
                if self._search_query
                else (
                    "Отметьте альбомы закладкой — они появятся здесь."
                    if self._bookmarks_only
                    else "Добавьте треки сердечком — они появятся здесь."
                ),
            )
            return
        self.stack.setCurrentWidget(self.grid_page)
        self.total_label.setText(
            f"Найдено: {len(shown)}"
            if self._search_query
            else f"Всего треков: {self._total_count or len(self._group_tracks)}"
        )
        self.view_button.show()
        self.back_button.hide()
        self._place_top_buttons()

    def _render_artists_root(self) -> None:
        self._notify_tracks_view(False)
        artists = self._groups.sorted_artists()
        if self._search_query:
            artists = [
                artist
                for artist in artists
                if self._artist_matches_search(artist)
            ]
        visible = (
            self._artists_with_bookmarks()
            if self._bookmarks_only
            else None
        )
        shown = [
            artist
            for artist in artists
            if visible is None or artist.key in visible
        ]
        if artists:
            self.artists_grid_page.set_artists(
                artists,
                "Исполнители",
                f"{len(shown)} {_plural(len(shown), 'исполнитель', 'исполнителя', 'исполнителей')}",
                show_back=False,
                bookmarked_keys=self._bookmarked_artists,
                visible_keys=visible,
            )
        if not shown:
            self.show_empty(
                "Ничего не найдено"
                if self._search_query
                else (
                    "В закладках нет исполнителей"
                    if self._bookmarks_only
                    else "В «Звёздах» пока нет исполнителей"
                ),
                "Попробуйте изменить запрос."
                if self._search_query
                else (
                    "Отметьте исполнителей закладкой — они появятся здесь."
                    if self._bookmarks_only
                    else "Добавьте треки сердечком — они появятся здесь."
                ),
            )
            return
        self.stack.setCurrentWidget(self.artists_grid_page)
        self.total_label.setText(
            f"Найдено: {len(shown)}"
            if self._search_query
            else f"Всего треков: {self._total_count or len(self._group_tracks)}"
        )
        self.view_button.show()
        self.back_button.hide()
        self._place_top_buttons()

    def _inside_bookmarked_container(self) -> bool:
        if not self._bookmarks_only:
            return False
        for kind, key in self._nav_stack:
            if kind == "album" and key in self._bookmarked_albums:
                return True
            if kind == "artist" and key in self._bookmarked_artists:
                return True
        return False

    def _render_artist(self, key: str) -> None:
        self._notify_tracks_view(False)
        artist = self._groups.artists.get(key)
        if artist is None:
            self.go_back()
            return
        albums = self._groups.sorted_albums(key)
        if self._search_query:
            albums = [
                album
                for album in albums
                if self._album_matches_search(album)
            ]
        visible = (
            self._albums_with_bookmarks()
            if self._bookmarks_only
            and key not in self._bookmarked_artists
            else None
        )
        shown = [
            album
            for album in albums
            if visible is None or album.key in visible
        ]
        if albums:
            self.artist_grid_page.set_items(
                albums,
                "Альбомы",
                f"{artist.album_count} "
                f"{_plural(artist.album_count, 'альбом', 'альбома', 'альбомов')}"
                f" · {artist.track_count} "
                f"{_plural(artist.track_count, 'трек', 'трека', 'треков')}",
                show_back=False,
                bookmarked_keys=self._bookmarked_albums,
                visible_keys=visible,
            )
        if not shown:
            self.show_empty(
                "Ничего не найдено"
                if self._search_query
                else (
                    "В закладках нет альбомов"
                    if self._bookmarks_only
                    else "У исполнителя нет альбомов"
                ),
                "Попробуйте изменить запрос."
                if self._search_query
                else (
                    "Отметьте альбомы закладкой — они появятся здесь."
                    if self._bookmarks_only
                    else ""
                ),
            )
            return
        self.stack.setCurrentWidget(self.artist_grid_page)
        self.total_label.setText(artist.name)
        self.view_button.show()
        self.back_button.show()
        self._place_top_buttons()

    def _render_album(self, key: str) -> None:
        album = self._groups.albums.get(key)
        if album is None or not album.tracks:
            self.go_back()
            return
        tracks = list(album.tracks)
        if self._search_query:
            tracks = [
                track
                for track in tracks
                if self._track_matches_search(track)
            ]
        if self._bookmarks_only and not (
            self._inside_bookmarked_container()
        ):
            tracks = [
                track
                for track in tracks
                if int(track.id) in self._bookmarked_tracks
            ]
        if not tracks:
            self.show_empty(
                "Ничего не найдено"
                if self._search_query
                else "В закладках нет треков",
                "Попробуйте изменить запрос."
                if self._search_query
                else "Отметьте треки закладкой — они появятся здесь.",
            )
            self.total_label.setText(album.title)
            return
        if self._tiles_in_groups:
            self._notify_tracks_view(True)
            self.cover_page.set_tracks(tracks, self._bookmarked_tracks)
            self.cover_page.set_current(self.list.current_id)
            self.cover_page.set_playing(self.list._playing)
            self.stack.setCurrentWidget(self.cover_page)
            self.cover_page.update()
            self.cover_page.grid_view.scroll.viewport().update()
            self.stack.update()
            count = len(tracks)
            self.total_label.setText(
                f"{album.title} · {count} "
                f"{_plural(count, 'трек', 'трека', 'треков')}"
            )
            self.view_button.show()
            self.back_button.show()
            self._place_top_buttons()
            return
        self._notify_tracks_view(True)
        self.group_list.set_tracks(tracks, self.list.liked_callback)
        self.list.apply_state(self.group_list)
        self.list_stack.setCurrentWidget(self.group_list)
        self.stack.setCurrentWidget(self.list_page)
        count = len(tracks)
        self.total_label.setText(
            f"{album.title} · {count} "
            f"{_plural(count, 'трек', 'трека', 'треков')}"
        )
        self.view_button.show()
        self.back_button.show()
        self._place_top_buttons()

    def open_album(self, key: str) -> None:
        if key not in self._groups.albums:
            return
        self._nav_stack.append(("album", key))
        self.render()
        self._schedule_focus_current()

    def open_artist(self, key: str) -> None:
        if key not in self._groups.artists:
            return
        self._nav_stack.append(("artist", key))
        self.render()
        self._schedule_focus_current()

    def go_back(self) -> None:
        if not self._nav_stack:
            return
        self._nav_stack.pop()
        self.render()
        self._schedule_focus_current()

    def _open_view_menu(self) -> None:
        menu = make_popup_menu(self)
        for mode, label in (
            ("list", "Список"),
            ("cover", "Обложка"),
            ("albums", "Альбомы"),
            ("artists", "Исполнители"),
        ):
            action = menu.addAction(label)
            action.setCheckable(True)
            action.setChecked(mode == self._view_mode)
            action.triggered.connect(
                lambda _checked=False, value=mode: self._select_view(value)
            )
        menu.addSeparator()
        group_tiles = menu.addAction("Обложки в категориях")
        group_tiles.setCheckable(True)
        group_tiles.setChecked(self._tiles_in_groups)
        group_tiles.triggered.connect(self._toggle_tiles_in_groups)
        animated_covers = menu.addAction("Анимированная обложка")
        animated_covers.setCheckable(True)
        animated_covers.setChecked(self._animated_covers)
        animated_covers.triggered.connect(self._toggle_animated_covers)
        add_tile_size_submenu(menu, self._tile_target, self.set_tile_target)
        only_bookmarks = menu.addAction("Закладки")
        only_bookmarks.setCheckable(True)
        only_bookmarks.setChecked(self._bookmarks_only)
        only_bookmarks.triggered.connect(self._toggle_bookmarks_filter)
        clear_bookmarks = menu.addAction("Удалить все закладки")
        clear_bookmarks.setEnabled(
            bool(
                self._bookmarked_tracks
                or self._bookmarked_albums
                or self._bookmarked_artists
            )
        )
        clear_bookmarks.triggered.connect(self.clearBookmarksRequested.emit)
        menu.addSeparator()
        shuffle_orbit = menu.addAction("Перемешать всё в орбите")
        shuffle_orbit.setEnabled(
            bool(
                self._group_tracks
                or self.root_list.tracks
                or self._total_count
            )
        )
        shuffle_orbit.triggered.connect(
            lambda _checked=False: self.shuffleOrbitRequested.emit()
        )
        menu.exec(
            self.view_button.mapToGlobal(
                QPoint(0, self.view_button.height() + 4)
            )
        )

    def _toggle_tiles_in_groups(self, checked: bool) -> None:
        self.set_tiles_in_groups(checked, notify=True)

    def _toggle_animated_covers(self, checked: bool) -> None:
        self.set_animated_covers(checked, notify=True)

    def _toggle_bookmarks_filter(self, checked: bool) -> None:
        self.set_bookmarks_only(
            checked, notify=True, reset_to_root=bool(checked)
        )

    def _select_view(self, mode: str) -> None:
        self._nav_stack.clear()
        changed = mode != self._view_mode
        self._view_mode = mode
        self.render()
        self._schedule_focus_current(animated=False)
        if changed:
            self.viewChanged.emit(mode)

    # ------------------------------------------------------------------- data

    def set_total(self, count: int) -> None:
        self._total_count = max(0, int(count))
        if not self._nav_stack:
            self.total_label.setText(
                f"Всего треков: {self._total_count}"
                if self._total_count
                else ""
            )
            self._place_top_buttons()

    def show_loading(self, text: str = "Загрузка…") -> None:
        self._notify_tracks_view(False)
        self.loading_label.setText(text)
        self.stack.setCurrentWidget(self.loading_label)
        self.view_button.hide()
        self.back_button.hide()
        self.search_bar.hide()
        self.total_label.hide()
        self.total_label.clear()
        self.change_button.hide()
        self.refresh_button.hide()

    def show_list(self, animated: bool = True) -> None:
        # Счётчик, выбор папки и обновление появляются вместе со списком.
        self.total_label.show()
        self.change_button.show()
        self.refresh_button.show()
        if self._nav_stack:
            self.render()
            self._schedule_focus_current(animated=animated)
            return
        if self._view_mode == "list":
            self._render_list_root()
        else:
            self.render()
        self._schedule_focus_current(animated=animated)

    def show_empty(self, title: str, subtitle: str = "") -> None:
        self._notify_tracks_view(False)
        self.empty.update_text(title, subtitle)
        self.stack.setCurrentWidget(self.empty)
        self.view_button.show()
        self.back_button.setVisible(bool(self._nav_stack))
        self._place_top_buttons()
        self._schedule_top_buttons()

    def set_more(self, visible: bool) -> None:
        """Подгрузка идёт автоматически при прокрутке."""
        return

    # --------------------------------------------------------------- geometry

    def _schedule_top_buttons(self) -> None:
        self._top_timer.start()

    def _place_top_buttons(self) -> None:
        # Центр кнопки совпадает с левой гранью заголовков «Альбомы»
        # и «Исполнители».
        center = self.grid_page._left_inset + 10
        x = max(0, center - self.view_button.width() // 2)
        y = max(0, (self.top_bar.height() - self.view_button.height()) // 2)
        self.view_button.move(x, y)
        self.view_button.raise_()
        x += self.view_button.width() + 6
        if not self.back_button.isHidden():
            self.back_button.move(x, y)
            self.back_button.raise_()
            x += self.back_button.width() + 6
        self.search_bar.move(x, y)
        self.search_bar.raise_()
        right = max(0, self.top_bar.width() - 8)
        for button in (self.refresh_button, self.change_button):
            right -= button.width()
            button.move(right, y)
            button.raise_()
            right -= 6
        chrome = self.search_bar.chrome_width
        hard_available = max(0, right - 6 - x - chrome)
        label_text = self.total_label.text().strip()
        if label_text:
            label_width = self.total_label.fontMetrics().horizontalAdvance(
                label_text
            )
            safe_left = (
                self.top_bar.width() // 2 - label_width // 2 - 14
            )
            available = min(
                hard_available, max(0, safe_left - x - chrome)
            )
        else:
            available = min(210, hard_available)
        self.search_bar.set_max_width(available)
        self.search_bar.setVisible(not self.view_button.isHidden())

    def resizeEvent(self, event) -> None:  # noqa: N802, ANN001
        super().resizeEvent(event)
        self._place_top_buttons()

    def showEvent(self, event) -> None:  # noqa: N802, ANN001
        super().showEvent(event)
        self._schedule_top_buttons()


class AlbumTrackTile(QWidget):
    """Плитка трека внутри альбома."""

    clicked = Signal(object)

    def __init__(
        self,
        loader: CoverLoader,
        track,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.track = track
        self._width = 190
        self._current = False
        self._playing = False
        self.setObjectName("trackCoverCard")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFixedWidth(self._width)
        self.setFixedHeight(self._width + 64)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        self.cover_holder = QWidget(self)
        self.cover_holder.setAttribute(
            Qt.WidgetAttribute.WA_TransparentForMouseEvents, True
        )
        self.cover = CoverView(
            loader, self._cover_side(), 14, self.cover_holder
        )
        self.cover.setAttribute(
            Qt.WidgetAttribute.WA_TransparentForMouseEvents, True
        )
        self.play_glyph = RowPlayGlyph(self.cover)
        self._place_cover()
        layout.addWidget(
            self.cover_holder, 0, Qt.AlignmentFlag.AlignHCenter
        )

        text = QWidget(self)
        text.setAttribute(
            Qt.WidgetAttribute.WA_TransparentForMouseEvents, True
        )
        text_layout = QVBoxLayout(text)
        text_layout.setContentsMargins(10, 8, 10, 4)
        text_layout.setSpacing(4)
        self.title_label = ElidedLabel(
            track_title(track), text
        )
        self.title_label.setObjectName("albumCardTitle")
        self.meta_label = ElidedLabel(
            track_artists(track), text
        )
        self.meta_label.setObjectName("albumCardMeta")
        text_layout.addWidget(self.title_label)
        text_layout.addWidget(self.meta_label)
        layout.addWidget(text)

        self.cover.set_url(cover_url(track, "300x300"), "300x300")
        self._sync_glyph()

    def _cover_side(self) -> int:
        return max(64, self._width - 20)

    def set_tile_width(self, width: int) -> None:
        width = max(120, int(width))
        if width == self._width:
            return
        self._width = width
        self.setFixedWidth(width)
        self.setFixedHeight(width + 64)
        self._place_cover()

    def _place_cover(self) -> None:
        side = self._cover_side()
        self.cover_holder.setFixedSize(self._width, self._width)
        self.cover.setFixedSize(side, side)
        offset = (self._width - side) // 2
        self.cover.move(offset, offset)
        self.play_glyph.move(
            (side - self.play_glyph.width()) // 2,
            (side - self.play_glyph.height()) // 2,
        )
        self.play_glyph.raise_()

    def _sync_glyph(self) -> None:
        if self._current or self.underMouse():
            self.play_glyph.set_playing(
                self._current and self._playing
            )
            self.play_glyph.show()
            self.play_glyph.raise_()
        else:
            self.play_glyph.hide()

    def set_current(self, current: bool) -> None:
        current = bool(current)
        if current == self._current:
            return
        self._current = current
        self.setProperty("current", "true" if current else "false")
        self.title_label.setProperty(
            "current", "true" if current else "false"
        )
        restyle(self)
        restyle(self.title_label)
        self._sync_glyph()

    def set_playing(self, playing: bool) -> None:
        self._playing = bool(playing)
        self._sync_glyph()

    def enterEvent(self, event) -> None:  # noqa: N802, ANN001
        self._sync_glyph()
        super().enterEvent(event)

    def leaveEvent(self, event) -> None:  # noqa: N802, ANN001
        self._sync_glyph()
        super().leaveEvent(event)

    def mousePressEvent(self, event) -> None:  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton:
            self.clicked.emit(self.track)
        super().mousePressEvent(event)


class AlbumPage(QWidget):
    """Страница альбома: крупная обложка, информация и треки."""

    backRequested = Signal()
    allAlbumsRequested = Signal(int)

    def __init__(
        self, loader: CoverLoader, parent: QWidget | None = None
    ) -> None:
        super().__init__(parent)
        self._cover_side = 180
        self._artist_id = 0
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 6, 0, 0)
        layout.setSpacing(8)

        self.loading = QLabel("Загружаем альбом…", self)
        self.loading.setObjectName("loadingLabel")
        self.loading.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.addWidget(self.loading, 1)

        self.scroll = QScrollArea(self)
        self.scroll.setObjectName("albumScroll")
        self.scroll.setWidgetResizable(True)
        self.scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.scroll.setHorizontalScrollBarPolicy(
            Qt.ScrollBarPolicy.ScrollBarAlwaysOff
        )
        self.scroll.setVerticalScrollBarPolicy(
            Qt.ScrollBarPolicy.ScrollBarAsNeeded
        )
        self.scroll.setVerticalScrollBar(RoundedScrollBar(self.scroll))
        self.scroll.setAttribute(
            Qt.WidgetAttribute.WA_TranslucentBackground, True
        )
        self.scroll.viewport().setAutoFillBackground(False)
        self.content = QWidget(self.scroll)
        self.content.setObjectName("albumScrollContent")
        self.content_layout = QVBoxLayout(self.content)
        content_layout = self.content_layout
        content_layout.setContentsMargins(0, 10, 8, 0)
        content_layout.setSpacing(22)

        header = QWidget(self.content)
        self.header = header
        header_layout = QHBoxLayout(header)
        self.header_layout = header_layout
        header_layout.setContentsMargins(0, 0, 0, 0)
        header_layout.setSpacing(0)
        self.cover = CoverView(loader, 180, 18, header)
        self.all_albums_button = text_button("Все альбомы", "linkButton")
        self.all_albums_button.setCursor(
            Qt.CursorShape.PointingHandCursor
        )
        self.all_albums_button.clicked.connect(self._on_all_albums)
        self.all_albums_button.hide()

        header_layout.addWidget(
            self.cover, 0, Qt.AlignmentFlag.AlignTop
        )
        header_layout.addSpacing(18)

        info = QVBoxLayout()
        info.setContentsMargins(0, 0, 0, 0)
        info.setSpacing(6)
        self.title_label = QLabel("", header)
        self.title_label.setObjectName("albumTitle")
        self.title_label.setWordWrap(True)
        self.artist_label = QLabel("", header)
        self.artist_label.setObjectName("albumArtist")
        self.artist_label.setWordWrap(True)
        self.meta_label = QLabel("", header)
        self.meta_label.setObjectName("albumMeta")
        info.addWidget(self.title_label)
        info.addWidget(self.artist_label)
        info.addWidget(self.meta_label)
        info.addStretch(2)
        info.addWidget(
            self.all_albums_button, 0, Qt.AlignmentFlag.AlignLeft
        )
        info.addSpacing(70)
        info.addStretch(1)
        header_layout.addLayout(info, 1)
        content_layout.addWidget(header)

        self.list = TrackList(
            loader,
            self.content,
            large=True,
            columns=2,
            show_number=True,
            number_from_start=True,
        )
        self.list.setVerticalScrollBarPolicy(
            Qt.ScrollBarPolicy.ScrollBarAlwaysOff
        )
        self.list.setHorizontalScrollBarPolicy(
            Qt.ScrollBarPolicy.ScrollBarAlwaysOff
        )
        self.list.viewport().installEventFilter(self)
        self.list.installEventFilter(self)
        content_layout.addWidget(self.list)
        content_layout.addStretch(1)
        self.scroll.setWidget(self.content)
        self.scroll.verticalScrollBar().valueChanged.connect(
            lambda _value: self._update_list_view()
        )
        self._wheel_scroller = SmoothWheelScroller(self.scroll, 96)
        layout.addWidget(self.scroll, 1)
        self.scroll.hide()

    def show_loading(self, text: str = "Загружаем альбом…") -> None:
        self.title_label.setText("")
        self.artist_label.setText("")
        self.meta_label.setText("")
        self.cover.set_url("")
        self._artist_id = 0
        self.all_albums_button.hide()
        self.scroll.hide()
        self.loading.setText(text)
        self.loading.show()

    def show_error(self, message: str) -> None:
        self.scroll.hide()
        self.loading.setText(message)
        self.loading.show()

    def set_album(
        self, album, tracks: list[Track], liked
    ) -> None:
        title = str(getattr(album, "title", "") or "Альбом")
        names: list[str] = []
        for artist in getattr(album, "artists", None) or []:
            name = str(getattr(artist, "name", "") or "")
            if name:
                names.append(name)
        if not names and tracks:
            names = [a.name for a in (tracks[0].artists or []) if a.name]
        artist = ", ".join(names) or "Неизвестный исполнитель"
        year = int(getattr(album, "year", 0) or 0)
        count = len(tracks)
        meta: list[str] = []
        if year:
            meta.append(str(year))
        meta.append(f"{count} {_plural(count, 'трек', 'трека', 'треков')}")
        self.title_label.setText(title)
        self.artist_label.setText(artist)
        self.meta_label.setText(" · ".join(meta))

        artist_id = 0
        for entry in getattr(album, "artists", None) or []:
            try:
                artist_id = int(getattr(entry, "id", 0) or 0)
            except (TypeError, ValueError):
                artist_id = 0
            if artist_id > 0:
                break
        if artist_id <= 0 and tracks:
            for entry in tracks[0].artists or []:
                try:
                    artist_id = int(getattr(entry, "id", 0) or 0)
                except (TypeError, ValueError):
                    artist_id = 0
                if artist_id > 0:
                    break
        self._artist_id = artist_id
        self.all_albums_button.setVisible(artist_id > 0)

        cover_url = ""
        try:
            cover_url = album.get_cover_url("600x600") or ""
        except Exception:  # noqa: BLE001
            cover_url = ""
        if not cover_url and tracks:
            try:
                cover_url = track_cover_url(tracks[0], "600x600")
            except Exception:  # noqa: BLE001
                cover_url = ""
        self.cover.set_url(cover_url, "600x600")

        self.list.set_external_view(
            0, self.scroll.viewport().height()
        )
        self.list.set_tracks(tracks, liked)
        self.list.fit_to_content()
        self.loading.hide()
        self.scroll.show()
        self.scroll.verticalScrollBar().setValue(0)
        QTimer.singleShot(0, self._update_list_view)
        QTimer.singleShot(50, self._update_list_view)

    def _update_list_view(self) -> None:
        if not self.list.isVisible():
            return
        top = self.list.mapTo(self.content, QPoint(0, 0)).y()
        outer = self.scroll.verticalScrollBar().value()
        self.list.set_external_view(
            outer - top, self.scroll.viewport().height()
        )

    def _resize_list(self) -> None:
        if not self.scroll.isVisible():
            return
        self.list.fit_to_content()
        self._update_list_view()

    def showEvent(self, event) -> None:  # noqa: N802, ANN001
        super().showEvent(event)
        QTimer.singleShot(0, self._update_list_view)

    def resizeEvent(self, event) -> None:  # noqa: N802, ANN001
        super().resizeEvent(event)
        QTimer.singleShot(120, self._resize_list)

    def set_available_height(self, height: int) -> None:
        side = max(150, min(200, int(height) - 140))
        if side == self._cover_side:
            return
        self._cover_side = side
        self.cover.setFixedSize(side, side)

    def _on_all_albums(self) -> None:
        if self._artist_id > 0:
            self.allAlbumsRequested.emit(self._artist_id)

    def eventFilter(self, obj, event) -> bool:  # noqa: N802, ANN001
        if (
            event.type() == QEvent.Type.Wheel
            and obj in (self.list, self.list.viewport())
        ):
            QApplication.sendEvent(self.scroll.viewport(), event)
            return True
        return super().eventFilter(obj, event)

    def set_playing(self, track_id: int | None) -> None:
        self.list.set_playing(track_id)

    def set_play_state(self, playing: bool) -> None:
        self.list.set_play_state(playing)

    def reveal_track(self, track_id: int) -> None:
        row = self.list.row_for(track_id)
        if row is None:
            return
        item = None
        for index in range(self.list.count()):
            candidate = self.list.item(index)
            if self.list.itemWidget(candidate) is row:
                item = candidate
                break
        if item is None:
            return
        rect = self.list.visualItemRect(item)
        base = self.list.viewport().mapTo(self.content, QPoint(0, 0))
        top = base.y() + rect.top()
        bottom = base.y() + rect.bottom()
        bar = self.scroll.verticalScrollBar()
        viewport = self.scroll.viewport().height()
        value = bar.value()
        if top >= value and bottom <= value + viewport:
            return
        target = top - (viewport - rect.height()) // 2
        bar.setValue(max(0, min(bar.maximum(), target)))


class AlbumCard(QWidget):
    """Плитка альбома: обложка, название, год и число треков."""

    clicked = Signal(int)
    downloadRequested = Signal(int)

    def __init__(
        self,
        loader: CoverLoader,
        album,
        parent: QWidget | None = None,
        *,
        compact: bool = False,
    ) -> None:
        super().__init__(parent)
        self._album = album
        self._album_id = int(getattr(album, "id", 0) or 0)
        self._downloaded = False
        self._downloading = False
        self._active = False
        self.setObjectName("albumCard")
        self.setProperty("active", "false")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self._width = 170
        self.setFixedWidth(self._width)
        self.setFixedHeight(self._width + 74)
        self.setSizePolicy(
            QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed
        )
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)

        self.cover_holder = QWidget(self)
        self.cover_holder.setAttribute(
            Qt.WidgetAttribute.WA_TransparentForMouseEvents, True
        )
        self.cover_holder.setFixedSize(self._width, self._width)
        self.cover = CoverView(
            loader, self._cover_side(False), 14, self.cover_holder
        )
        self.cover.setAttribute(
            Qt.WidgetAttribute.WA_TransparentForMouseEvents, True
        )
        self.play_bars = PlayingBars(self.cover)
        self._place_cover(False)
        cover_url = ""
        try:
            cover_url = album.get_cover_url("200x200") or ""
        except Exception:  # noqa: BLE001
            cover_url = ""
        self.cover.set_url(cover_url, "200x200")
        layout.addWidget(
            self.cover_holder, 0, Qt.AlignmentFlag.AlignHCenter
        )

        text = QWidget(self)
        text.setAttribute(
            Qt.WidgetAttribute.WA_TransparentForMouseEvents, True
        )
        text_layout = QVBoxLayout(text)
        text_layout.setContentsMargins(10, 10, 10, 6)
        text_layout.setSpacing(6)
        self.title_label = QLabel(
            str(getattr(album, "title", "") or "Альбом"), text
        )
        self.title_label.setObjectName("albumCardTitle")
        self.title_label.setWordWrap(True)
        self.title_label.setAttribute(
            Qt.WidgetAttribute.WA_TransparentForMouseEvents, True
        )
        self.meta_label = QLabel("", text)
        self.meta_label.setObjectName("albumCardMeta")
        self.meta_label.setAttribute(
            Qt.WidgetAttribute.WA_TransparentForMouseEvents, True
        )
        parts: list[str] = []
        year = int(getattr(album, "year", 0) or 0)
        if year:
            parts.append(str(year))
        count = int(getattr(album, "track_count", 0) or 0)
        if count <= 0:
            for volume in getattr(album, "volumes", None) or []:
                count += len(getattr(volume, "tracks", None) or [])
        if count > 0:
            parts.append(
                f"{count} {_plural(count, 'трек', 'трека', 'треков')}"
            )
        self.meta_label.setText(" · ".join(parts))
        text_layout.addWidget(self.title_label)
        text_layout.addWidget(self.meta_label)
        if compact:
            self.meta_label.hide()
        layout.addWidget(text)

        self.download_button = RowActionButton(
            "download", 26, self
        )
        self.download_button.clicked.connect(self._request_download)
        self._place_download_button()

    @property
    def album_id(self) -> int:
        return self._album_id

    def _request_download(self) -> None:
        if not self._downloaded and not self._downloading:
            self.downloadRequested.emit(self._album_id)

    def _place_download_button(self) -> None:
        side = self.download_button.width()
        self.download_button.move(
            max(0, self.width() - 10 - side),
            max(0, self.height() - 32),
        )
        self.download_button.raise_()

    def resizeEvent(self, event) -> None:  # noqa: N802, ANN001
        super().resizeEvent(event)
        self._place_download_button()

    def set_downloaded(self, downloaded: bool) -> None:
        self._downloaded = bool(downloaded)
        self._refresh_download_button()

    def set_downloading(self, downloading: bool) -> None:
        self._downloading = bool(downloading)
        self._refresh_download_button()

    def _refresh_download_button(self) -> None:
        enabled = not self._downloaded and not self._downloading
        self.download_button.setEnabled(enabled)
        self.download_button.set_on(self._downloaded)
        self.download_button.setCursor(
            Qt.CursorShape.PointingHandCursor
            if enabled
            else Qt.CursorShape.ArrowCursor
        )

    def _cover_side(self, hover: bool = False) -> int:
        # Обложка не меняет размер при наведении: выделяется плитка,
        # а рамка вокруг обложки остаётся одинаковой.
        return max(64, self._width - 20)

    def set_tile_width(self, width: int) -> None:
        width = max(120, min(TILE_MAX, int(width)))
        if width == self._width:
            return
        self._width = width
        self.setFixedWidth(width)
        self.setFixedHeight(width + 74)
        self.cover_holder.setFixedSize(width, width)
        self._place_cover(False)

    def _place_cover(self, hover: bool) -> None:
        side = self._cover_side(hover)
        offset = (self._width - side) // 2
        top = (self._width - side) // 2
        self.cover.setFixedSize(side, side)
        self.cover.move(offset, top)
        self.play_bars.move(
            (side - self.play_bars.width()) // 2,
            (side - self.play_bars.height()) // 2,
        )
        self.play_bars.raise_()

    def set_playing(self, playing: bool) -> None:
        self.play_bars.set_active(bool(playing))

    def set_active(self, active: bool) -> None:
        active = bool(active)
        if self._active == active:
            return
        self._active = active
        self.setProperty("active", "true" if active else "false")
        restyle(self)

    def enterEvent(self, event) -> None:  # noqa: N802, ANN001
        self._place_cover(True)
        super().enterEvent(event)

    def leaveEvent(self, event) -> None:  # noqa: N802, ANN001
        self._place_cover(False)
        super().leaveEvent(event)

    def mousePressEvent(self, event) -> None:  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton:
            if self.download_button.geometry().contains(
                event.position().toPoint()
            ):
                event.accept()
                return
            self.clicked.emit(self._album_id)
        super().mousePressEvent(event)


class AlbumRow(QWidget):
    """Строка альбома для вида «Списком»."""

    clicked = Signal(int)
    downloadRequested = Signal(int)

    def __init__(
        self,
        loader: CoverLoader,
        album,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._album = album
        self._album_id = int(getattr(album, "id", 0) or 0)
        self._downloaded = False
        self._downloading = False
        self.setObjectName("trackRow")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)

        layout = QHBoxLayout(self)
        layout.setContentsMargins(12, 6, 12, 6)
        layout.setSpacing(12)
        self.cover = CoverView(loader, 46, 9, self)
        self.cover.setAttribute(
            Qt.WidgetAttribute.WA_TransparentForMouseEvents, True
        )
        layout.addWidget(self.cover)

        text = QVBoxLayout()
        text.setContentsMargins(0, 0, 0, 0)
        text.setSpacing(2)
        self.title_label = ElidedLabel(
            str(getattr(album, "title", "") or "Альбом"), self
        )
        self.title_label.setObjectName("trackTitle")
        self.meta_label = ElidedLabel("", self)
        self.meta_label.setObjectName("trackMeta")
        text.addWidget(self.title_label)
        text.addWidget(self.meta_label)
        layout.addLayout(text, 1)

        self.download_button = RowActionButton("download", 26, self)
        self.download_button.clicked.connect(self._request_download)
        layout.addWidget(self.download_button)

        year = int(getattr(album, "year", 0) or 0)
        count = int(getattr(album, "track_count", 0) or 0)
        if count <= 0:
            for volume in getattr(album, "volumes", None) or []:
                count += len(getattr(volume, "tracks", None) or [])
        parts: list[str] = []
        if year:
            parts.append(str(year))
        if count > 0:
            parts.append(
                f"{count} {_plural(count, 'трек', 'трека', 'треков')}"
            )
        self.meta_label.setText(" · ".join(parts))
        cover_url = ""
        try:
            cover_url = album.get_cover_url("200x200") or ""
        except Exception:  # noqa: BLE001
            cover_url = ""
        self.cover.set_url(cover_url, "200x200")

    @property
    def album_id(self) -> int:
        return self._album_id

    def set_tile_width(self, width: int) -> None:
        self.setFixedWidth(max(120, int(width)))

    def _request_download(self) -> None:
        if not self._downloaded and not self._downloading:
            self.downloadRequested.emit(self._album_id)

    def set_downloaded(self, downloaded: bool) -> None:
        self._downloaded = bool(downloaded)
        self._refresh_download_button()

    def set_downloading(self, downloading: bool) -> None:
        self._downloading = bool(downloading)
        self._refresh_download_button()

    def _refresh_download_button(self) -> None:
        enabled = not self._downloaded and not self._downloading
        self.download_button.setEnabled(enabled)
        self.download_button.set_on(self._downloaded)
        self.download_button.setCursor(
            Qt.CursorShape.PointingHandCursor
            if enabled
            else Qt.CursorShape.ArrowCursor
        )

    def mousePressEvent(self, event) -> None:  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton:
            if self.download_button.geometry().contains(
                event.position().toPoint()
            ):
                event.accept()
                return
            self.clicked.emit(self._album_id)
        super().mousePressEvent(event)


class AlbumsPage(QWidget):
    """Страница «Все альбомы»: список или плитка обложек исполнителя."""

    backRequested = Signal()
    albumRequested = Signal(int)
    downloadRequested = Signal(int)

    def __init__(
        self,
        loader: CoverLoader,
        settings=None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._loader = loader
        self._settings = settings
        self._albums: list = []
        self._downloaded_album_ids: set[int] = set()
        self._downloading_ids: set[int] = set()
        self._playing_album_id = 0
        self._playing = False
        self._view_mode = "cover"
        self._tile_target = max(
            LAZY_TILE_MIN,
            min(
                LAZY_TILE_MAX,
                int(getattr(settings, "albums_tile_size", LAZY_TILE_TARGET)),
            ),
        )
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 5, 0, 0)
        layout.setSpacing(22)

        top = QHBoxLayout()
        top.setContentsMargins(0, 0, 0, 0)
        top.setSpacing(14)
        titles = QVBoxLayout()
        titles.setContentsMargins(0, 0, 0, 0)
        titles.setSpacing(2)
        self.title_label = QLabel("Все альбомы", self)
        self.title_label.setObjectName("albumsTitle")
        self.subtitle = QLabel("", self)
        self.subtitle.setObjectName("albumArtist")
        titles.addWidget(self.title_label)
        titles.addWidget(self.subtitle)
        titles.addSpacing(4)
        titles.addStretch(1)
        top.addLayout(titles, 1)
        self.view_button = RoundButton(
            "more",
            42,
            "Вид «Всех альбомов»",
            style="bare",
            parent=self,
        )
        self.view_button.clicked.connect(self._open_view_menu)
        top.addWidget(
            self.view_button, 0, Qt.AlignmentFlag.AlignTop
        )
        layout.addLayout(top)

        self.loading = QLabel("Загружаем альбомы…", self)
        self.loading.setObjectName("loadingLabel")
        self.loading.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.addWidget(self.loading, 1)

        self.grid = LazyTileGrid(
            self,
            left_inset=0,
            right_inset=8,
            gap=14,
            scroll_name="albumsScroll",
            content_name="albumsScrollContent",
        )
        self.scroll = self.grid.scroll
        self.content = self.grid.content
        layout.addWidget(self.grid, 1)
        self.grid.hide()

    def _make_cover(self, album, parent: QWidget) -> AlbumCard:
        card = AlbumCard(self._loader, album, parent)
        self._bind_card(card, album)
        return card

    def _make_compact(self, album, parent: QWidget) -> AlbumCard:
        card = AlbumCard(self._loader, album, parent, compact=True)
        self._bind_card(card, album)
        return card

    def _make_row(self, album, parent: QWidget) -> AlbumRow:
        row = AlbumRow(self._loader, album, parent)
        self._bind_card(row, album)
        return row

    def _bind_card(self, card, album) -> None:
        album_id = int(getattr(album, "id", 0) or 0)
        card.clicked.connect(self.albumRequested.emit)
        card.downloadRequested.connect(self.downloadRequested.emit)
        card.set_downloaded(album_id in self._downloaded_album_ids)
        card.set_downloading(album_id in self._downloading_ids)
        if hasattr(card, "set_active"):
            card.set_active(album_id == self._playing_album_id)
        card.set_playing(
            bool(self._playing) and album_id == self._playing_album_id
        )

    def _refresh_grid(self, reset_scroll: bool = False) -> None:
        self.grid.set_columns_override(None)
        self.grid.set_fixed_tile_height(None)
        self.grid.set_tile_target(self._tile_target)
        self.grid.set_items(
            self._albums,
            self._make_cover,
            reset_scroll=reset_scroll,
        )

    def set_tile_size(self, value: int) -> None:
        value = max(LAZY_TILE_MIN, min(LAZY_TILE_MAX, int(value)))
        if value == self._tile_target:
            return
        self._tile_target = value
        if self._settings is not None:
            self._settings.albums_tile_size = value
        self.grid.set_tile_target(value)
        if self._playing_album_id > 0:
            album_id = self._playing_album_id
            self.center_album(album_id, animated=False)
            QTimer.singleShot(
                0,
                lambda: self.center_album(album_id, animated=False),
            )

    def _open_view_menu(self) -> None:
        menu = make_popup_menu(self)
        add_tile_size_submenu(
            menu,
            self._tile_target,
            self.set_tile_size,
            title="Размер обложки",
            open_left=True,
        )
        hint = menu.sizeHint()
        button = self.view_button
        point = button.mapToGlobal(
            QPoint(button.width(), button.height() + 4)
        )
        window = self.window()
        bounds = QRect(
            window.mapToGlobal(QPoint(0, 0)), window.size()
        ).adjusted(8, 8, -8, -8)
        x = point.x() - hint.width()
        y = point.y()
        x = max(
            bounds.left(),
            min(bounds.left() + bounds.width() - hint.width(), x),
        )
        y = max(
            bounds.top(),
            min(bounds.top() + bounds.height() - hint.height(), y),
        )
        menu.exec(QPoint(x, y))

    def show_loading(self, text: str = "Загружаем альбомы…") -> None:
        self.subtitle.setText("")
        self.grid.hide()
        self.loading.setText(text)
        self.loading.show()

    def show_error(self, message: str) -> None:
        self.grid.hide()
        self.loading.setText(message)
        self.loading.show()

    def set_albums(self, albums: list) -> None:
        self._albums = list(albums or [])
        names: list[str] = []
        for album in albums[:1]:
            for artist in getattr(album, "artists", None) or []:
                name = str(getattr(artist, "name", "") or "")
                if name and name not in names:
                    names.append(name)
        self.subtitle.setText(", ".join(names))
        self.loading.hide()
        self.grid.show()
        self._refresh_grid(reset_scroll=True)

    @property
    def albums(self) -> list:
        return list(self._albums)

    def set_playback(self, album_id: int | None, playing: bool) -> None:
        self._playing_album_id = int(album_id or 0)
        self._playing = bool(playing)
        cards = self._materialized()
        for card in cards:
            active = (
                int(getattr(card, "album_id", 0) or 0)
                == self._playing_album_id
            )
            if hasattr(card, "set_active"):
                card.set_active(active)
            card.set_playing(self._playing and active)
        logger.info(
            "albums playback: id=%s playing=%s cards=%s active=%s",
            self._playing_album_id,
            self._playing,
            len(cards),
            [
                int(getattr(card, "album_id", 0) or 0)
                for card in cards
                if getattr(card, "play_bars", None) is not None
                and card.play_bars._active
            ],
        )

    def center_album(
        self, album_id: int, animated: bool = False
    ) -> None:
        album_id = int(album_id)
        for index, album in enumerate(self._albums):
            if int(getattr(album, "id", 0) or 0) == album_id:
                self.grid.scroll_to_index(index, animated=animated)
                return

    @property
    def _cards(self):
        """Совместимость со старым тестом: готовые карточки альбомов."""
        return self._materialized()

    def album_title(self, album_id: int) -> str:
        album_id = int(album_id)
        for album in self._albums:
            if int(getattr(album, "id", 0) or 0) == album_id:
                return str(getattr(album, "title", "") or "")
        return ""

    def _materialized(self):
        return self.grid.materialized_cards()

    def set_downloaded_album_ids(self, ids) -> None:
        self._downloaded_album_ids = {
            int(value) for value in (ids or [])
        }
        for card in self._materialized():
            album_id = int(getattr(card, "album_id", 0) or 0)
            card.set_downloaded(
                album_id in self._downloaded_album_ids
            )

    def set_album_downloading(
        self, album_id: int, downloading: bool
    ) -> None:
        album_id = int(album_id)
        if downloading:
            self._downloading_ids.add(album_id)
        else:
            self._downloading_ids.discard(album_id)
        for card in self._materialized():
            if int(getattr(card, "album_id", 0) or 0) == album_id:
                card.set_downloading(downloading)

    def mark_album_downloaded(self, album_id: int) -> None:
        album_id = int(album_id)
        self._downloaded_album_ids.add(album_id)
        self._downloading_ids.discard(album_id)
        for card in self._materialized():
            if int(getattr(card, "album_id", 0) or 0) == album_id:
                card.set_downloading(False)
                card.set_downloaded(True)

    def reset_album_download(self, album_id: int) -> None:
        album_id = int(album_id)
        self._downloading_ids.discard(album_id)
        for card in self._materialized():
            if int(getattr(card, "album_id", 0) or 0) == album_id:
                card.set_downloading(False)
                card.set_downloaded(
                    album_id in self._downloaded_album_ids
                )


def _continuous_playback_for(page: QWidget) -> bool:
    """Играет ли трек, который не должен сбрасываться при смене вкладки."""
    player = getattr(page, "player", None)
    current = getattr(page, "_current", None) or getattr(
        page, "_audio_track", None
    )
    local_orbit_paused = bool(
        getattr(page, "_local_orbit_active", False)
        and getattr(page, "_play_context", None) == "local"
    )
    return bool(
        current is not None
        and (
            (
                getattr(page, "_player_context", None) is not None
                and bool(getattr(player, "has_source", False))
            )
            or local_orbit_paused
            or getattr(page, "_loading_track_id", None) is not None
        )
    )


def _sync_global_playback_for(page: QWidget) -> None:
    radio_page = getattr(page, "radio_page", None)
    setter = getattr(radio_page, "set_global_playback_active", None)
    if setter is not None:
        # У каждой вкладки свой плеер: звучащий в фоне трек не должен
        # принудительно показывать плеер на других вкладках.
        setter(False)


def _audio_context_visible_for(page: QWidget) -> bool:
    """Звучит трек той вкладки, которая сейчас открыта."""
    return bool(
        getattr(page, "_audio_track", None) is not None
        and getattr(page, "_audio_context", None) is not None
        and (
            getattr(page, "_player_context", None) is not None
            or getattr(page, "_background_load", False)
        )
        and getattr(page, "_play_context", None)
        == getattr(page, "_audio_context", None)
    )


def _local_track_file_exists(track) -> bool:  # noqa: ANN001
    raw = getattr(track, "path", None)
    if raw is None:
        return False
    try:
        return Path(raw).is_file()
    except (OSError, TypeError, ValueError):
        return False


def _track_path_key(track) -> str:  # noqa: ANN001
    raw = getattr(track, "path", None)
    if raw is None:
        return ""
    try:
        return str(Path(raw)).casefold()
    except (OSError, TypeError, ValueError):
        return ""


def _track_folder_key(track) -> str:  # noqa: ANN001
    raw = getattr(track, "folder", None)
    if raw is None:
        return ""
    try:
        return str(Path(raw)).casefold()
    except (OSError, TypeError, ValueError):
        return ""


def _same_local_track(first, second) -> bool:  # noqa: ANN001
    """Один и тот же локальный файл (с учётом CUE-сегмента)."""
    if first is None or second is None:
        return False
    path_a = _track_path_key(first)
    path_b = _track_path_key(second)
    if path_a and path_b:
        if path_a != path_b:
            return False
        cue_a = bool(getattr(first, "is_cue_segment", False))
        cue_b = bool(getattr(second, "is_cue_segment", False))
        if cue_a != cue_b:
            return False
        if cue_a:
            return int(
                getattr(first, "cue_start_ms", 0) or 0
            ) == int(getattr(second, "cue_start_ms", 0) or 0)
        return True
    try:
        return int(first.id) == int(second.id)
    except (AttributeError, TypeError, ValueError):
        return first is second


def _push_local_shuffle_history(stack: list, track) -> None:  # noqa: ANN001
    if track is None:
        return
    if stack and _same_local_track(stack[-1], track):
        return
    stack.append(track)
    if len(stack) > 1000:
        del stack[:-1000]


def _resolve_local_shuffle_history(
    pool: list, saved, extra=()  # noqa: ANN001
):  # noqa: ANN001
    if saved is None:
        return None
    for item in pool:
        if _same_local_track(item, saved):
            return item
    for item in extra:
        if _same_local_track(item, saved):
            return item
    return saved


def _scanned_track_signature(track) -> tuple:  # noqa: ANN001
    artists = getattr(track, "artists", None) or []
    albums = getattr(track, "albums", None) or []
    return (
        _track_folder_key(track),
        int(getattr(track, "duration_ms", 0) or 0),
        int(getattr(track, "track_number", 0) or 0),
        str(getattr(artists[0], "name", "") if artists else "").casefold(),
        str(getattr(albums[0], "title", "") if albums else "").casefold(),
    )


def _match_scanned_track(  # noqa: ANN001
    old, tracks, used: set[int] | None = None
):
    """Находит трек из свежего сканирования, даже если файл переименован."""
    if old is None:
        return None
    used = used or set()
    key = _track_path_key(old)
    if key:
        for item in tracks:
            if id(item) not in used and _track_path_key(item) == key:
                return item
    signature = _scanned_track_signature(old)
    candidates = [
        item
        for item in tracks
        if id(item) not in used and _scanned_track_signature(item) == signature
    ]
    if len(candidates) == 1:
        return candidates[0]
    # Ренейм мог изменить и исполнителя в имени файла, тогда сверяем
    # длительность и номер трека в той же папке.
    folder = _track_folder_key(old)
    duration = int(getattr(old, "duration_ms", 0) or 0)
    number = int(getattr(old, "track_number", 0) or 0)
    loose = [
        item
        for item in tracks
        if id(item) not in used
        and _track_folder_key(item) == folder
        and int(getattr(item, "duration_ms", 0) or 0) == duration
        and (number <= 0 or int(getattr(item, "track_number", 0) or 0) == number)
    ]
    if len(loose) == 1:
        return loose[0]
    return None


def _cue_target_for_position(track, tracks, position: int):  # noqa: ANN001
    """CUE-трек того же файла, в который попадает позиция шкалы."""
    key = _track_path_key(track)
    if not key:
        return None
    candidates = [
        item
        for item in tracks
        if getattr(item, "is_cue_segment", False)
        and _track_path_key(item) == key
    ]
    if not candidates:
        return None
    candidates.sort(
        key=lambda item: int(getattr(item, "cue_start_ms", 0) or 0)
    )
    position = max(0, int(position))
    for item in candidates:
        start = int(getattr(item, "cue_start_ms", 0) or 0)
        end = int(getattr(item, "cue_end_ms", 0) or 0)
        if start <= position < end:
            return item
    for item in candidates:
        if position < int(getattr(item, "cue_start_ms", 0) or 0):
            return item
    return candidates[-1]


def _track_source_available(track) -> bool:  # noqa: ANN001
    if str(getattr(track, "stream_url", "") or "").strip():
        return True
    return _local_track_file_exists(track)


def _shuffle_in_likes_view_for(page: QWidget) -> bool:
    """Перемешанная из «Звёзд» орбита показана во вкладке «Звёзды»."""
    orbit_active = bool(
        getattr(page, "_orbit_shuffle_active", False)
        or getattr(page, "_orbit_shuffle_pool", None)
        or (
            getattr(page, "offline", False)
            and getattr(page, "_audio_context", None) == "wave"
        )
    )
    return bool(
        not getattr(page, "_likes_shuffle", False)
        and orbit_active
        and getattr(page, "_mode", None) == "likes"
        and getattr(page, "_play_context", None) == "likes"
        and getattr(page, "_audio_context", None) == "wave"
        and getattr(page, "_audio_track", None) is not None
    )


def _stars_orbit_attached_for(page: QWidget) -> bool:
    """«Звёзды» сейчас являются источником играющей орбиты."""
    if getattr(page, "_audio_context", None) != "wave":
        return False
    if getattr(page, "_audio_track", None) is None:
        return False
    return bool(
        getattr(page, "_orbit_shuffle_active", False)
        or getattr(page, "_orbit_shuffle_pool", None)
        or getattr(page, "offline", False)
    )


def _stars_orbit_playback_for(page: QWidget) -> bool:
    """Сейчас звучит трек онлайн-орбиты, собранной из «Звёзд»."""
    if getattr(page, "_audio_context", None) != "wave":
        return False
    if getattr(page, "_audio_track", None) is None:
        return False
    player = getattr(page, "player", None)
    if not bool(getattr(player, "has_source", False)):
        return False
    settings = getattr(page, "settings", None)
    return bool(
        getattr(page, "_orbit_shuffle_active", False)
        or getattr(page, "_orbit_shuffle_pool", None)
        or getattr(page, "_orbit_link_source", None) == "likes"
        or getattr(settings, "stars_orbit_active", False)
    )


def _likes_playback_visible_for(page: QWidget) -> bool:
    """Играет ли сейчас именно трек, который показан в «Звёздах»."""
    player = getattr(page, "player", None)
    if not bool(getattr(player, "is_playing", False)):
        return False
    if getattr(page, "_play_context", None) != "likes":
        return False
    return bool(
        getattr(page, "_player_context", None) == "likes"
        or _shuffle_in_likes_view_for(page)
    )


def _playback_start_at_for(track, start_at: int) -> int:  # noqa: ANN001
    position = max(0, int(start_at))
    if getattr(track, "is_cue_segment", False) and position <= 0:
        position = max(0, int(getattr(track, "cue_start_ms", 0) or 0))
    return position


def _timeline_duration_for(track) -> int:  # noqa: ANN001
    if getattr(track, "is_cue_segment", False):
        return max(
            0,
            int(getattr(track, "timeline_duration_ms", 0) or 0),
            int(getattr(track, "duration_ms", 0) or 0),
        )
    return max(0, int(getattr(track, "duration_ms", 0) or 0))


def _apply_seek_markers_for(page, track) -> None:  # noqa: ANN001
    markers = _seek_markers_for(track)
    radio = getattr(page, "radio_page", None)
    setter = getattr(radio, "set_seek_markers", None)
    if setter is not None:
        setter(markers)


def _seek_markers_for(track) -> list[int]:  # noqa: ANN001
    if track is not None and getattr(track, "is_cue_segment", False):
        return [int(value) for value in (getattr(track, "cue_markers_ms", ()) or ())]
    return []


def _is_background_playback_for(page: QWidget) -> bool:
    if getattr(page, "_background_load", False):
        return True
    audio_track = getattr(page, "_audio_track", None)
    player_context = getattr(page, "_player_context", None)
    if player_context is None or audio_track is None:
        return False
    if getattr(page, "_play_context", None) != player_context:
        return True
    current = getattr(page, "_current", None)
    if current is None:
        return True
    # Контекст совпадает, значит звучит трек открытой вкладки. Даже если
    # карточка ещё показывает прошлый трек, это не «фоновое»
    # воспроизведение: иначе шкала, кнопки и смена треков застынут.
    return False


def _set_global_player_visible(page: QWidget, visible: bool) -> None:
    radio_page = getattr(page, "radio_page", None)
    setter = getattr(radio_page, "set_global_playback_active", None)
    if setter is not None:
        setter(bool(visible))


def _visible_owns_audio_for(page: QWidget) -> bool:
    audio_track = getattr(page, "_audio_track", None)
    if audio_track is None:
        audio_track = getattr(page, "_current", None)
    player = getattr(page, "player", None)
    current = getattr(page, "_current", None)
    return bool(
        getattr(player, "has_source", False)
        and getattr(page, "_player_context", None) is not None
        and current is not None
        and audio_track is not None
        and getattr(page, "_play_context", None)
        == getattr(page, "_player_context", None)
        and int(current.id) == int(audio_track.id)
    )


def _visible_star_track_bookmark_ids_for(page) -> set[int]:  # noqa: ANN001
    getter = getattr(page, "_visible_star_bookmarks", None)
    if not callable(getter):
        return set()
    result: set[int] = set()
    try:
        data = getter()
    except Exception:  # noqa: BLE001
        return result
    for raw in data.get("tracks", ()) or ():
        try:
            result.add(int(raw))
        except (TypeError, ValueError):
            continue
    return result


def _downloads_scan_pending_for(page) -> bool:  # noqa: ANN001
    return int(getattr(page, "_downloads_scan_generation", 0) or 0) > int(
        getattr(page, "_downloads_scan_completed_generation", 0) or 0
    )


def _sync_service_offline_mode_for(page) -> None:  # noqa: ANN001
    setter = getattr(getattr(page, "service", None), "set_offline_mode", None)
    if callable(setter):
        try:
            setter(bool(getattr(page, "offline", False)))
        except Exception:  # noqa: BLE001
            pass


def _sync_player_bookmark_state_for(page, track=None) -> None:  # noqa: ANN001
    page_radio = getattr(page, "radio_page", None)
    setter = getattr(page_radio, "set_player_bookmarked", None)
    if not callable(setter):
        return
    if track is None:
        track = getattr(page_radio, "_track", None) or getattr(
            page, "_current", None
        )
    if track is None:
        return
    context = getattr(page, "_play_context", None)
    state: bool | None = None
    if context in {"disk", "local"} or getattr(track, "is_disk", False):
        disk_page = getattr(page, "disk_page", None)
        tracker = getattr(disk_page, "track_bookmarked", None)
        if not callable(tracker):
            return
        try:
            state = bool(tracker(track))
        except Exception:  # noqa: BLE001
            state = False
    elif getattr(page, "offline", False):
        try:
            track_id = int(track.id)
        except (TypeError, ValueError):
            return
        state = track_id in _visible_star_track_bookmark_ids_for(page)
    if state is not None:
        setter(bool(state))


class MainPage(QWidget):
    logoutRequested = Signal()
    loginRequested = Signal()
    themeChangeRequested = Signal(str)
    startupReady = Signal()

    def __init__(
        self,
        service: MusicService,
        settings: Settings,
        loader: CoverLoader,
        player: Player,
    ) -> None:
        super().__init__()
        self.service = service
        self.settings = settings
        self.loader = loader
        self.player = player
        self._repeat = False
        self._disk_repeat_mode = "off"
        self._timer_active = False
        self._timer_kind = "time"
        self._timer_action = "pause"
        self._timer_deadline = 0.0
        self._timer_tracks_left = 0
        self._timer_timer = QTimer(self)
        self._timer_timer.setInterval(1000)
        self._timer_timer.timeout.connect(self._on_timer_tick)

        self._mode = "wave"
        self._play_context = "wave"
        self.offline = False
        self._offline_pool: list[Track] = []
        self._offline_queue: list[Track] = []
        self._offline_index = -1
        self._offline_shuffle = True
        self._offline_preserve_current = False
        self._orbit_shuffle_active = False
        self._orbit_shuffle_pool: list[Track] = []
        self._orbit_shuffle_queue: list[Track] = []
        self._orbit_shuffle_index = -1
        self._last_offline_artist = ""
        self._offline_likes_request = 0
        self._account_uid = ""
        self._account_generation = 0
        self._unliked_cleanup_generation = -1
        self._startup_liked_snapshot: set[int] | None = None
        self._startup_same_account = False
        self._downloads_scan_generation = 0
        self._downloads_scan_completed_generation = 0
        self._offline_waiting_for_scan = False
        self._autoplay_next_start = False
        self._current: Track | None = None
        self._play_token = 0
        self._wave_tracks: list[Track] = []
        self._wave_track: Track | None = None
        self._wave_position = 0
        self._wave_duration = 0
        self._player_context: str | None = None
        self._pending_seek = 0
        self._pending_bitrate_text = ""
        self._pending_format_info = ""
        # Источник уже загруженного трека. Нужен, чтобы вернуть битрейт
        # при возобновлении воспроизведения без повторной загрузки.
        self._loaded_track_id = 0
        self._loaded_audio_path: Path | None = None
        self._wave_batch_id: str | None = None
        self._wave_liked: set[int] = set()
        self._wave_loading = False
        self._wave_loaded = False
        self._wave_radio_sent = False
        self._wave_seed: Track | None = None
        self._wave_seed_id = 0
        self._wave_artist_only_id = 0
        self._wave_artist_only_tracks: list[Track] = []
        self._wave_artist_only_page = 0
        self._wave_artist_only_has_more = False
        self._artist_only_play_now = False
        self._seed_play_next = False
        self._seed_request = 0
        self._wave_station = WAVE_STATION
        self._restore_track_id = 0
        self._restore_position = 0
        self._restore_stars_orbit = False
        self._restore_stars_orbit_mode = "off"
        self._restore_stars_orbit_tracks: list[Track] = []
        self._restore_stars_orbit_fetching = False
        self._restore_likes_track_id = 0
        self._restore_likes_position = 0
        self._restore_likes_fetching = False
        self._restore_generation = 0
        self._closing = False
        self._recovering = 0
        self._download_next = False
        self._loading_track_id: int | None = None
        self._last_position = 0
        self._last_progress = -1
        self._last_progress_at = 0.0
        self._switching = False
        self._audio_context: str | None = None
        self._audio_track: Track | None = None
        self._background_load = False
        self._state_timer = QTimer(self)
        self._state_timer.setInterval(8000)
        self._state_timer.timeout.connect(self.save_playback_state)
        self._state_timer.start()
        self._load_watchdog = QTimer(self)
        self._load_watchdog.setSingleShot(True)
        self._load_watchdog.timeout.connect(self._on_load_timeout)

        self._like_ids: list[int] = []
        self._liked_ui: set[int] = set()
        self._like_seq: dict[int, int] = {}
        self._like_removal_timers: dict[int, QTimer] = {}
        self._like_server_timers: dict[int, QTimer] = {}
        self._pending_star_bookmarks: set[tuple[str, str]] = set()
        self._bookmark_removals: dict[tuple, dict] = {}
        self._likes_offset = 0
        self._likes_loading = False
        self._likes_started = False
        self._likes_ids_loaded = False
        self._likes_ids_failed = False
        self._likes_ids_retries = 0
        self._likes_tracks_retries = 0
        self._likes_ids_timer = QTimer(self)
        self._likes_ids_timer.setSingleShot(True)
        self._likes_ids_timer.setInterval(15000)
        self._likes_ids_timer.timeout.connect(self._on_likes_ids_timeout)
        self._likes_ids_timer_generation = -1
        self._startup_likes_pending = False
        self._startup_likes_ids_ready = False
        self._startup_downloads_ready = False
        self._startup_disk_ready = False
        self._startup_covers_ready = False
        self._startup_offline_orbit_ready = False
        self._startup_content_ready = False
        self._startup_ready_sent = False
        self._quiet_startup = False
        self._feed_wanted = False
        self._autoplay_after_load = False
        self._select_likes_on_ready = False
        self._likes_track: Track | None = None
        self._likes_position = 0
        self._likes_duration = 0
        self._disk_track: Track | None = None
        self._disk_position = 0
        self._disk_duration = 0
        self._disk_track_index = -1
        self._disk_track_restored = False
        self._disk_user_track = False
        self._local_orbit_tracks: list = []
        self._local_orbit_index = -1
        self._local_orbit_active = False
        self._local_orbit_folder: Path | None = None
        self._local_orbit_recursive = False
        self._pending_local_orbit_restore = False
        self._local_orbit_restore_parked = False
        self._broken_paths: set[str] = set()
        self._cue_segment_done = False
        self._likes_focused_track_id: int | None = None
        self._disk_focused_track_id: int | None = None
        self._likes_shuffle = False
        self._likes_repeat = False
        self._echo_repeat = False
        self._orbit_link_source: str | None = None
        self._speed_by_tab = {
            "wave": 1.0,
            "likes": 1.0,
            "echo": 1.0,
            "disk": 1.0,
        }
        self._likes_shuffle_pool: list[Track] = []
        self._likes_shuffle_queue: list[Track] = []
        self._likes_shuffle_index = -1
        self._disk_shuffle_queue: list = []
        self._disk_shuffle_index = -1
        self._disk_shuffle_signature: tuple[str, ...] = ()
        self._local_shuffle_queue: list = []
        self._local_shuffle_index = -1
        self._local_shuffle_signature: tuple[str, ...] = ()
        self._local_shuffle_history: list = []
        self._local_shuffle_forward: list = []
        self._local_track = None
        self._local_position = 0
        self._local_duration = 0
        self._guest_orbit_tracks: list = []
        self._guest_orbit_track = None

        self._likes_all_tracks: list[Track] = []
        self._likes_all_loaded = False
        self._likes_all_loading = False
        self._likes_all_request = 0
        self._echo_tracks: list[Track] = []
        self._echo_active_list = None
        self._echo_track: Track | None = None
        self._echo_position = 0
        self._echo_duration = 0
        self._album_origin = "wave"
        self._album_id = 0
        self._album_tracks: list[Track] = []
        self._album_title = ""
        self._album_obj = None
        self._album_played_id = 0
        self._album_token = 0
        self._album_from_albums = False
        self._albums_artist_id = 0
        self._albums_parent_album_id = 0
        self._albums_focus_album_id = 0
        self._albums_token = 0
        self._downloaded_ids: set[int] = set()
        self._downloaded_album_ids: set[int] = set()
        self._fallback_notified = False
        self._download_drive_present: bool | None = None
        self._album_records: dict[int, dict] = {}
        self._album_preparing = False
        self._album_prepare_token = 0
        self._dl_active = False
        self._dl_paused = False
        self._dl_aborting = False
        self._dl_generation = 0
        self._dl_queue: list[tuple[int, Path, int]] = []
        self._dl_pos = 0
        self._dl_cache: dict[int, Track] = {}
        self._dl_skip: set[int] = set()
        self._dl_errors = 0
        self._dl_event = threading.Event()
        self._dl_current: Track | None = None
        self._dl_fetching = False
        self._dl_requested: list[int] = []
        self._dl_album_meta: dict[int, tuple[str, Path]] = {}
        self._dl_album_expected: dict[int, set[int]] = {}
        self._dl_album_paths: dict[int, dict[int, Path]] = {}

        self._seeking = False
        self._volume_timer = QTimer(self)
        self._volume_timer.setSingleShot(True)
        self._volume_timer.timeout.connect(self._save_volume)
        self._drive_timer = QTimer(self)
        self._drive_timer.setInterval(2500)
        self._drive_timer.timeout.connect(self._check_download_drive)
        self._cache_trim_timer = QTimer(self)
        self._cache_trim_timer.setInterval(15 * 60 * 1000)
        self._cache_trim_timer.timeout.connect(self._trim_caches)
        self._startup_reveal_timer = QTimer(self)
        self._startup_reveal_timer.setSingleShot(True)
        self._startup_reveal_timer.timeout.connect(
            self._emit_startup_ready
        )

        self._build()
        self._connect()
        self.radio_page.set_volume(self.settings.volume)
        self.radio_page.set_quality(self.settings.stream_quality)
        self._apply_rate(1.0)

    # ------------------------------------------------------------------ UI

    def _build(self) -> None:
        root = QHBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        content = QWidget(self)
        content_layout = QVBoxLayout(content)
        content_layout.setContentsMargins(0, 0, 0, 0)
        content_layout.setSpacing(14)
        self.content_layout = content_layout
        root.addWidget(content, 1)

        self.header = QWidget(content)
        header = QHBoxLayout(self.header)
        header.setContentsMargins(0, 0, 0, 0)
        header.setSpacing(12)
        titles = QVBoxLayout()
        titles.setSpacing(2)
        self.page_title = QLabel("Звёзды", self.header)
        self.page_title.setObjectName("pageTitle")
        self.page_subtitle = QLabel("Треки, отмеченные сердечком", self.header)
        self.page_subtitle.setObjectName("pageSubtitle")
        titles.addWidget(self.page_title)
        titles.addWidget(self.page_subtitle)
        header.addLayout(titles, 1)

        self.header_action = text_button("↻  Обновить", "ghostButton")
        header.addWidget(self.header_action, 0, Qt.AlignmentFlag.AlignVCenter)
        content_layout.addWidget(self.header)

        self.pages = QStackedWidget(content)
        self.pages.currentChanged.connect(self._raise_top_toast)
        self.radio_page = RadioPage(self.loader, self.pages)
        self.radio_page.set_search_tiles_in_groups(
            self.settings.search_tiles_in_groups
        )
        self.radio_page.set_search_tile_target(
            self.settings.search_tile_size
        )
        self.radio_page.set_search_animated_covers(
            self.settings.search_animated_covers
        )
        self.radio_page.set_orbit_animated_covers(
            self.settings.orbit_animated_covers
        )
        self.likes_page = TrackPage(self.loader)
        self.likes_page.viewChanged.connect(self._on_likes_view_changed)
        self.likes_page.animatedCoversChanged.connect(
            self._on_likes_animated_covers_changed
        )
        self.likes_page.groupTilesChanged.connect(
            self._on_likes_group_tiles_changed
        )
        self.likes_page.tileSizeChanged.connect(
            self._on_likes_tile_size_changed
        )
        self.likes_page.tracksViewChanged.connect(
            self.radio_page.set_likes_tracks_visible
        )
        self.likes_page.bookmarksFilterChanged.connect(
            self._on_bookmarks_filter_changed
        )
        self.likes_page.bookmarkTrackRequested.connect(
            lambda track_id, value: self._set_bookmark(
                "tracks", int(track_id), bool(value)
            )
        )
        self.likes_page.bookmarkAlbumRequested.connect(
            lambda key, value: self._set_bookmark(
                "albums", str(key), bool(value)
            )
        )
        self.likes_page.bookmarkArtistRequested.connect(
            lambda key, value: self._set_bookmark(
                "artists", str(key), bool(value)
            )
        )
        self.likes_page.clearBookmarksRequested.connect(
            self._clear_bookmarks
        )
        self.likes_page.shuffleOrbitRequested.connect(
            self._shuffle_likes_in_orbit
        )
        self._reload_bookmarks(sync_disk=False)
        self.likes_page.set_view_mode(self.settings.likes_view)
        self.likes_page.set_animated_covers(
            self.settings.likes_animated_covers
        )
        self.likes_page.set_tiles_in_groups(
            self.settings.likes_tiles_in_groups
        )
        self.likes_page.set_tile_target(self.settings.likes_tile_size)
        self.album_page = AlbumPage(self.loader)
        self.albums_page = AlbumsPage(self.loader, self.settings)
        self.disk_page = DiskPage(self.loader, self.settings)
        self.disk_page.playRequested.connect(self._play_disk_track)
        self.disk_page.bookmarkChanged.connect(self._toast)
        self.disk_page.bookmarkToggled.connect(
            self._on_disk_bookmark_toggled
        )
        self.disk_page.bookmarkRemovalRequested.connect(
            self._on_disk_bookmark_removal
        )
        self.disk_page.set_defer_bookmark_removal(True)
        self.disk_page.bookmarksCleared.connect(
            self._on_disk_bookmarks_cleared
        )
        self.disk_page.shuffleOrbitRequested.connect(
            self._shuffle_current_view_in_orbit
        )
        self.disk_page.tracksViewChanged.connect(
            self.radio_page.set_disk_tracks_visible
        )
        self.disk_page.scanStarted.connect(
            lambda: self.radio_page.set_disk_ready(False)
        )
        self.disk_page.scanStarted.connect(self._on_disk_scan_started)
        self.disk_page.libraryReady.connect(
            lambda: self.radio_page.set_disk_ready(True)
        )
        self.disk_page.libraryReady.connect(
            self._apply_star_bookmarks_to_disk
        )
        self.disk_page.libraryReady.connect(
            self._restore_saved_disk_track
        )
        self.disk_page.libraryReady.connect(
            self._sync_disk_state_after_scan
        )
        self.disk_page.libraryReady.connect(
            self._prepare_guest_orbit
        )
        self.disk_page.libraryReady.connect(
            self._on_local_orbit_restore_ready
        )
        self.disk_page.libraryReady.connect(
            self._on_offline_local_orbit_ready
        )
        self.disk_page.scanFinished.connect(
            self._on_offline_local_orbit_scan_finished
        )
        self.disk_page.viewReady.connect(self._on_disk_view_ready)
        self.loader.idle.connect(self._on_covers_idle)
        self.pages.addWidget(self.radio_page)
        self.radio_page.attach_likes(self.likes_page)
        self.radio_page.attach_album(self.album_page)
        self.radio_page.attach_albums(self.albums_page)
        self.radio_page.attach_disk(self.disk_page)
        self.albums_page.backRequested.connect(self._close_all_albums)
        self.albums_page.albumRequested.connect(
            self._open_album_from_albums
        )
        self.albums_page.downloadRequested.connect(
            self._download_album_by_id
        )
        content_layout.addWidget(self.pages, 1)

        self.player_bar = QFrame(content)
        self.player_bar.setObjectName("playerBar")
        self.player_bar.setFixedHeight(86)
        self._build_player_bar(self.player_bar)
        content_layout.addWidget(self.player_bar)

        self.header.hide()
        self.player_bar.hide()
        self.toast = None  # создаётся после первого показа, см. _ensure_toast
        self.top_toast = None

    def _build_player_bar(self, bar: QFrame) -> None:
        layout = QHBoxLayout(bar)
        layout.setContentsMargins(14, 10, 16, 10)
        layout.setSpacing(12)

        self.player_cover = CoverView(self.loader, 54, 10, bar)
        layout.addWidget(self.player_cover)

        info = QVBoxLayout()
        info.setSpacing(2)
        info.setContentsMargins(0, 0, 0, 0)
        self.player_title = QLabel("Ничего не играет", bar)
        self.player_title.setObjectName("playerTitle")
        self.player_meta = QLabel("Выберите трек в списке", bar)
        self.player_meta.setObjectName("playerMeta")
        self.player_title.setMinimumWidth(120)
        self.player_title.setMaximumWidth(230)
        self.player_meta.setMaximumWidth(230)
        info.addWidget(self.player_title)
        info.addWidget(self.player_meta)
        layout.addLayout(info)
        layout.addStretch(1)

        self.prev_button = RoundButton("prev", 32, "Предыдущий трек", parent=bar)
        self.play_button = RoundButton(
            "play", 38, "Играть / пауза", style="outline", parent=bar
        )
        self.next_button = RoundButton("next", 32, "Следующий трек", parent=bar)
        layout.addWidget(self.prev_button)
        layout.addWidget(self.play_button)
        layout.addWidget(self.next_button)
        layout.addStretch(1)

        self.time_current = QLabel("0:00", bar)
        self.time_current.setObjectName("timeLabel")
        self.time_current.setFixedWidth(38)
        self.time_current.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)

        self.seek = SeekSlider(bar)
        self.seek.setRange(0, 0)
        self.seek.setSingleStep(5000)
        self.seek.setPageStep(30000)
        self.seek.setMinimumWidth(160)
        self.seek.setEnabled(False)

        self.time_total = QLabel("0:00", bar)
        self.time_total.setObjectName("timeLabel")
        self.time_total.setFixedWidth(38)
        self.time_total.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)

        layout.addWidget(self.time_current)
        layout.addWidget(self.seek, 2)
        layout.addWidget(self.time_total)

        self.volume_slider = SeekSlider(bar)
        self.volume_slider.setRange(0, 100)
        self.volume_slider.setValue(self.settings.volume)
        self.volume_slider.setFixedWidth(88)
        self.volume_slider.setToolTip("Громкость")
        self.player.set_volume(self.settings.volume)
        from app.ui.widgets import speaker_pixmap

        speaker = QLabel(bar)
        speaker.setPixmap(speaker_pixmap(16))
        speaker.setFixedSize(16, 16)
        layout.addWidget(speaker)
        layout.addWidget(self.volume_slider)

        self.download_button = make_icon_button("↓", "Скачать текущий трек в MP3", "ghost", 32, bar)
        self.download_button.setEnabled(False)
        layout.addWidget(self.download_button)

    def _connect(self) -> None:
        self.header_action.clicked.connect(self._on_header_action)
        self.likes_page.changeCatalogRequested.connect(
            self._change_stars_catalog
        )
        self.likes_page.refreshRequested.connect(
            self._refresh_stars_catalog
        )

        for page in (self.likes_page,):
            page.list.playRequested.connect(
                lambda track, page=page: self._play_from_page(track, page)
            )
            page.list.likeRequested.connect(self._toggle_like)
            page.list.downloadRequested.connect(
                lambda track, _row: self._download(track)
            )
            page.list.loadMoreRequested.connect(self._load_more_likes)

        self.radio_page.albumRequested.connect(self._open_current_album)
        self.radio_page.allAlbumsRequested.connect(
            self._open_all_albums
        )
        self.album_page.backRequested.connect(self._close_album)
        self.radio_page.albumBackRequested.connect(self._close_album)
        self.radio_page.albumsBackRequested.connect(self._close_all_albums)
        self.album_page.allAlbumsRequested.connect(self._open_all_albums)
        self.album_page.list.playRequested.connect(self._play_from_album)
        self.album_page.list.likeRequested.connect(self._toggle_like)
        self.album_page.list.downloadRequested.connect(
            lambda track, _row: self._download(track)
        )

        self.radio_page.playPauseRequested.connect(self._toggle_play)
        self.radio_page.nextRequested.connect(self._radio_next)
        self.radio_page.prevRequested.connect(self._radio_prev)
        self.radio_page.likeRequested.connect(self._radio_like)
        self.radio_page.dislikeRequested.connect(self._radio_dislike)
        self.radio_page.seekRequested.connect(self._seek_requested)
        self.radio_page.logoutRequested.connect(self.logoutRequested.emit)
        self.radio_page.downloadsRequested.connect(self._open_downloads)
        self.radio_page.settingsRequested.connect(self._open_settings)
        self.radio_page.offlineModeToggled.connect(
            self._on_offline_mode_toggled
        )
        self.radio_page.volumeChanged.connect(self._radio_volume_changed)
        self.radio_page.qualityChanged.connect(self._quality_changed)
        self.radio_page.speedChanged.connect(self._speed_changed)
        self.radio_page.localFolderOrbitRequested.connect(
            self._play_current_folder_in_orbit
        )
        self.radio_page.localBookmarkRequested.connect(
            self._toggle_local_orbit_bookmark
        )
        self.radio_page.bookmarkRequested.connect(
            self._toggle_player_bookmark
        )
        self.radio_page.repeatModeChanged.connect(self._repeat_mode_changed)
        self.radio_page.searchTilesChanged.connect(
            self._on_search_tiles_changed
        )
        self.radio_page.searchTileSizeChanged.connect(
            self._on_search_tile_size_changed
        )
        self.radio_page.searchAnimatedCoversChanged.connect(
            self._on_search_animated_covers_changed
        )
        self.radio_page.orbitAnimatedCoversChanged.connect(
            self._on_orbit_animated_covers_changed
        )
        self.radio_page.timerToggleRequested.connect(self._toggle_timer_panel)
        self.radio_page.timerStartRequested.connect(self._start_timer)
        self.radio_page.timerCancelRequested.connect(self._cancel_timer)
        self.radio_page.interacted.connect(self._hide_toast)
        self.radio_page.interacted.connect(self._raise_top_toast)
        self.radio_page.downloadRequested.connect(self._download_current)
        self.radio_page.albumDownloadRequested.connect(
            self._download_current_album
        )
        self.radio_page.allAlbumsDownloadRequested.connect(
            self._download_all_albums
        )
        self.radio_page.downloadAllRequested.connect(
            self._download_all_likes
        )
        self.radio_page.downloadPauseRequested.connect(
            self._download_all_pause
        )
        self.radio_page.downloadCancelRequested.connect(
            self._download_all_cancel
        )
        self.radio_page.seedWaveRequested.connect(
            self._seed_wave_from_current
        )
        self.radio_page.orbitShuffleRequested.connect(
            self._shuffle_likes_in_orbit
        )
        self.radio_page.pinWaveRequested.connect(self._pin_current_wave)
        self.radio_page.artistOnlyRequested.connect(
            self._start_artist_only_from_menu
        )
        self.radio_page.artistRadioRequested.connect(
            self._start_artist_radio_from_menu
        )
        self.radio_page.pinnedActivateRequested.connect(
            self._activate_pinned_wave
        )
        self.radio_page.pinnedArtistOnlyRequested.connect(
            self._start_pinned_artist_only
        )
        self.radio_page.pinnedArtistRadioRequested.connect(
            self._start_pinned_artist_radio
        )
        self.radio_page.pinnedTrackWaveRequested.connect(
            self._start_pinned_track_wave
        )
        self.radio_page.pinnedAlbumRequested.connect(
            self._open_pinned_album
        )
        self.radio_page.pinnedAlbumsRequested.connect(
            self._open_pinned_albums
        )
        self.radio_page.pinnedRemoveRequested.connect(self._unpin_wave)
        self.radio_page.pinnedRemoveAllRequested.connect(
            self._unpin_all_waves
        )
        self.radio_page.shareTrackRequested.connect(self._share_current_track)
        self.radio_page.seedWaveCloseRequested.connect(
            self._close_seed_wave
        )
        self.radio_page.waveRefreshRequested.connect(self._refresh_wave)
        self.radio_page.tabRequested.connect(self._on_tab_requested)
        self.radio_page.tabRequested.connect(self._raise_top_toast)
        self.radio_page.searchRequested.connect(self._on_echo_search)
        self.radio_page.catalogRequested.connect(self._load_echo_catalog)
        self.radio_page.genreRequested.connect(self._on_echo_genre)
        self.radio_page.playlistRequested.connect(self._on_echo_playlist)
        self.radio_page.playlistBackRequested.connect(
            self._on_echo_playlist_back
        )
        for page in (
            self.radio_page.echo_tracks,
            self.radio_page.echo_playlist_tracks,
        ):
            page.playRequested.connect(
                lambda track, target=page: self._play_echo_track(
                    track, target
                )
            )
            page.likeRequested.connect(self._toggle_like)
            page.downloadRequested.connect(
                lambda track, _row: self._download(track)
            )

        self.play_button.clicked.connect(self._toggle_play)
        self.prev_button.clicked.connect(self._prev_track)
        self.next_button.clicked.connect(lambda: self._next_track(automatic=False))
        self.download_button.clicked.connect(self._download_current)

        self.seek.sliderPressed.connect(self._seek_pressed)
        self.seek.sliderMoved.connect(self._seek_moved)
        self.seek.sliderReleased.connect(self._seek_released)
        self.volume_slider.valueChanged.connect(self._volume_changed)

        self.player.positionChanged.connect(self._on_position)
        self.player.durationChanged.connect(self._on_duration)
        self.player.playingChanged.connect(self._on_playing_changed)
        self.player.finished.connect(self._on_track_finished)
        self.player.failed.connect(self._on_player_failed)

        QShortcut(
            QKeySequence(Qt.Key.Key_Space),
            self,
            activated=self.media_play_pause,
        )
        QShortcut(
            QKeySequence("Ctrl+Right"),
            self,
            activated=self.media_next,
        )
        QShortcut(
            QKeySequence("Ctrl+Left"),
            self,
            activated=self.media_prev,
        )

    # -------------------------------------------------------------- lifecycle

    def reset(self) -> None:
        self._cancel_timer(notify=False)
        self._account_generation += 1
        self._unliked_cleanup_generation = -1
        self._startup_liked_snapshot = None
        self._startup_same_account = False
        self._downloads_scan_generation += 1
        self._downloads_scan_completed_generation = 0
        self._offline_waiting_for_scan = False
        self._dl_generation += 1
        self._dl_active = False
        self._dl_paused = False
        self._dl_event.set()
        self._dl_current = None
        self._dl_cache.clear()
        self._dl_queue = []
        self._dl_album_meta = {}
        self._dl_album_expected = {}
        self._dl_album_paths = {}
        self._album_preparing = False
        self._album_prepare_token += 1
        self._downloaded_ids = set()
        self._downloaded_album_ids = set()
        self._fallback_notified = False
        self._download_drive_present = None
        self._drive_timer.stop()
        self._cache_trim_timer.stop()
        self._album_records = {}
        self._album_title = ""
        self._album_played_id = 0
        self.radio_page.hide_download_progress()
        self.radio_page.set_track_downloaded(False)
        self.radio_page.show_album(False)
        self.radio_page.show_albums(False)
        self._album_tracks = []
        self._album_id = 0
        self._album_origin = "wave"
        self._album_token += 1
        self._album_from_albums = False
        self._albums_artist_id = 0
        self._albums_parent_album_id = 0
        self._albums_focus_album_id = 0
        self._albums_token += 1
        self.likes_page.list.set_downloaded_ids([])
        self.albums_page.set_downloaded_album_ids([])
        self.player.clear()
        self._player_context = None
        self._current = None
        self._audio_context = None
        self._audio_track = None
        self._background_load = False
        self._play_token += 1
        self._wave_loaded = False
        self._wave_loading = False
        self._wave_batch_id = None
        self._wave_liked.clear()
        self._wave_tracks.clear()
        self._wave_track = None
        self._wave_position = 0
        self._wave_duration = 0
        self._pending_seek = 0
        self._wave_radio_sent = False
        self._wave_seed = None
        self._wave_seed_id = 0
        self._wave_artist_only_id = 0
        self._wave_artist_only_tracks = []
        self._wave_artist_only_page = 0
        self._wave_artist_only_has_more = False
        self._artist_only_play_now = False
        self._seed_play_next = False
        self._seed_request += 1
        self._wave_station = WAVE_STATION
        self._restore_track_id = 0
        self._restore_position = 0
        self._restore_stars_orbit = False
        self._restore_stars_orbit_mode = "off"
        self._restore_stars_orbit_tracks = []
        self._restore_stars_orbit_fetching = False
        self._restore_likes_track_id = 0
        self._restore_likes_position = 0
        self._restore_likes_fetching = False
        self.radio_page.set_seed_wave(None)
        self.radio_page.set_pinned_waves([], 0)
        self._loading_track_id = None
        self.service.cancel_load()
        self.likes_page.list.set_loading(None, False)
        self._like_ids = []
        self._liked_ui.clear()
        self._like_seq.clear()
        self._cancel_like_removals()
        self._cancel_bookmark_removals()
        self.disk_page.clear_pending_bookmark_removals()
        self._likes_all_tracks = []
        self._likes_all_loaded = False
        self._likes_all_loading = False
        self._likes_all_request += 1
        self._likes_offset = 0
        self._likes_loading = False
        self._likes_started = False
        self._likes_ids_loaded = False
        self._likes_ids_failed = False
        self._likes_ids_retries = 0
        self._likes_tracks_retries = 0
        self._likes_ids_timer.stop()
        self._likes_ids_timer_generation = -1
        self._startup_likes_pending = False
        self._startup_likes_ids_ready = False
        self._startup_downloads_ready = False
        self._startup_disk_ready = False
        self._startup_covers_ready = False
        self._startup_offline_orbit_ready = False
        self._startup_content_ready = False
        self._startup_ready_sent = False
        self._quiet_startup = False
        self._feed_wanted = False
        self._autoplay_after_load = False
        self._select_likes_on_ready = False
        self._startup_reveal_timer.stop()
        self._offline_pool = []
        self._offline_queue = []
        self._offline_index = -1
        self._offline_shuffle = True
        self._offline_local_orbit_pending = 0
        self._last_offline_artist = ""
        self._orbit_shuffle_active = False
        self._orbit_shuffle_pool = []
        self._orbit_shuffle_queue = []
        self._orbit_shuffle_index = -1
        self._local_orbit_tracks = []
        self._local_orbit_index = -1
        self._local_orbit_active = False
        self._local_orbit_folder = None
        self._local_orbit_recursive = False
        self._pending_local_orbit_restore = False
        self._local_orbit_restore_parked = False
        self._broken_paths = set()
        self._cue_segment_done = False
        self._likes_focused_track_id = None
        self._disk_focused_track_id = None
        self._disk_track_index = -1
        self._disk_track_restored = False
        self._disk_user_track = False
        self._repeat = False
        self._disk_repeat_mode = "off"
        self._likes_shuffle = False
        self._likes_repeat = False
        self._echo_repeat = False
        self._orbit_link_source = None
        self._speed_by_tab = {
            "wave": 1.0,
            "likes": 1.0,
            "echo": 1.0,
            "disk": 1.0,
        }
        self._likes_shuffle_pool = []
        self._likes_shuffle_queue = []
        self._likes_shuffle_index = -1
        self._disk_shuffle_queue = []
        self._disk_shuffle_index = -1
        self._disk_shuffle_signature = ()
        self._local_shuffle_queue = []
        self._local_shuffle_index = -1
        self._local_shuffle_signature = ()
        self._local_shuffle_history = []
        self._local_shuffle_forward = []
        self._local_track = None
        self._local_position = 0
        self._local_duration = 0
        self._guest_orbit_tracks = []
        self._guest_orbit_track = None
        self.radio_page.set_local_orbit(False)
        self.likes_page.list.clear_tracks()
        self.radio_page.clear()
        self.radio_page.set_loading(True, orbit=True)
        self.likes_page.show_loading("Загружаем «Звёзды»…")
        self.likes_page.set_more(False)
        self.seek.setRange(0, 0)
        self.seek.setValue(0)
        self.seek.setEnabled(False)
        self.time_current.setText("0:00")
        self.time_total.setText("0:00")
        self.player_title.setText("Ничего не играет")
        self.player_meta.setText("Выберите трек в списке")
        self.player_cover.set_url("")
        self.play_button.set_mode("play")
        self.download_button.setEnabled(False)
        self.volume_slider.blockSignals(True)
        self.volume_slider.setValue(self.settings.volume)
        self.volume_slider.blockSignals(False)
        self._mode = "wave"
        self._play_context = "wave"
        self.pages.setCurrentWidget(self.radio_page)
        self.header.hide()
        self.player_bar.hide()
        self.content_layout.setContentsMargins(0, 0, 0, 0)
        if self.toast is not None:
            self.toast.hide()
        if self.top_toast is not None:
            self.top_toast.hide()
        self._update_header()

    def start(self, profile: dict, quiet: bool = False) -> None:
        fresh_account = self._autoplay_next_start
        self._autoplay_next_start = False
        self.reset()
        self._quiet_startup = bool(quiet)
        self.offline = bool(profile.get("offline")) or self.settings.offline_mode
        _sync_service_offline_mode_for(self)
        self._startup_likes_pending = self.settings.download_likes_on_start
        self._download_drive_present = self._download_drive_available()
        self._drive_timer.start()
        self._cache_trim_timer.start()
        self._account_uid = str(profile.get("uid") or "")
        saved_uid = self.settings.wave_uid
        same_account = (
            not saved_uid
            or not self._account_uid
            or saved_uid == self._account_uid
        )
        self._startup_same_account = bool(saved_uid) and (
            saved_uid == self._account_uid
        )
        if same_account and self.settings.remember_position:
            self._restore_tab_repeat_modes()
        if not same_account:
            fresh_account = True
            self.settings.wave_seed_id = 0
            self.settings.wave_seed_title = ""
            self.settings.wave_mode = "track"
            self.settings.wave_artist_id = 0
            self.settings.stars_orbit_active = False
            self.settings.stars_orbit_mode = "off"
        saved_at = self.settings.wave_saved_at
        if (
            self.settings.remember_position
            and same_account
            and self.settings.wave_track_id
            and saved_at > 0
            and time.time() - saved_at <= 24 * 3600
        ):
            self._restore_track_id = self.settings.wave_track_id
            self._restore_position = self.settings.wave_position
        else:
            self._restore_track_id = 0
            self._restore_position = 0
        if self.settings.autoplay_on_start and not self._restore_track_id:
            self._autoplay_after_load = True
        if fresh_account and not self._restore_track_id:
            self._autoplay_after_load = True
        if self.offline:
            self._restore_track_id = 0
            self._restore_position = 0
            self._wave_seed = None
            self._wave_seed_id = 0
            self._wave_artist_only_id = 0
            self._wave_station = WAVE_STATION
            self.radio_page.set_seed_wave(None)
        else:
            seed_id = self.settings.wave_seed_id
            mode = self.settings.wave_mode
            artist_id = self.settings.wave_artist_id
            title = self.settings.wave_seed_title
            if seed_id:
                self._wave_seed_id = seed_id
                if mode == "artist_only" and artist_id > 0:
                    self._wave_artist_only_id = artist_id
                    self._wave_artist_only_tracks = []
                    self._wave_artist_only_page = 0
                    self._wave_artist_only_has_more = True
                    self._wave_station = f"artist:{artist_id}"
                    self.radio_page.set_seed_wave_title(
                        title or "Исполнитель"
                    )
                elif mode == "artist_radio" and artist_id > 0:
                    self._wave_station = f"artist:{artist_id}"
                    self.radio_page.set_seed_wave_title(
                        title or "Радио исполнителя"
                    )
                else:
                    self._wave_station = f"track:{seed_id}"
                    self.radio_page.set_seed_wave_title(title or None)
        if (
            not self.offline
            and same_account
            and self.settings.stars_orbit_active
            and self._restore_track_id
        ):
            mode = self.settings.stars_orbit_mode
            if mode not in {"off", "track", "shuffle"}:
                mode = "shuffle"
            self._restore_stars_orbit = True
            self._restore_stars_orbit_mode = mode
        likes_saved_at = self.settings.likes_saved_at
        if (
            self.settings.remember_position
            and same_account
            and self.settings.likes_track_id
            and likes_saved_at > 0
            and time.time() - likes_saved_at <= 24 * 3600
            and (
                not self.settings.likes_uid
                or not self._account_uid
                or self.settings.likes_uid == self._account_uid
            )
        ):
            self._restore_likes_track_id = self.settings.likes_track_id
            self._restore_likes_position = self.settings.likes_position
        self._pending_local_orbit_restore = self._local_orbit_session_saved()
        self._local_orbit_restore_parked = bool(
            self._pending_local_orbit_restore
            and self._disk_playback_latest_for_start()
        )
        if self._pending_local_orbit_restore:
            # Закреплённая «Орбита - Проводник» восстанавливается вместо
            # онлайн-орбиты; если последним играл обычный трек «Проводника»,
            # орбита останется запаркованной, а откроется этот трек.
            self._restore_track_id = 0
            self._restore_position = 0
            self._restore_stars_orbit = False
            self._autoplay_after_load = False
        self.radio_page.set_profile(profile)
        self._apply_cached_avatar()
        self.radio_page.set_theme(self.settings.theme)
        self._apply_offline_ui()
        self._refresh_pinned_waves()
        if self.radio_page._guest_mode:
            self.radio_page.set_loading(False)
            self._scan_downloads()
            self._apply_start_mode()
            return
        self._apply_start_mode()
        generation = self._account_generation
        if not self.offline:
            run_task(
                self.service.fetch_avatar_url,
                on_done=lambda url: self._on_account_avatar(url, generation),
                on_error=lambda _error: None,
            )
        if (
            not self._pending_local_orbit_restore
            and not self._local_orbit_active
        ):
            if self._restore_stars_orbit:
                self._begin_stars_orbit_restore()
            else:
                self._load_wave(reset=True)
        if self.offline:
            self._load_offline_likes_async()
        else:
            self._load_likes_ids()
        self._scan_downloads()

    def _local_orbit_session_saved(self) -> bool:
        """Есть ли свежая сессия «Орбиты - Проводник» для восстановления."""
        settings = self.settings
        if not settings.remember_position:
            return False
        folder = settings.local_orbit_folder
        track_path = settings.local_orbit_track_path
        saved_at = settings.local_orbit_saved_at
        if not folder or not track_path or saved_at <= 0:
            return False
        if time.time() - saved_at > 24 * 3600:
            return False
        wave_saved_at = float(getattr(settings, "wave_saved_at", 0.0) or 0.0)
        if wave_saved_at > saved_at:
            return False
        try:
            return Path(folder).is_dir()
        except (OSError, ValueError):
            return False

    def _disk_playback_latest_for_start(self) -> bool:
        """Последним в локальной части выбирали трек «Проводника», не орбиту."""
        settings = self.settings
        if not getattr(settings, "remember_position", False):
            return False
        if not getattr(settings, "disk_track_path", ""):
            return False
        saved_at = float(getattr(settings, "disk_saved_at", 0.0) or 0.0)
        if saved_at <= 0:
            return False
        last = str(getattr(settings, "last_local_playback", "") or "")
        if last == "disk":
            return True
        if last in {"local", "other"}:
            return False
        # Старые настройки без отметки последнего источника: если орбита
        # не играла на момент сохранения, значит последним был «Проводник».
        return not bool(getattr(settings, "local_orbit_playing", False))

    def _apply_start_mode(self) -> None:
        """Стартовый раздел: последняя орбита или «Проводник»."""
        if getattr(self, "_pending_local_orbit_restore", False):
            # Библиотека «Проводника» нужна, чтобы собрать очередь папки.
            self.disk_page.activate()
            QTimer.singleShot(15000, self._local_orbit_restore_timeout)
            return
        if self.radio_page._guest_mode:
            if self._mode != "disk":
                self.switch_mode("disk")
            self._prepare_guest_orbit()
            return
        if getattr(self, "offline", False):
            # В офлайне стартовый экран — «Орбита - Звёзды».
            # Промежуточный «Проводник» здесь только мелькал бы.
            return
        if not self.disk_page.has_cached_library():
            return
        has_orbit = bool(
            self._restore_track_id or self.settings.wave_seed_id
        )
        if not has_orbit and self._mode != "disk":
            self._autoplay_after_load = False
            self.switch_mode("disk")

    def _on_local_orbit_restore_ready(self) -> None:
        if self._pending_local_orbit_restore:
            QTimer.singleShot(0, self._restore_local_orbit_session)

    def _local_orbit_restore_timeout(self) -> None:
        if not self._pending_local_orbit_restore:
            return
        if self.disk_page.tracks:
            self._restore_local_orbit_session()
            return
        if getattr(self.disk_page, "_scanning", False):
            # Большая библиотека ещё сканируется — дождёмся её.
            QTimer.singleShot(15000, self._local_orbit_restore_timeout)
            return
        self._pending_local_orbit_restore = False
        self._local_orbit_restore_parked = False
        self._clear_saved_local_orbit()
        self._load_wave(reset=True)

    def _restore_local_orbit_session(self) -> None:
        """Возвращает очередь папки и трек «Орбиты - Проводник»."""
        if not self._pending_local_orbit_restore:
            return
        self._pending_local_orbit_restore = False
        parked = bool(getattr(self, "_local_orbit_restore_parked", False))
        self._local_orbit_restore_parked = False
        settings = self.settings
        try:
            folder = Path(settings.local_orbit_folder)
        except (TypeError, ValueError):
            folder = None
        tracks = (
            self.disk_page.orbit_tracks_for_folder(
                folder, settings.local_orbit_recursive
            )
            if folder is not None
            else []
        )
        if not tracks:
            self._clear_saved_local_orbit()
            self._load_wave(reset=True)
            return
        saved_path = settings.local_orbit_track_path.casefold()
        position = settings.local_orbit_position
        candidates = [
            track
            for track in tracks
            if str(getattr(track, "path", "")).casefold() == saved_path
        ]
        target = next(
            (
                track
                for track in candidates
                if getattr(track, "is_cue_segment", False)
                and int(getattr(track, "cue_start_ms", 0) or 0)
                <= int(position)
                <= int(getattr(track, "cue_end_ms", 0) or 0)
            ),
            None,
        )
        if target is None and candidates:
            target = candidates[0]
        if target is not None and not _local_track_file_exists(target):
            # Файл удалили вне приложения: начинаем папку с живого трека.
            target = None
        if target is None:
            target = next(
                (
                    track
                    for track in tracks
                    if _local_track_file_exists(track)
                ),
                None,
            )
            position = 0
        if target is None:
            self._clear_saved_local_orbit()
            self._load_wave(reset=True)
            return
        duration = _timeline_duration_for(target)
        if duration > 0:
            position = min(position, max(0, duration - 1000))
        self._local_orbit_folder = folder
        self._local_orbit_recursive = settings.local_orbit_recursive
        restored_repeat = settings.disk_repeat_mode
        if restored_repeat == "off":
            restored_repeat = settings.local_orbit_repeat
        self._disk_repeat_mode = (
            restored_repeat
            if restored_repeat in {"off", "track", "folder", "shuffle"}
            else "off"
        )
        play = bool(settings.autoplay_on_start)
        if parked and getattr(self, "_disk_track", None) is not None:
            # Закреплённая орбита остаётся доступной, но стартуем с
            # последнего обычного трека «Проводника».
            self._start_local_orbit(
                tracks,
                start_track=target,
                paused=True,
                start_at=position,
            )
            self._park_local_orbit()
            self._local_orbit_active = False
            if self._mode != "disk":
                self.switch_mode("disk")
            self._local_orbit_active = True
            self._schedule_restored_disk_autoplay(
                self._disk_track, self._disk_position
            )
            self._mark_startup_content_ready()
            return
        self._start_local_orbit(
            tracks,
            start_track=target,
            paused=not play,
            start_at=position,
        )
        self._mark_startup_content_ready()

    def _clear_saved_local_orbit(self) -> None:
        self._local_orbit_restore_parked = False
        settings = self.settings
        settings.local_orbit_folder = ""
        settings.local_orbit_track_path = ""
        settings.local_orbit_position = 0
        settings.local_orbit_playing = False
        settings.local_orbit_saved_at = 0

    def _prepare_guest_orbit(self) -> None:
        """Без аккаунта Орбита доступна как случайный трек из «Проводника»."""
        if not self.radio_page._guest_mode:
            self._guest_orbit_tracks = []
            self._guest_orbit_track = None
            return
        tracks = list(self.disk_page.tracks)
        if not tracks:
            self._guest_orbit_tracks = []
            self._guest_orbit_track = None
            self.radio_page.set_orbit_available(False)
            self.radio_page.set_orbit_caption(None)
            return
        self._guest_orbit_tracks = tracks
        current = self._guest_orbit_track
        if current is None or not any(
            int(item.id) == int(current.id) for item in tracks
        ):
            # После первого сканирования ставим первый трек папки.
            self._guest_orbit_track = tracks[0]
        self.radio_page.set_orbit_available(True)
        self.radio_page.set_orbit_caption("Орбита - Проводник")

    def _on_account_avatar(self, url: str, generation: int) -> None:
        if generation != self._account_generation:
            return
        if not url:
            if not self._apply_cached_avatar():
                self.radio_page.set_avatar_url("")
            return
        self.radio_page.set_avatar_url(url)

    def _apply_cached_avatar(self) -> bool:
        path = self.service.cached_avatar_path()
        if path is None:
            return False
        pixmap = QPixmap(str(path))
        if pixmap.isNull():
            return False
        self.radio_page.set_avatar_pixmap(pixmap)
        return True

    def prepare_fresh_account(self) -> None:
        """Сбрасывает сохранённый трек перед входом в другой аккаунт."""
        self.settings.wave_track_id = 0
        self.settings.wave_position = 0
        self.settings.wave_saved_at = 0
        self.settings.wave_uid = ""
        self._autoplay_next_start = True

    def set_theme(self, theme: str) -> None:
        self.radio_page.set_theme(theme)
        if hasattr(self, "_tray_mini"):
            self._tray_mini.refresh_theme()
        self.update()

    def _update_header(self) -> None:
        self.page_title.setText("Звёзды")
        count = len(self._like_ids) if self._like_ids else len(self.likes_page.list.tracks)
        if count:
            word = _plural(count, "трек", "трека", "треков")
            self.page_subtitle.setText(f"{count} {word}")
        else:
            self.page_subtitle.setText("Здесь появятся треки, которым вы поставите ♥")
        self.header_action.setText("↻  Обновить")

    def _continuous_playback(self) -> bool:
        """Трек не должен сбрасываться при переключении вкладок."""
        return _continuous_playback_for(self)

    def _sync_global_playback(self) -> None:
        _sync_global_playback_for(self)

    def _is_background_playback(self) -> bool:
        """Звучит трек одной вкладки, а показана другая."""
        return _is_background_playback_for(self)

    def _visible_owns_audio(self) -> bool:
        return _visible_owns_audio_for(self)

    def _sync_visible_audio_track(self) -> None:
        """Подтягивает плеер к звучащему треку, если они разошлись.

        Такое случается после «Следующего трека» из трея или системной
        горячей клавиши: звук уходит вперёд, а обложка, название и шкала
        остаются от прошлого трека. Возвращаем их к тому, что играет.
        """
        track = self._audio_track
        if track is None:
            return
        if self._background_load:
            # Идёт фоновая загрузка для другой вкладки — не трогаем экран.
            return
        if self._play_context in {"disk", "local"}:
            # У «Проводника» и локальной орбиты свои способы отрисовки.
            return
        current = self._current
        if current is not None and int(current.id) == int(track.id):
            return
        self._current = track
        self._set_track_ui(track)
        self.radio_page.set_loading(False)
        self.radio_page.release_loading()
        self.play_button.set_mode(
            "pause" if self.player.is_playing else "play"
        )

    def _begin_tab_transition(self) -> int | None:
        """Замораживает окно на время перестройки вкладки."""
        if not self.isVisible():
            return None
        window = self.window()
        begin = getattr(window, "_begin_window_transition", None)
        if not callable(begin):
            return None
        try:
            return int(begin())
        except Exception:  # noqa: BLE001
            return None

    def _end_tab_transition(
        self, token: int | None, mode: str
    ) -> None:
        if token is None:
            return
        window = self.window()
        end = getattr(window, "_end_window_transition_when", None)
        if not callable(end):
            return
        ready = self.disk_page.is_view_settled if mode == "disk" else None
        try:
            end(token, ready=ready, min_ms=140, timeout_ms=700)
        except Exception:  # noqa: BLE001
            return

    def _likes_groups_required(self) -> bool:
        return (
            self.likes_page.bookmarks_only
            or self.likes_page.view_mode not in {"list", "cover"}
        )

    def _likes_waiting_for_data(self) -> bool:
        return bool(
            self._likes_loading
            or not self._likes_started
            or (
                self._likes_groups_required()
                and self._likes_all_loading
            )
        )

    def _show_likes_loading(self) -> None:
        self.likes_page.show_loading("Загружаем «Звёзды»…")

    def _focus_likes_screen(self) -> None:
        if (
            self._mode != "likes"
            or self._likes_loading
            or not self._likes_started
        ):
            return
        track_id = self.likes_page.list.current_id
        if track_id is None and self._current is not None:
            track_id = int(self._current.id)
        if track_id is None:
            return
        if (
            self._audio_track is not None
            and self._current is not None
            and int(self._audio_track.id) == int(self._current.id)
        ):
            self.likes_page.list.set_playing(int(self._current.id))
            self.likes_page.list.set_play_state(
                _likes_playback_visible_for(self)
            )
        self.likes_page.request_focus(int(track_id), animated=False)
        if self._current is not None:
            self.radio_page.ensure_player_visible()

    def _finish_likes_render(self) -> None:
        """Показывает готовые «Звёзды» сразу с фокусом на треке."""
        if self._mode != "likes" or self._likes_waiting_for_data():
            return
        if not self.likes_page.list.tracks:
            return
        if self._likes_groups_required():
            if not self._likes_all_loaded:
                self._ensure_likes_groups()
                if self._likes_waiting_for_data():
                    self._show_likes_loading()
                    return
            if getattr(self.likes_page, "_group_source_is_all", False) and (
                self.likes_page._group_tracks
            ):
                pass
            else:
                self.likes_page.set_group_tracks(self._likes_all_tracks)
        self.likes_page.show_list(animated=False)
        self._focus_likes_screen()
        self.likes_page.settle_pending_focus(instant=True)

    def switch_mode(self, mode: str, preserve: bool = False) -> None:
        if mode not in {"wave", "likes", "search", "disk"}:
            return
        transition = None
        if mode != self._mode and mode != "likes":
            transition = self._begin_tab_transition()
            self._end_tab_transition(transition, mode)
        self._hide_notifications()
        if mode != self._mode:
            self.radio_page.close_timer_panel()
        continuous = self._continuous_playback()
        self._sync_global_playback()
        if (
            self._local_orbit_active
            and mode not in {"wave", "disk"}
            and not continuous
        ):
            # Уходим в другую вкладку, но закреплённый «Проводник»
            # остаётся в орбите: сессия и крестик не пропадают.
            self._park_local_orbit()
        self.radio_page.set_disk_mode(mode == "disk")
        previous = self._mode
        self._mode = mode
        if mode != previous and not continuous:
            # Плеер каждой вкладки показываем только после выбора её трека,
            # а не оставляем визуально трек и лайк предыдущего раздела.
            self.radio_page.clear()
        if mode != "likes":
            self._select_likes_on_ready = False
        self.pages.setCurrentWidget(self.radio_page)
        self.header.hide()
        self.player_bar.hide()
        self.content_layout.setContentsMargins(0, 0, 0, 0)
        self.radio_page.show_likes(mode == "likes")
        self.radio_page.show_search(mode == "search")
        self.radio_page.show_disk(mode == "disk")
        self.radio_page.set_active_tab(mode)
        if previous == "disk" and mode != "disk":
            self._save_disk_state()
            if not preserve and not continuous:
                self._stop_disk_playback()
        if previous == "likes" and mode != "likes":
            self._save_likes_state()
            if not continuous:
                self._stop_likes_playback()
        if mode == "search":
            if previous != "search":
                if continuous:
                    self._restore_tab_ui_paused("search")
                else:
                    self._restore_echo_ui()
                    if self._echo_track is None:
                        # До запуска трека в «Поиске» нет ни выбора,
                        # ни нижнего плеера.
                        self._play_context = "echo"
                        self._current = None
                        self.radio_page.set_echo_playback(None, False)
            self._load_echo_catalog()
        elif previous == "search":
            self._save_echo_state()
            if not continuous:
                self._stop_echo_playback()
        if previous in {"album", "albums"}:
            # Уход с альбома на другую вкладку оставляет трек на паузе,
            # а не продолжает играть поверх «Звёзд», «Поиска» или диска.
            if not continuous:
                self._pause_album_for_mode(mode)
            self.radio_page.show_album(False)
            self.radio_page.show_albums(False)
            self.radio_page.show_likes(mode == "likes")
            if continuous:
                self._restore_tab_ui_paused(mode)
            if self._play_context != "album":
                self._album_tracks = []
            self._album_from_albums = False
            if mode == "wave":
                self.radio_page.set_ambient_enabled(True)
                if self._play_context == "album" and not continuous:
                    # Уходим из альбома: останавливаем его трек и показываем
                    # орбиту на том месте, где она была до альбома.
                    if self._loading_track_id is not None:
                        self._cancel_load()
                    self.player.clear()
                    self._player_context = None
                    self._restore_wave_ui()
                    self.radio_page.ensure_player_visible()
            if mode == "likes" and not self._likes_started:
                self._load_likes(reset=True)
            sync_repeat = getattr(self, "_sync_repeat_ui_for_mode", None)
            if callable(sync_repeat):
                sync_repeat(mode)
            sync_speed = getattr(self, "_sync_tab_speed_ui", None)
            if callable(sync_speed):
                sync_speed(mode)
            self._update_header()
            return
        if mode == "disk":
            if (
                previous != "disk"
                and not continuous
                and (
                    self._loading_track_id is not None
                    or self.radio_page.is_loading
                )
            ):
                self.service.cancel_load()
                self._cancel_load()
            self.disk_page.activate()
            if continuous:
                self._restore_tab_ui_paused("disk")
            else:
                if self._disk_track is None:
                    self._restore_saved_disk_track()
                if self._local_orbit_active:
                    orbit_was_playing = bool(
                        self._player_context == "local"
                        and self.player.is_playing
                    )
                    self._park_local_orbit()
                    if self._local_track is not None:
                        # Возвращаемся из орбиты: в «Проводнике» должен
                        # быть выбран и сфокусирован именно её трек, а не
                        # старый сохранённый трек каталога.
                        self._disk_track = self._local_track
                        self._disk_track_restored = not orbit_was_playing
                        self._disk_position = self._local_position
                        self._disk_duration = self._local_duration
                    if self._disk_track is not None:
                        self._restore_disk_ui()
                elif (
                    previous != "disk"
                    and self._disk_track is not None
                    and (
                        not self._disk_track_restored
                        or self.player.is_playing
                    )
                ):
                    if self.player.is_playing:
                        self.player.pause()
                    self._restore_disk_ui()
            # В «Проводнике» без выбранного трека нижний плеер и его
            # ручные кнопки (таймер, скорость, повтор) должны быть скрыты.
            # Восстановленный при запуске трек ещё не выбран пользователем.
            disk_active = bool(
                (
                    self._disk_track is not None
                    and not self._disk_track_restored
                )
                or (
                    self._play_context == "local"
                    and self._local_orbit_active
                    and self._player_context == "local"
                )
                or (
                    self.player.is_playing
                    and self._player_context == "disk"
                )
            )
            self.radio_page.set_disk_track_active(disk_active)
            sync_repeat = getattr(self, "_sync_repeat_ui_for_mode", None)
            if callable(sync_repeat):
                sync_repeat(mode)
            sync_speed = getattr(self, "_sync_tab_speed_ui", None)
            if callable(sync_speed):
                sync_speed(mode)
            self._update_header()
            return
        if mode == "likes":
            if (
                self._orbit_shuffle_active
                and self._audio_context == "wave"
                and self._audio_track is not None
            ):
                self._likes_track = self._audio_track
            # Орбита не должна звучать в «Звёздах»: останавливаем её сразу,
            # сохраняя позицию для возврата.
            wave_active = (
                self._play_context == "wave"
                or self._player_context == "wave"
            )
            if continuous:
                self._restore_tab_ui_paused("likes")
            if not continuous:
                if wave_active:
                    if (
                        self._player_context == "wave"
                        and self.player.has_source
                    ):
                        self._wave_position = max(
                            0, int(self.player.position)
                        )
                        duration = int(self.player.duration or 0)
                        if duration > 0:
                            self._wave_duration = duration
                    if self.player.is_playing:
                        self.player.pause()
                    if self._loading_track_id is not None:
                        self._cancel_load()
                if self._likes_track is not None:
                    self._restore_likes_ui()
                    QTimer.singleShot(0, self._center_likes_track)
                else:
                    # До запуска трека в «Звёздах» нет ни выбора,
                    # ни нижнего плеера — как в «Проводнике».
                    self._play_context = "likes"
                    self._current = None
                    self.likes_page.list.set_playing(None)
                    self.likes_page.list.set_play_state(False)
                    self._sync_likes_playback_active()
            retry_likes = bool(
                getattr(self, "_likes_ids_failed", False)
                and not self.likes_page.list.tracks
                and not self._likes_loading
            )
            if retry_likes:
                self._likes_ids_failed = False
                self._likes_ids_retries = 0
                self._likes_started = False
                self._likes_ids_loaded = False
                self._load_likes_ids()
            elif not self._likes_started:
                self._load_likes(reset=True)
            if self._likes_waiting_for_data():
                self._show_likes_loading()
            else:
                self._finish_likes_render()
            self._scan_downloads()
            sync_repeat = getattr(self, "_sync_repeat_ui_for_mode", None)
            if callable(sync_repeat):
                sync_repeat(mode)
            sync_speed = getattr(self, "_sync_tab_speed_ui", None)
            if callable(sync_speed):
                sync_speed(mode)
            return
        if (
            previous not in {"likes", "search"}
            and self._player_context not in (None, "wave", "local")
            and not (preserve and self._player_context == "disk")
            and not continuous
        ):
            self.player.clear()
            self._player_context = None
        if (
            previous != mode
            and mode != "search"
            and not (preserve and self._player_context == "disk")
            and not self._local_orbit_active
            and not continuous
        ):
            self._restore_wave_ui()
        elif mode == "wave" and continuous:
            self.radio_page.set_ambient_enabled(True)
            self._restore_tab_ui_paused("wave")
        if mode == "wave" and self._local_orbit_active and not continuous:
            self._restore_local_orbit_ui()
            self.radio_page.ensure_player_visible()
        if (
            mode == "wave"
            and self.radio_page._guest_mode
            and not self._local_orbit_active
            and not continuous
            and self._guest_orbit_tracks
        ):
            self._local_orbit_folder = None
            self._local_orbit_recursive = False
            self._start_local_orbit(
                self._guest_orbit_tracks,
                start_track=self._guest_orbit_track,
                paused=True,
            )
        if mode == "wave":
            # В «Орбите» плеер виден всегда, даже до запуска трека,
            # чтобы его можно было запустить с этой вкладки.
            self.radio_page.ensure_player_visible()
        sync_repeat = getattr(self, "_sync_repeat_ui_for_mode", None)
        if callable(sync_repeat):
            sync_repeat(mode)
        sync_speed = getattr(self, "_sync_tab_speed_ui", None)
        if callable(sync_speed):
            sync_speed(mode)
        self._update_header()

    def _echo_ready(self) -> bool:
        return not self.offline and bool(self.service.is_ready)

    def _load_echo_catalog(self) -> None:
        if not self._echo_ready():
            self.radio_page.set_echo_catalog_error(
                "В офлайн-режиме подборки недоступны"
            )
            return
        if self.radio_page.has_echo_catalog():
            return
        loader = getattr(self.service, "echo_catalog", None)
        if loader is None:
            self.radio_page.set_echo_catalog_error("Подборки недоступны")
            return
        run_task(
            loader,
            on_done=self.radio_page.set_echo_catalog,
            on_error=self.radio_page.set_echo_catalog_error,
        )

    def _play_echo_track(self, track: Track, page) -> None:  # noqa: ANN001
        from_playlist = page is self.radio_page.echo_playlist_tracks
        self.radio_page.set_echo_active_playlist(
            self.radio_page.opened_playlist_key()
            if from_playlist
            else ""
        )
        self._echo_tracks = list(page.tracks)
        self._echo_active_list = page
        self._play_track(track, context="echo")
        QTimer.singleShot(
            0,
            lambda: self.radio_page.center_echo_track(int(track.id)),
        )

    def _on_echo_search(self, text: str) -> None:
        if not self._echo_ready():
            self.radio_page.set_echo_status(
                "Поиск недоступен в офлайн-режиме"
            )
            return
        search = getattr(self.service, "search_tracks", None)
        if search is None:
            self.radio_page.set_echo_status("Поиск недоступен")
            return
        self.radio_page.set_echo_status("Собираем…")
        run_task(
            search,
            text,
            on_done=self._echo_search_done,
            on_error=self.radio_page.set_echo_status,
        )

    def _echo_search_done(self, tracks: list[Track]) -> None:
        self.radio_page.set_echo_tracks(tracks, self.service.is_liked)

    def _on_echo_genre(self, metatag_id: str) -> None:
        if not self._echo_ready():
            self.radio_page.set_genre_playlists_error(
                "В офлайн-режиме подборки недоступны"
            )
            return
        loader = getattr(self.service, "genre_playlists", None)
        if loader is None:
            self.radio_page.set_genre_playlists_error("Плейлисты недоступны")
            return
        run_task(
            loader,
            metatag_id,
            on_done=self.radio_page.set_genre_playlists,
            on_error=self.radio_page.set_genre_playlists_error,
        )

    def _on_echo_playlist(self, playlist: dict) -> None:
        if not self._echo_ready():
            self.radio_page.set_echo_status(
                "В офлайн-режиме плейлисты недоступны"
            )
            return
        album_id = int(playlist.get("album_id") or 0)
        if album_id > 0:
            loader = getattr(self.service, "echo_album_tracks", None)
        else:
            loader = getattr(self.service, "genre_playlist_tracks", None)
        if loader is None:
            self.radio_page.set_echo_status("Плейлист недоступен")
            return
        self.radio_page.set_echo_status("Собираем…")
        token = self.radio_page.playlist_request_token()
        run_task(
            loader,
            album_id if album_id > 0 else playlist,
            on_done=lambda tracks: self._echo_playlist_done(
                tracks, token
            ),
            on_error=lambda message: self._echo_playlist_error(
                message, token
            ),
        )

    def _echo_playlist_error(self, message: str, token: int) -> None:
        if token != self.radio_page.playlist_request_token():
            return
        self.radio_page.set_echo_status(message)

    def _echo_playlist_done(
        self, tracks: list[Track], token: int
    ) -> None:
        if token != self.radio_page.playlist_request_token():
            return
        page = self.radio_page.echo_playlist_tracks
        self.radio_page.set_echo_playlist_tracks(
            tracks, self.service.is_liked
        )
        page.set_downloaded_ids(self._downloaded_ids)
        if self._play_context == "echo":
            self._echo_tracks = list(tracks)
            self._echo_active_list = page
        if self._current is not None:
            page.set_playing(int(self._current.id))
            if self._find_index(list(tracks), self._current) >= 0:
                QTimer.singleShot(
                    0,
                    lambda: self.radio_page.center_echo_track(
                        int(self._current.id), animated=False
                    ),
                )

    def _on_echo_playlist_back(self) -> None:
        if self._mode != "search":
            return
        self.radio_page.show_playlist_view(False)

    def _save_likes_state(self) -> None:
        if self._play_context != "likes" or self._current is None:
            return
        self._likes_track = self._current
        if self._player_context == "likes" and self.player.has_source:
            self._likes_position = max(0, int(self.player.position))
        self.save_playback_state()

    def _save_disk_state(self) -> None:
        if self._play_context != "disk" or self._current is None:
            return
        self._disk_track = self._current
        if self._player_context == "disk" and self.player.has_source:
            self._disk_position = max(0, int(self.player.position))
            duration = int(self.player.duration or 0)
            if duration > 0:
                self._disk_duration = duration
        self.save_playback_state()

    def _stop_disk_playback(self) -> None:
        # Даже если источник уже принадлежит другому разделу, индикатор
        # выбранного трека «Проводника» не должен оставаться активным.
        self.radio_page.set_disk_track_active(False)
        self.disk_page.set_play_state(False)
        if self._player_context != "disk":
            return
        self.player.clear()
        self._player_context = None
        self.radio_page.set_local_repeat_enabled(False)
        self.radio_page.set_speed_locked(False)
        self._clear_track_info()
        sync_repeat = getattr(self, "_sync_repeat_ui_for_mode", None)
        if callable(sync_repeat):
            sync_repeat(getattr(self, "_mode", "wave"))
        else:
            self.radio_page.set_repeat_mode(
                "track" if self._repeat else "off"
            )

    def _restore_saved_disk_track(self) -> None:
        if not self.settings.remember_position:
            return
        if self._disk_track is not None:
            return
        saved = self.settings.disk_track_path
        if not saved:
            return
        tracks = self.disk_page.tracks
        if not tracks:
            return
        saved_path = Path(saved)
        saved_position = max(0, int(self.settings.disk_position))
        candidates = [
            item
            for item in tracks
            if Path(getattr(item, "path", "")) == saved_path
        ]
        track = next(
            (
                item
                for item in candidates
                if getattr(item, "is_cue_segment", False)
                and int(getattr(item, "cue_start_ms", 0) or 0)
                <= saved_position
                <= int(getattr(item, "cue_end_ms", 0) or 0)
            ),
            None,
        )
        if track is None and candidates:
            track = candidates[0]
        if track is None:
            self.settings.disk_track_path = ""
            self.settings.disk_position = 0
            self.settings.disk_saved_at = 0
            return
        self._disk_track = track
        # Восстановленный трек показываем в «Проводнике» сразу:
        # пользователь включил запоминание трека и позиции.
        self._disk_track_restored = False
        self._disk_user_track = False
        duration = _timeline_duration_for(track)
        self._disk_duration = duration
        position = saved_position
        if duration > 0:
            position = min(position, duration)
        self._disk_position = position
        if self._mode == "disk":
            # Библиотека дочиталась уже в «Проводнике»: сразу
            # показываем сохранённый трек и его место в списке.
            self._restore_disk_ui()
            if not self._pending_local_orbit_restore:
                self._schedule_restored_disk_autoplay(track, position)

    def _schedule_restored_disk_autoplay(
        self, track, position: int  # noqa: ANN001
    ) -> None:
        """Запускает восстановленный трек «Проводника» при старте."""
        if not self.settings.autoplay_on_start or track is None:
            return
        if self._player_context == "disk" and self.player.has_source:
            return
        start_at = max(0, int(position))
        QTimer.singleShot(
            0,
            lambda: self._play_disk_track(
                track, start_at=start_at, force=True
            ),
        )

    def _on_disk_scan_started(self) -> None:
        self.radio_page.set_disk_ready(False)
        # При пересканировании id треков пересчитываются: старый
        # индикатор воспроизведения мог бы подсветить чужую папку.
        self.disk_page.set_current(None)
        self.disk_page.set_play_state(False)

    def _sync_disk_state_after_scan(self) -> None:
        """Сопоставляет текущие треки с новой библиотекой по путям и тегам."""
        tracks = self.disk_page.tracks
        mapping = {
            _track_path_key(track): track
            for track in tracks
            if _track_path_key(track)
        }
        if getattr(self, "_local_orbit_folder", None) is not None:
            self._refresh_local_orbit_after_scan(tracks)
        if self._disk_track is not None:
            found = _match_scanned_track(self._disk_track, tracks)
            renamed = bool(
                found is not None
                and _track_path_key(found) != _track_path_key(self._disk_track)
            )
            self._disk_track = found
            if renamed and self._play_context == "disk":
                self._current = found
                self._audio_track = found
                self._refresh_playing_track_metadata(found)
        current = self._current
        if current is not None and self._play_context == "disk":
            found = mapping.get(_track_path_key(current))
            if found is None:
                found = _match_scanned_track(current, tracks)
            if found is not None:
                self._current = found
            else:
                # Файл удалён: не оставляем «играющий» индикатор.
                self.player.stop()
                self._player_context = None
                self._current = None
                self._disk_track = None
                self.radio_page.set_playing(False)
                self.play_button.set_mode("play")
        if self._disk_track is not None:
            self.disk_page.set_current(int(self._disk_track.id))
            self.disk_page.set_play_state(
                self._player_context == "disk" and self.player.is_playing
            )
            self._remember_disk_track_index(self._disk_track)
            if self._local_orbit_active and self._play_context == "local":
                self.disk_page.reveal_track(
                    int(self._disk_track.id), animated=False
                )
                self._disk_focused_track_id = int(self._disk_track.id)
        else:
            self.disk_page.set_current(None)
            self.disk_page.set_play_state(False)

    def _refresh_local_orbit_after_scan(self, tracks) -> None:  # noqa: ANN001
        """Обновляет очередь локальной орбиты после пересканирования."""
        scope = self.disk_page.orbit_tracks_for_folder(
            Path(self._local_orbit_folder), self._local_orbit_recursive
        )
        if not scope:
            return
        resolved: list = []
        used: set[int] = set()
        for old in self._local_orbit_tracks:
            match = _match_scanned_track(old, scope, used)
            if match is not None:
                resolved.append(match)
                used.add(id(match))
        for item in scope:
            if id(item) not in used:
                resolved.append(item)
        self._local_orbit_tracks = resolved
        if self._local_track is not None:
            match = _match_scanned_track(self._local_track, resolved)
            if match is not None:
                self._local_track = match
                if self._play_context == "local":
                    self._current = match
                    self._local_duration = _timeline_duration_for(match)
                    if self._local_duration > 0:
                        self._local_position = min(
                            self._local_position, self._local_duration
                        )
                    if self._audio_context == "local":
                        self._refresh_playing_track_metadata(match)
                # Звучать может другой источник (например, трек
                # «Проводника» в фоне): не подменяем фактически
                # играющий трек обновлённым треком орбиты.
                if self._audio_context == "local":
                    self._audio_track = match
        self._local_orbit_index = self._find_index(
            self._local_orbit_tracks, self._local_track
        )

    def _refresh_playing_track_metadata(self, track) -> None:  # noqa: ANN001
        if track is None:
            return
        self.player_title.setText(track_title(track))
        self.player_meta.setText(track_meta(track))
        self.radio_page.replace_track_metadata(track, False)

    def _restore_disk_ui(self) -> None:
        track = self._disk_track
        if track is None:
            return
        duration = self._disk_duration or _timeline_duration_for(track)
        position = self._disk_position
        if duration > 0:
            position = max(0, min(position, duration))
        self._play_context = "disk"
        self._current = track
        self._remember_disk_track_index(track)
        self.radio_page.set_local_repeat_enabled(True)
        self.radio_page.set_disk_track_active(True)
        self.radio_page.set_repeat_mode(self._disk_repeat_mode)
        self.player_title.setText(track_title(track))
        self.player_meta.setText(track_meta(track))
        self.player_cover.set_url(
            track_cover_url(track, "400x400"), "400x400"
        )
        self.radio_page.set_track(
            track,
            False,
            duration=duration,
            position=position,
            markers=_seek_markers_for(track),
        )
        self.radio_page.set_track_downloaded(False)
        _sync_player_bookmark_state_for(self, track)
        _apply_seek_markers_for(self, track)
        stream_url = str(getattr(track, "stream_url", "") or "")
        self._pending_bitrate_text = (
            "Интернет-радио"
            if stream_url
            else self._bitrate_text(Path(track.path), track)
        )
        self._pending_format_info = (
            ""
            if stream_url
            else self._format_info_text(Path(track.path), track)
        )
        self.radio_page.set_bitrate("")
        self.radio_page.set_format_info("")
        self.radio_page.set_speed_locked(bool(stream_url))
        if stream_url:
            apply_rate = getattr(self, "_apply_rate", None)
            if callable(apply_rate):
                apply_rate(1.0)
        else:
            apply_speed = getattr(self, "_apply_speed_for_context", None)
            if callable(apply_speed):
                apply_speed("disk")
        self.radio_page.set_duration(duration)
        self.radio_page.set_position(position)
        self.radio_page.set_playing(False)
        self.disk_page.set_current(int(track.id))
        self.disk_page.set_play_state(False)
        self._apply_position_ui(duration, position)
        QTimer.singleShot(0, self._center_disk_track)

    def _center_disk_track(self) -> None:
        if self._mode != "disk" or self._play_context != "disk":
            return
        if self._current is None:
            return
        focus = getattr(self.disk_page, "focus_track", None)
        if focus is not None:
            focus(self._current, animated=False)
        else:
            self.disk_page.reveal_track(
                int(self._current.id), animated=False
            )
        self._disk_focused_track_id = int(self._current.id)

    def _clear_inactive_playback_lists(self, active_context: str | None) -> None:
        """Гасит диски во вкладках, где сейчас не играет их плеер."""
        if active_context != "likes":
            likes = getattr(self, "likes_page", None)
            proxy = getattr(likes, "list", None)
            if proxy is not None:
                proxy.set_play_state(False)
        if active_context != "album":
            album = getattr(self, "album_page", None)
            if album is not None:
                album.set_play_state(False)
        if active_context not in {"disk", "local"}:
            disk = getattr(self, "disk_page", None)
            if disk is not None:
                disk.set_play_state(False)
        if active_context != "echo":
            radio = getattr(self, "radio_page", None)
            if radio is not None:
                for page in (
                    getattr(radio, "echo_tracks", None),
                    getattr(radio, "echo_playlist_tracks", None),
                    getattr(radio, "echo_playlist_tiles", None),
                ):
                    setter = getattr(page, "set_play_state", None)
                    if callable(setter):
                        setter(False)

    def _sync_likes_playback_active(self) -> None:
        self.radio_page.set_likes_playback_active(
            self._play_context == "likes" and self._current is not None
        )

    def _sync_album_playback_active(self) -> None:
        active = self._current is not None and (
            self._play_context == "album"
            or (
                self._play_context == "likes"
                and (
                    self.player.has_source
                    or self._loading_track_id is not None
                )
            )
        )
        self.radio_page.set_album_playback_active(active)

    def _current_album_focus_id(self) -> int:
        if self._play_context == "album" and self._album_id > 0:
            return int(self._album_id)
        if self._current is None:
            return 0
        for album in getattr(self._current, "albums", None) or []:
            try:
                return int(album.id)
            except (TypeError, ValueError, AttributeError):
                continue
        return 0

    def _resolve_albums_focus(self, albums) -> int:
        """ID альбома текущего трека среди реально загруженных альбомов."""
        available = {
            int(getattr(album, "id", 0) or 0) for album in albums
        }
        candidates: list[int] = []

        def add(value) -> None:  # noqa: ANN001
            try:
                album_id = int(value or 0)
            except (TypeError, ValueError):
                return
            if album_id > 0 and album_id not in candidates:
                candidates.append(album_id)

        add(self._current_album_focus_id())
        add(self._albums_focus_album_id)
        add(self._album_id)
        for album in getattr(self._current, "albums", None) or []:
            add(getattr(album, "id", 0))
        for album_id in candidates:
            if album_id in available:
                return album_id
        return 0

    @staticmethod
    def _album_artist_ids(album) -> set[int]:  # noqa: ANN001
        result: set[int] = set()
        for artist in getattr(album, "artists", None) or []:
            try:
                value = int(getattr(artist, "id", 0) or 0)
            except (TypeError, ValueError):
                continue
            if value > 0:
                result.add(value)
        return result

    def _merge_focus_album(self, albums: list, artist_id: int) -> list:
        """Добавляет альбом играющего трека, если API его не отдал.

        Некоторые релизы есть в треках и на странице альбома, но
        отсутствуют в списке дискографии исполнителя. Тогда «Все
        альбомы» должны всё равно показать и подсветить этот альбом.
        """
        result = list(albums or [])
        existing = {
            int(getattr(album, "id", 0) or 0) for album in result
        }
        extra: list = []
        candidates: list = list(
            getattr(self._current, "albums", None) or []
        )
        album_obj = getattr(self, "_album_obj", None)
        if album_obj is not None:
            candidates.append(album_obj)
        for album in candidates:
            try:
                album_id = int(getattr(album, "id", 0) or 0)
            except (TypeError, ValueError):
                continue
            if album_id <= 0 or album_id in existing:
                continue
            if artist_id not in self._album_artist_ids(album):
                continue
            existing.add(album_id)
            extra.append(album)

        def year_of(album) -> int:  # noqa: ANN001
            try:
                return int(getattr(album, "year", 0) or 0)
            except (TypeError, ValueError):
                return 0

        for album in extra:
            year = year_of(album)
            index = len(result)
            for position, item in enumerate(result):
                item_year = year_of(item)
                if item_year and (year <= 0 or item_year < year):
                    index = position
                    break
            result.insert(index, album)
        return result

    def _albums_playback_focus(self) -> int:
        """Альбом для индикатора на «Всех альбомах» в текущем режиме."""
        if self._mode == "albums":
            return self._resolve_albums_focus(self.albums_page.albums)
        return self._current_album_focus_id()

    def _stop_likes_playback(self) -> None:
        if self._loading_track_id is not None:
            self._cancel_load()
        self._clear_track_info()
        if self._player_context not in (None, "wave"):
            self._player_context = None
            self.player.clear()
        self.radio_page.set_likes_playback_active(False)

    def _cancel_load(self) -> None:
        self._play_token += 1
        self._load_watchdog.stop()
        self._switching = False
        if self._loading_track_id is not None:
            self.likes_page.list.set_loading(self._loading_track_id, False)
            if self._echo_active_list is not None:
                self._echo_active_list.set_loading(
                    self._loading_track_id, False
                )
            self._loading_track_id = None
        self.play_button.set_mode("play")
        self.radio_page.set_loading(False)
        self.radio_page.release_loading()

    def _restore_wave_ui(self) -> None:
        self.radio_page.set_ambient_enabled(True)
        self._sync_orbit_repeat_ui()
        self._play_context = "wave"
        track = self._wave_track
        if track is None and self._wave_tracks:
            track = self._wave_tracks[0]
            self._wave_track = track
        self._current = track
        if track is None:
            return
        playing = (
            self._player_context == "wave"
            and self.player.has_source
            and self.player.is_playing
        )
        if not playing:
            # Не теряем данные о треке: при возобновлении с паузы
            # битрейт должен вернуться без повторной загрузки.
            self._prepare_track_info(track)
        position = int(self.player.position) if playing else self._wave_position
        self.radio_page.set_loading(False)
        self.radio_page.set_track(track, self._is_liked(int(track.id)))
        self.radio_page.set_duration(self._wave_duration)
        self.radio_page.set_position(position)
        self.radio_page.set_playing(playing)
        self._apply_position_ui(self._wave_duration, position)

    def _restore_likes_ui(self) -> None:
        track = self._likes_track
        if track is None:
            return
        duration = self._likes_duration or int(
            getattr(track, "duration_ms", 0) or 0
        )
        position = self._likes_position
        if duration > 0:
            position = max(0, min(position, duration))
        self._play_context = "likes"
        self._current = track
        self._clear_track_info()
        self.radio_page.set_local_repeat_enabled(False)
        if _stars_orbit_attached_for(self) or bool(
            getattr(self, "_orbit_link_source", None) == "likes"
            or getattr(self, "_orbit_shuffle_active", False)
            or getattr(self, "_orbit_shuffle_pool", None)
        ):
            self._likes_shuffle = False
            set_shuffle_cycle = getattr(
                self.radio_page, "set_orbit_shuffle_enabled", None
            )
            if callable(set_shuffle_cycle):
                set_shuffle_cycle(self._orbit_shuffle_cycle_active())
            orbit_mode = getattr(self, "_orbit_repeat_mode", None)
            repeat_mode = orbit_mode() if callable(orbit_mode) else "off"
        elif self._likes_shuffle:
            repeat_mode = "shuffle"
        else:
            repeat_mode = (
                "track" if getattr(self, "_likes_repeat", False) else "off"
            )
        self.radio_page.set_repeat_mode(repeat_mode)
        self._set_track_ui(track)
        self.radio_page.set_duration(duration)
        self.radio_page.set_position(position)
        self.radio_page.set_playing(False)
        self.likes_page.list.set_play_state(False)
        self._sync_likes_playback_active()
        self._apply_position_ui(duration, position)

    def _save_echo_state(self) -> None:
        if self._play_context != "echo" or self._current is None:
            return
        self._echo_track = self._current
        if self._player_context == "echo" and self.player.has_source:
            self._echo_position = max(0, int(self.player.position))
            duration = int(self.player.duration or 0)
            if duration > 0:
                self._echo_duration = duration

    def _stop_echo_playback(self) -> None:
        if self._loading_track_id is not None:
            self._cancel_load()
        self._clear_track_info()
        if self._player_context not in (None, "wave"):
            self._player_context = None
            self.player.clear()
        self.radio_page.set_echo_playback(None, False)

    def _restore_echo_ui(self, keep_audio: bool = False) -> None:
        track = self._echo_track
        if track is None:
            return
        if (
            not keep_audio
            and self.player.has_source
            and self.player.is_playing
        ):
            if self._player_context == "echo":
                self._echo_position = max(0, int(self.player.position))
            self.player.pause()
        duration = self._echo_duration or int(
            getattr(track, "duration_ms", 0) or 0
        )
        position = self._echo_position
        if duration > 0:
            position = max(0, min(position, duration))
        self._play_context = "echo"
        self._current = track
        self.radio_page.set_loading(False)
        self.radio_page.release_loading()
        self._clear_track_info()
        self._set_track_ui(track)
        self.radio_page.set_duration(duration)
        self.radio_page.set_position(position)
        self.radio_page.set_playing(False)
        self.radio_page.set_echo_playback(int(track.id), False)
        self.radio_page.set_local_repeat_enabled(False)
        self.radio_page.set_orbit_shuffle_enabled(False)
        self.radio_page.set_repeat_mode(
            "track" if getattr(self, "_echo_repeat", False) else "off"
        )
        for page in (
            self.radio_page.echo_tracks,
            self.radio_page.echo_playlist_tracks,
            self.radio_page.echo_playlist_tiles,
        ):
            page.set_play_state(False)
            page.set_playing(int(track.id))
        self._apply_position_ui(duration, position)
        QTimer.singleShot(
            0,
            lambda: self.radio_page.center_echo_track(
                int(track.id), animated=False
            ),
        )

    def _mark_visible_playing(self) -> None:
        track = self._current
        if track is None:
            return
        playing = self.player.is_playing
        self.radio_page.set_playing(playing)
        if self.player.has_source:
            duration = max(0, int(self.player.duration))
            if duration > 0:
                self.radio_page.set_duration(duration)
            self.radio_page.set_position(int(self.player.position))
        if self._play_context == "disk":
            self.disk_page.set_play_state(playing)
        elif self._play_context == "likes":
            self.likes_page.list.set_playing(int(track.id))
            self.likes_page.list.set_play_state(playing)
            self._sync_likes_playback_active()
        elif self._play_context == "echo":
            self.radio_page.set_echo_playback(int(track.id), playing)

    def _sync_local_orbit_disk_ui(
        self, track, playing: bool  # noqa: ANN001
    ) -> None:
        """Обновляет выделение и индикатор локального трека в «Проводнике»."""
        if self._mode != "disk" or track is None:
            return
        self._disk_track = track
        self._disk_position = max(0, int(self._local_position))
        self._disk_duration = max(0, int(self._local_duration))
        self.disk_page.set_current(int(track.id))
        self.disk_page.set_play_state(bool(playing))
        focus = getattr(self.disk_page, "focus_track", None)
        if focus is not None:
            focus(track, animated=False)
        else:
            self.disk_page.reveal_track(int(track.id), animated=False)
        self._disk_focused_track_id = int(track.id)

    def _show_local_orbit_on_disk(self) -> None:
        """Показывает закреплённый локальный трек в «Проводнике»."""
        track = self._local_track or self._current
        if track is None:
            return
        self._disk_track = track
        self._disk_track_restored = False
        self._disk_position = max(0, int(self._local_position))
        self._disk_duration = max(0, int(self._local_duration))
        self._play_context = "local"
        self._current = track
        self.radio_page.set_local_orbit(True)
        self.radio_page.set_local_repeat_enabled(True)
        set_disk_active = getattr(
            self.radio_page, "set_disk_track_active", None
        )
        if set_disk_active is not None:
            set_disk_active(True)
        self.radio_page.set_repeat_mode(self._disk_repeat_mode)
        self.radio_page.set_track(
            track,
            False,
            duration=self._disk_duration,
            position=self._disk_position,
            markers=_seek_markers_for(track),
        )
        self.radio_page.set_track_downloaded(False)
        _apply_seek_markers_for(self, track)
        self.radio_page.set_local_bookmarked(
            self.disk_page.track_bookmarked(track)
        )
        stream_url = str(getattr(track, "stream_url", "") or "")
        self._pending_bitrate_text = (
            "Интернет-радио"
            if stream_url
            else self._bitrate_text(Path(track.path), track)
        )
        self._pending_format_info = (
            ""
            if stream_url
            else self._format_info_text(Path(track.path), track)
        )
        self.radio_page.set_bitrate("")
        self.radio_page.set_format_info("")
        self.radio_page.set_speed_locked(bool(stream_url))
        if stream_url:
            apply_rate = getattr(self, "_apply_rate", None)
            if callable(apply_rate):
                apply_rate(1.0)
        else:
            apply_speed = getattr(self, "_apply_speed_for_context", None)
            if callable(apply_speed):
                apply_speed("local")
        playing = self._player_context == "local" and self.player.is_playing
        self.radio_page.set_duration(self._disk_duration)
        self.radio_page.set_position(self._disk_position)
        self.radio_page.set_playing(playing)
        self.disk_page.set_current(int(track.id))
        self.disk_page.set_play_state(playing)
        focus = getattr(self.disk_page, "focus_track", None)
        if focus is not None:
            # Активный трек орбиты всегда открываем и центрируем, даже
            # если плеер ещё не успел сообщить is_playing после старта.
            focus(track, animated=False)
        else:
            self.disk_page.reveal_track(int(track.id), animated=False)
        self._disk_focused_track_id = int(track.id)
        self._apply_position_ui(self._disk_duration, self._disk_position)
        self.radio_page.ensure_player_visible()
        if playing:
            self._flush_track_info()

    def _restore_tab_ui_paused(self, mode: str) -> None:
        """Показывает трек вкладки, не трогая фоновое воспроизведение."""
        if self._local_orbit_active and mode not in {"wave", "disk"}:
            self.radio_page.set_local_orbit(False, keep_caption=True)
        audio_track = getattr(self, "_audio_track", None)
        owns = bool(
            audio_track is not None
            and self._audio_context == mode
            and self._player_context == mode
        )

        def track_owned(track) -> bool:  # noqa: ANN001
            return bool(
                owns
                and track is not None
                and audio_track is not None
                and int(track.id) == int(audio_track.id)
            )

        if mode == "disk":
            active_context = self._audio_context or self._player_context
            if (
                active_context == "disk"
                and self._audio_track is not None
            ):
                # В фоне звучит локальный трек «Проводника»: показываем
                # именно его, а не запаркованную орбиту.
                track = self._audio_track
                self._disk_track = track
                self._disk_track_restored = False
                self._disk_user_track = True
                self._restore_disk_ui()
                self.radio_page.ensure_player_visible()
                self._mark_visible_playing()
                focus = getattr(self.disk_page, "focus_track", None)
                if focus is not None:
                    focus(track, animated=False)
                return
            if (
                self._local_orbit_active
                and self._local_track is not None
                and active_context in {None, "local"}
            ):
                self._show_local_orbit_on_disk()
                return
            if self._disk_track is None:
                self._restore_saved_disk_track()
            track = self._disk_track
            if track is None:
                self._play_context = "disk"
                self._current = None
                self.disk_page.set_current(None)
                self.disk_page.set_play_state(False)
                self.radio_page.set_disk_track_active(False)
                self.radio_page.clear()
                return
            self._restore_disk_ui()
            self.radio_page.ensure_player_visible()
            if track_owned(track):
                self._mark_visible_playing()
            return
        if mode == "likes":
            orbit_in_likes = bool(
                (
                    self._orbit_shuffle_active
                    or getattr(self, "_orbit_shuffle_pool", None)
                    or (
                        getattr(self, "offline", False)
                        and self._audio_context == "wave"
                    )
                )
                and self._audio_context == "wave"
                and self._audio_track is not None
            )
            if orbit_in_likes:
                # Перемешанная из «Звёзд» орбита: показываем в «Звёздах»
                # реально играющий трек, а не прошлый выбранный.
                self._likes_track = self._audio_track
            track = self._likes_track
            if track is None:
                self._play_context = "likes"
                self._current = None
                self.likes_page.list.set_playing(None)
                self.likes_page.list.set_play_state(False)
                self._sync_likes_playback_active()
                self.radio_page.clear()
                return
            self._restore_likes_ui()
            self.radio_page.ensure_player_visible()
            shuffle_playing = (
                orbit_in_likes
                and int(track.id) == int(self._audio_track.id)
                and self.player.is_playing
            )
            if track_owned(track) or shuffle_playing:
                self._mark_visible_playing()
            QTimer.singleShot(0, self._center_likes_track)
            return
        if mode == "search":
            track = self._echo_track
            if track is None:
                self._play_context = "echo"
                self._current = None
                self.radio_page.echo_tracks.set_playing(None)
                self.radio_page.echo_playlist_tracks.set_playing(None)
                self.radio_page.echo_playlist_tiles.set_playing(None)
                self.radio_page.set_echo_playback(None, False)
                self.radio_page.clear()
                return
            self._restore_echo_ui(keep_audio=True)
            self.radio_page.ensure_player_visible()
            if track_owned(track):
                self._mark_visible_playing()
            return
        if self._local_orbit_active:
            self._restore_local_orbit_ui()
            self.radio_page.ensure_player_visible()
            return
        track = self._wave_track
        if track is None and self._wave_tracks:
            track = self._wave_tracks[0]
            self._wave_track = track
        if track is None:
            self._play_context = "wave"
            self._current = None
            self.radio_page.clear()
            return
        self._restore_wave_ui()
        self.radio_page.ensure_player_visible()
        if track_owned(track):
            self._mark_visible_playing()

    def _apply_position_ui(self, duration: int, position: int) -> None:
        self.seek.setRange(0, max(0, int(duration)))
        self.seek.setValue(max(0, int(position)))
        self.seek.setEnabled(duration > 0)
        self.time_total.setText(format_duration(duration))
        self.time_current.setText(format_duration(position))
        self.play_button.set_mode("play")

    def _center_likes_track(self) -> None:
        if self._mode != "likes" or self._play_context != "likes":
            return
        if self._current is None:
            return
        self.likes_page.scroll_to_track(
            int(self._current.id), animated=False
        )
        self._likes_focused_track_id = int(self._current.id)

    def _center_album_track(self) -> None:
        """Центрирует текущий трек в списке альбома, как «Звёзды»."""
        if self._mode != "album" or self._current is None:
            return
        track_id = int(self._current.id)
        self.album_page.reveal_track(track_id)

    def _open_current_album(self) -> None:
        if self.offline:
            self._toast("В офлайн-режиме альбомы недоступны")
            return
        track = self._current or self._radio_display_track()
        if track is None:
            self._toast("Сначала включите трек")
            return
        if self._current is None:
            # Орбита уже показывает этот трек, хотя воспроизведение ещё
            # не началось. Запоминаем его как текущий для альбома.
            self._current = track
            if self._wave_track is None:
                self._wave_track = track
        albums = getattr(track, "albums", None) or []
        if not albums:
            self._toast("У этого трека нет альбома")
            return
        try:
            album_id = int(albums[0].id)
        except (TypeError, ValueError, AttributeError):
            self._toast("У этого трека нет альбома")
            return
        self._open_album(album_id)

    def _open_album(
        self, album_id: int, from_albums: bool = False
    ) -> None:
        if self._mode in {"wave", "likes"}:
            self._album_origin = self._mode
            self._album_from_albums = False
        elif self._mode == "albums" or from_albums:
            self._album_from_albums = True
        self._mode = "album"
        self._album_id = int(album_id)
        self._album_tracks = []
        self._album_title = ""
        self._album_obj = None
        self._album_played_id = 0
        if self._play_context == "likes":
            self._save_likes_state()
        self.radio_page.show_album(True)
        self.radio_page.set_active_tab("")
        self.album_page.show_loading()
        self._refresh_download_menu_states()
        self._album_token += 1
        token = self._album_token
        run_task(
            self.service.album_with_tracks,
            int(album_id),
            on_done=lambda result: self._on_album(result, token),
            on_error=lambda message: self._on_album_error(message, token),
        )

    def _on_album(self, result, token: int) -> None:
        if token != self._album_token or self._mode != "album":
            return
        album, tracks = result
        self._album_tracks = list(tracks)
        self._album_title = str(getattr(album, "title", "") or "")
        self._album_obj = album
        self.album_page.set_album(album, self._album_tracks, self._is_liked)
        self.album_page.list.set_downloaded_ids(self._downloaded_ids)
        QTimer.singleShot(0, self._center_album_track)
        self._refresh_download_menu_states()
        if (
            self._album_tracks
            and self.settings.download_covers
            and self.settings.download_layout != MODE_FLAT
        ):
            record = self._album_records.get(int(self._album_id)) or {}
            folder = record.get("folder")
            paths = list((record.get("tracks") or {}).values())
            if folder and any(Path(path).is_file() for path in paths):
                run_task(
                    self.service.ensure_covers_for,
                    self._album_tracks[0],
                    Path(folder),
                )
        if self._current is not None:
            self.album_page.set_playing(int(self._current.id))
            self.album_page.set_play_state(self.player.is_playing)

    def _on_album_error(self, message: str, token: int) -> None:
        if token != self._album_token or self._mode != "album":
            return
        self.album_page.show_error(
            f"Не удалось открыть альбом: {message}"
        )

    def _pause_album_for_mode(self, mode: str) -> None:
        """Ставит трек альбома на паузу при уходе на другую вкладку."""
        if mode not in {"likes", "search", "disk"}:
            return
        if self._play_context != "album":
            return
        if self._loading_track_id is not None:
            self._cancel_load()
        if self.player.is_playing:
            self.player.pause()

    def _close_album(self) -> None:
        if self._mode != "album":
            return
        if self._album_from_albums:
            self._album_from_albums = False
            self._mode = "albums"
            self._sync_album_playback_active()
            self.radio_page.show_album(False)
            self.radio_page.show_albums(True)
            self.radio_page.set_active_tab("")
            if self._play_context == "album":
                focus = self._current_album_focus_id()
                if focus > 0:
                    self.albums_page.set_playback(
                        focus, self.player.is_playing
                    )
                    # Назад из альбома — сразу в центре, без анимации.
                    self.albums_page.center_album(focus, animated=False)
            return
        self.switch_mode(self._album_origin)

    def _play_from_album(self, track: Track) -> None:
        self._play_track(track, context="album")
        self._center_album_track()

    def _open_all_albums(self, artist_id: int) -> None:
        if self.offline:
            self._toast("В офлайн-режиме альбомы недоступны")
            return
        artist_id = int(artist_id)
        if artist_id <= 0:
            self._toast("Не удалось определить исполнителя")
            return
        previous_mode = self._mode
        if self._mode in {"wave", "likes"}:
            self._album_origin = self._mode
            self._albums_parent_album_id = 0
        elif self._mode == "album":
            self._albums_parent_album_id = self._album_id
        self._mode = "albums"
        self._albums_artist_id = artist_id
        focus = self._current_album_focus_id()
        if focus <= 0 and previous_mode == "album" and self._album_id > 0:
            # У трека нет данных об альбоме, но мы пришли со страницы
            # альбома — подсветим именно её.
            focus = int(self._album_id)
        self._albums_focus_album_id = focus
        self._sync_album_playback_active()
        self.radio_page.show_albums(True)
        self.radio_page.set_active_tab("")
        self.radio_page.set_all_albums_downloaded(False)
        self.albums_page.show_loading()
        self._albums_token += 1
        token = self._albums_token
        run_task(
            self.service.artist_albums,
            artist_id,
            on_done=lambda albums: self._on_all_albums(albums, token),
            on_error=lambda message: self._on_all_albums_error(
                message, token
            ),
        )

    def _on_all_albums(self, albums, token: int) -> None:
        if token != self._albums_token or self._mode != "albums":
            return
        result = list(albums or [])
        if not result:
            self.albums_page.show_error("Альбомы не найдены")
            return
        result = self._merge_focus_album(result, self._albums_artist_id)
        self.albums_page.set_albums(result)
        focus = self._resolve_albums_focus(result)
        self._albums_focus_album_id = focus
        # Данные пришли позже, чем открылась страница: состояние плеера
        # могло измениться, пока шёл запрос.
        self._sync_album_playback_active()
        logger.info(
            "all-albums: track=%s albums=%s artist=%s focus=%s "
            "playing=%s source=%s count=%s merged=%s",
            int(getattr(self._current, "id", 0) or 0),
            [
                int(getattr(album, "id", 0) or 0)
                for album in (
                    getattr(self._current, "albums", None) or []
                )
            ],
            self._albums_artist_id,
            focus,
            self.player.is_playing,
            self.player.has_source,
            len(result),
            focus in {
                int(getattr(album, "id", 0) or 0)
                for album in (albums or [])
            },
        )
        self.albums_page.set_playback(focus, self.player.is_playing)
        if focus:
            for delay in (0, 60, 180):
                QTimer.singleShot(
                    delay,
                    lambda value=focus: self.albums_page.center_album(value),
                )
        self._refresh_download_menu_states()

    def _on_all_albums_error(self, message: str, token: int) -> None:
        if token != self._albums_token or self._mode != "albums":
            return
        self.albums_page.show_error(
            f"Не удалось загрузить альбомы: {message}"
        )

    def _open_album_from_albums(self, album_id: int) -> None:
        album_id = int(album_id)
        if album_id <= 0:
            return
        self._open_album(album_id, from_albums=True)

    def _close_all_albums(self) -> None:
        if self._mode != "albums":
            return
        parent = self._albums_parent_album_id
        self._album_from_albums = False
        self._mode = "album"
        self.radio_page.show_albums(False)
        if parent and parent != self._album_id:
            self._open_album(parent, from_albums=False)
            return
        if parent:
            self.radio_page.show_album(True)
            self.radio_page.set_active_tab("")
            return
        self.switch_mode(self._album_origin)

    def _on_tab_requested(self, mode: str) -> None:
        if self.radio_page._guest_mode and mode in {"likes", "search"}:
            return
        if (
            self.radio_page._guest_mode
            and mode == "wave"
            and not self._guest_orbit_tracks
        ):
            return
        if self.offline and mode == "search":
            return
        self.switch_mode(mode)

    @staticmethod
    def _folder_has_audio(folder: Path) -> bool:
        try:
            for _root, _dirs, names in os.walk(folder):
                for name in names:
                    if Path(name).suffix.lower() in AUDIO_SUFFIXES:
                        return True
        except OSError:
            return False
        return False

    def _change_stars_catalog(self) -> None:
        current = self.settings.download_dir
        folder = QFileDialog.getExistingDirectory(
            self.window(), "Каталог музыки", str(current)
        )
        if not folder:
            return
        self.settings.download_dir = Path(folder)
        target = self.settings.download_target
        self._download_drive_present = self._download_drive_available()
        if self._folder_has_audio(target):
            self._toast("Сканируем каталог…")
            self._scan_downloads()
        else:
            self._downloaded_ids = set()
            self._downloaded_album_ids = set()
            self.likes_page.list.set_downloaded_ids(set())
            self.album_page.list.set_downloaded_ids(set())
            self.albums_page.set_downloaded_album_ids(set())
            self._toast("В каталоге не найдено музыки")
            self._apply_star_bookmarks_to_disk()

    def _refresh_stars_catalog(self) -> None:
        self._scan_downloads()
        self._on_header_action()

    def _on_header_action(self) -> None:
        if self.offline:
            self._load_offline_likes_async()
            return
        # Обновление всегда перезапрашивает список id: так после офлайн-режима
        # возвращаются все треки «Звёзд», а не только скачанные.
        self.likes_page.show_loading("Загружаем «Звёзды»…")
        self._likes_ids_loaded = False
        self._likes_started = False
        self._likes_offset = 0
        self._feed_wanted = True
        self._likes_all_tracks = []
        self._likes_all_loaded = False
        self._likes_all_loading = False
        self._likes_all_request += 1
        self._load_likes_ids()

    # ------------------------------------------------------------------ data

    def _is_liked(self, track_id: int) -> bool:
        try:
            value = int(track_id)
        except (TypeError, ValueError):
            return False
        return value in self._liked_ui or self.service.is_liked(value)

    # ------------------------------------------------------- likes: all views

    def _on_likes_view_changed(self, mode: str) -> None:
        self.settings.likes_view = mode
        if mode == "list" and not self.likes_page.bookmarks_only:
            return
        self._ensure_likes_groups()

    def _on_likes_animated_covers_changed(self, active: bool) -> None:
        self.settings.likes_animated_covers = bool(active)

    def _on_likes_group_tiles_changed(self, active: bool) -> None:
        self.settings.likes_tiles_in_groups = bool(active)

    def _on_likes_tile_size_changed(self, value: int) -> None:
        self.settings.likes_tile_size = int(value)

    def _on_search_tiles_changed(self, active: bool) -> None:
        self.settings.search_tiles_in_groups = bool(active)

    def _on_search_tile_size_changed(self, value: int) -> None:
        self.settings.search_tile_size = int(value)

    def _on_search_animated_covers_changed(self, active: bool) -> None:
        self.settings.search_animated_covers = bool(active)

    def _on_orbit_animated_covers_changed(self, active: bool) -> None:
        self.settings.orbit_animated_covers = bool(active)

    def _on_bookmarks_filter_changed(self, only: bool) -> None:
        self.settings.likes_bookmarks_only = bool(only)
        if (
            only
            and self._likes_groups_required()
            and not self._likes_all_loaded
        ):
            self._ensure_likes_groups()
            if self._mode == "likes" and self._likes_waiting_for_data():
                self._show_likes_loading()

    @staticmethod
    def _normalized_local_path(path) -> str:  # noqa: ANN001
        return _normalized_local_path_cached(str(path))

    def _album_download_records(self) -> dict[int, dict]:
        try:
            return self.service.album_download_records()
        except Exception:  # noqa: BLE001
            return {}

    def _disk_bookmark_sets(self) -> tuple[set[str], set[str], set[str]]:
        data = self.settings.disk_bookmarks
        return (
            set(data["tracks"]),
            set(data["albums"]),
            set(data["artists"]),
        )

    def _save_disk_bookmarks(
        self, tracks: set[str], albums: set[str], artists: set[str]
    ) -> None:
        self.settings.disk_bookmarks = {
            "tracks": sorted(tracks),
            "albums": sorted(albums),
            "artists": sorted(artists),
        }
        try:
            self.disk_page.refresh_bookmarks()
        except Exception:  # noqa: BLE001
            pass

    def _path_in(self, values: set[str], path) -> bool:  # noqa: ANN001
        target = self._normalized_local_path(path)
        return any(
            self._normalized_local_path(value) == target
            for value in values
        )

    def _ensure_path_in(self, values: set[str], path) -> bool:  # noqa: ANN001
        """Добавляет путь в том виде, в котором он есть в библиотеке."""
        preferred = str(path)
        target = self._normalized_local_path(preferred)
        existing = {
            item
            for item in values
            if self._normalized_local_path(item) == target
        }
        if existing == {preferred}:
            return False
        values.difference_update(existing)
        values.add(preferred)
        return True

    def _disk_path_variant(self, path) -> Path:  # noqa: ANN001
        disk_page = getattr(self, "disk_page", None)
        if disk_page is not None:
            finder = getattr(disk_page, "find_track_path_variant", None)
            if callable(finder):
                found = finder(path)
                return found if found is not None else Path(path)
            target = self._normalized_local_path(path)
            for track in getattr(disk_page, "tracks", ()):
                if self._normalized_local_path(track.path) == target:
                    return track.path
        return Path(path)

    def _disk_folder_variant(self, folder) -> Path:  # noqa: ANN001
        disk_page = getattr(self, "disk_page", None)
        if disk_page is not None:
            finder = getattr(disk_page, "find_folder_path_variant", None)
            if callable(finder):
                found = finder(folder)
                return found if found is not None else Path(folder)
            target = self._normalized_local_path(folder)
            for track in getattr(disk_page, "tracks", ()):
                if self._normalized_local_path(track.folder) == target:
                    return track.folder
        return Path(folder)

    def _visible_star_bookmarks(self) -> dict[str, list]:
        """Закладки «Звёзд» без тех, что ждут отложенного удаления."""
        data = self.settings.bookmarks

        def kept(kind: str, values: list) -> list:
            return [
                value
                for value in values
                if (kind, str(value)) not in self._pending_star_bookmarks
            ]

        return {
            "tracks": kept("tracks", data["tracks"]),
            "albums": kept("albums", data["albums"]),
            "artists": kept("artists", data["artists"]),
        }

    def _apply_star_bookmarks_to_disk(self) -> None:
        """Переносит закладки «Звёзд» на скачанные файлы «Проводника»."""
        data = self._visible_star_bookmarks()
        tracks, albums, artists = self._disk_bookmark_sets()
        changed = False
        for raw in data["tracks"]:
            try:
                track_id = int(raw)
            except (TypeError, ValueError):
                continue
            path = self.service.downloaded_track_path(track_id)
            if path is None or not path.is_file():
                continue
            if self._ensure_path_in(
                tracks, self._disk_path_variant(path)
            ):
                changed = True
        records = self._album_download_records()
        for raw in data["albums"]:
            key = str(raw)
            if not key.startswith("album:"):
                continue
            try:
                album_id = int(key.split(":", 1)[1])
            except (TypeError, ValueError):
                continue
            record = records.get(album_id)
            folder = record.get("folder") if record else None
            if folder is None:
                continue
            try:
                if not Path(folder).is_dir():
                    continue
            except OSError:
                continue
            if self._ensure_path_in(
                albums, self._disk_folder_variant(folder)
            ):
                changed = True
        if changed:
            self._save_disk_bookmarks(tracks, albums, artists)

    def _mirror_star_bookmark(
        self,
        kind: str,
        value: int | str,
        enabled: bool,
        track_ids: set[int] | None = None,
    ) -> None:
        """Добавляет или убирает парную закладку в «Проводнике»."""
        tracks, albums, artists = self._disk_bookmark_sets()
        changed = False
        affected = set(track_ids or ())
        if kind == "tracks":
            try:
                affected.add(int(value))
            except (TypeError, ValueError):
                pass
        elif kind == "albums":
            key = str(value)
            if key.startswith("album:"):
                try:
                    album_id = int(key.split(":", 1)[1])
                except (TypeError, ValueError):
                    album_id = 0
                record = (
                    self._album_download_records().get(album_id)
                    or {}
                )
                folder = record.get("folder")
                if folder is not None:
                    if enabled:
                        if self._ensure_path_in(
                            albums, self._disk_folder_variant(folder)
                        ):
                            changed = True
                    else:
                        target = self._normalized_local_path(folder)
                        kept = {
                            item
                            for item in albums
                            if self._normalized_local_path(item) != target
                        }
                        if kept != albums:
                            albums = kept
                            changed = True

        for track_id in affected:
            path = self.service.downloaded_track_path(int(track_id))
            if path is None:
                continue
            if enabled:
                if self._ensure_path_in(
                    tracks, self._disk_path_variant(path)
                ):
                    changed = True
            else:
                target = self._normalized_local_path(path)
                kept = {
                    item
                    for item in tracks
                    if self._normalized_local_path(item) != target
                }
                if kept != tracks:
                    tracks = kept
                    changed = True
        if changed:
            self._save_disk_bookmarks(tracks, albums, artists)

    def _bookmark_liked_download(self, track: Track) -> None:
        """Скачанный лайк становится одной закладкой в обоих разделах."""
        try:
            track_id = int(track.id)
        except (TypeError, ValueError):
            return
        path = self.service.downloaded_track_path(track_id)
        if path is None or not path.is_file():
            return
        data = self.settings.bookmarks
        online = {int(value) for value in data["tracks"]}
        changed_online = track_id not in online
        if changed_online:
            online.add(track_id)
            self.settings.bookmarks = {
                "tracks": sorted(online),
                "albums": list(data["albums"]),
                "artists": list(data["artists"]),
            }
        tracks, albums, artists = self._disk_bookmark_sets()
        changed_disk = self._ensure_path_in(
            tracks, self._disk_path_variant(path)
        )
        if changed_online:
            self._reload_bookmarks(sync_disk=False)
        if changed_disk:
            self._save_disk_bookmarks(tracks, albums, artists)

    def _album_id_for_folder(self, folder) -> int:  # noqa: ANN001
        target = self._normalized_local_path(folder)
        for album_id, record in self._album_download_records().items():
            path = record.get("folder")
            if path is None:
                continue
            if self._normalized_local_path(path) == target:
                return int(album_id)
        return 0

    def _on_disk_bookmark_toggled(
        self, entry, checked: bool  # noqa: ANN001
    ) -> None:
        if not checked:
            self._on_disk_bookmark_removal(entry)
            _sync_player_bookmark_state_for(self)
            return
        op_key, star_keys, _disk_keys = self._bookmark_keys_for_disk_entry(
            entry
        )
        self._cancel_bookmark_removal(op_key)
        for kind, value in star_keys:
            self._pending_star_bookmarks.discard((str(kind), str(value)))
        data = self.settings.bookmarks
        tracks = set(data["tracks"])
        albums = set(data["albums"])
        artists = set(data["artists"])
        changed = False
        for kind, value in star_keys:
            if kind == "tracks":
                track_id = int(value)
                if track_id > 0 and track_id not in tracks:
                    tracks.add(track_id)
                    changed = True
            elif kind == "albums":
                album_key = str(value)
                if album_key and album_key not in albums:
                    albums.add(album_key)
                    changed = True
            elif kind == "artists":
                artist_key = str(value)
                if artist_key and artist_key not in artists:
                    artists.add(artist_key)
                    changed = True
        if not changed:
            _sync_player_bookmark_state_for(self)
            return
        self.settings.bookmarks = {
            "tracks": sorted(tracks),
            "albums": sorted(albums),
            "artists": sorted(artists),
        }
        self._reload_bookmarks(sync_disk=False)
        _sync_player_bookmark_state_for(self)

    def _on_disk_bookmark_removal(self, entry) -> None:  # noqa: ANN001
        op_key, star_keys, disk_keys = self._bookmark_keys_for_disk_entry(
            entry
        )
        self._schedule_bookmark_removal(
            op_key,
            star_keys,
            disk_keys,
            "Закладка удалится через 4 сек",
        )
        # Сразу убираем парную закладку из «Звёзд», пока идёт отсчёт.
        self._reload_bookmarks()
        _sync_player_bookmark_state_for(self)

    def _on_disk_bookmarks_cleared(self) -> None:
        self._cancel_bookmark_removals()
        self.disk_page.clear_pending_bookmark_removals()
        self.settings.bookmarks = {
            "tracks": [],
            "albums": [],
            "artists": [],
        }
        self.likes_page.set_bookmarks(
            [],
            [],
            [],
            only=self.settings.likes_bookmarks_only,
        )
        _sync_player_bookmark_state_for(self)

    def _reload_bookmarks(self, sync_disk: bool = True) -> None:
        data = self._visible_star_bookmarks()
        self.likes_page.set_bookmarks(
            data["tracks"],
            data["albums"],
            data["artists"],
            only=self.settings.likes_bookmarks_only,
        )
        if sync_disk:
            self._apply_star_bookmarks_to_disk()

    @staticmethod
    def _bookmark_op_key_for_star(
        kind: str, value: int | str
    ) -> tuple:
        if kind == "tracks":
            return ("track", int(value))
        if kind == "albums":
            return ("album", str(value))
        return ("artist", str(value))

    def _disk_bookmark_keys_for_star(
        self, kind: str, value: int | str
    ) -> set[tuple[str, str]]:
        keys: set[tuple[str, str]] = set()
        if kind == "tracks":
            try:
                track_id = int(value)
            except (TypeError, ValueError):
                return keys
            path = self.service.downloaded_track_path(track_id)
            if path is not None:
                keys.add(("tracks", str(self._disk_path_variant(path))))
        elif kind == "albums":
            key = str(value)
            if key.startswith("album:"):
                try:
                    album_id = int(key.split(":", 1)[1])
                except (TypeError, ValueError):
                    album_id = 0
                record = self._album_download_records().get(album_id) or {}
                folder = record.get("folder")
                if folder is not None:
                    keys.add(
                        ("albums", str(self._disk_folder_variant(folder)))
                    )
        elif kind == "artists":
            keys.add(("artists", str(value)))
        return keys

    def _bookmark_keys_for_disk_entry(
        self, entry
    ) -> tuple[tuple, set[tuple[str, str]], set[tuple[str, str]]]:
        disk_keys: set[tuple[str, str]] = set()
        star_keys: set[tuple[str, str]] = set()
        if entry.kind == "track" and entry.track is not None:
            path = str(entry.track.path)
            disk_keys.add(
                (
                    "tracks",
                    getattr(entry.track, "bookmark_key", path),
                )
            )
            try:
                track_id = int(self.service.track_id_for_path(entry.track.path))
            except (TypeError, ValueError):
                track_id = 0
            if track_id > 0:
                star_keys.add(("tracks", str(track_id)))
                op_key = ("track", track_id)
            else:
                op_key = (
                    "disk_track",
                    self._normalized_local_path(path),
                )
            return op_key, star_keys, disk_keys
        if entry.kind in {"folder", "folder_tracks"}:
            folder_key = str(
                getattr(entry, "key", None) or entry.path or ""
            )
            disk_keys.add(("albums", folder_key))
            album_id = 0
            if entry.path is not None:
                album_id = self._album_id_for_folder(entry.path)
            if album_id > 0:
                key = f"album:{album_id}"
                star_keys.add(("albums", key))
                op_key = ("album", key)
            else:
                op_key = (
                    "disk_album",
                    self._normalized_local_path(folder_key),
                )
            return op_key, star_keys, disk_keys
        if entry.kind == "album":
            key = str(getattr(entry, "key", "") or "")
            disk_keys.add(("albums", key))
            album_id = 0
            if key.startswith("album:"):
                try:
                    album_id = int(key.split(":", 1)[1])
                except (TypeError, ValueError):
                    album_id = 0
            if album_id > 0:
                star_key = f"album:{album_id}"
                star_keys.add(("albums", star_key))
                op_key = ("album", star_key)
            else:
                op_key = (
                    "disk_album",
                    self._normalized_local_path(key),
                )
            return op_key, star_keys, disk_keys
        if entry.kind == "artist":
            key = str(getattr(entry, "key", "") or "")
            disk_keys.add(("artists", key))
            return ("disk_artist", key), star_keys, disk_keys
        key = str(getattr(entry, "key", "") or "")
        disk_keys.add(("albums", key))
        return (
            "disk_album",
            self._normalized_local_path(key),
        ), star_keys, disk_keys

    def _schedule_bookmark_removal(
        self,
        op_key: tuple,
        star_keys: set[tuple[str, str]],
        disk_keys: set[tuple[str, str]],
        text: str,
    ) -> None:
        self._cancel_bookmark_removal(op_key, reload=False)
        for kind, value in star_keys:
            self._pending_star_bookmarks.add((str(kind), str(value)))
        for kind, value in disk_keys:
            self.disk_page.defer_bookmark_key(kind, value)
        timer = QTimer(self)
        timer.setSingleShot(True)
        timer.setInterval(4000)
        timer.timeout.connect(
            lambda key=op_key: self._finalize_bookmark_removal(key)
        )
        self._bookmark_removals[op_key] = {
            "timer": timer,
            "star": set(star_keys),
            "disk": set(disk_keys),
        }
        timer.start()
        self._toast_top(text)

    def _cancel_bookmark_removal(
        self, op_key: tuple, *, reload: bool = True
    ) -> None:
        operation = self._bookmark_removals.pop(op_key, None)
        if operation is None:
            return
        timer = operation["timer"]
        timer.stop()
        timer.deleteLater()
        for kind, value in operation["star"]:
            self._pending_star_bookmarks.discard(
                (str(kind), str(value))
            )
        for kind, value in operation["disk"]:
            self.disk_page.cancel_bookmark_key(kind, value)
        if reload:
            self._reload_bookmarks()

    def _cancel_bookmark_removals(self) -> None:
        for op_key in list(self._bookmark_removals):
            self._cancel_bookmark_removal(op_key, reload=False)
        if self._pending_star_bookmarks:
            self._pending_star_bookmarks.clear()
            self._reload_bookmarks()

    def _finalize_bookmark_removal(self, op_key: tuple) -> None:
        operation = self._bookmark_removals.pop(op_key, None)
        if operation is None:
            return
        timer = operation["timer"]
        timer.deleteLater()
        star_keys = operation["star"]
        disk_keys = operation["disk"]
        for kind, value in star_keys:
            self._pending_star_bookmarks.discard(
                (str(kind), str(value))
            )
        data = self.settings.bookmarks
        tracks = set(data["tracks"])
        albums = set(data["albums"])
        artists = set(data["artists"])
        for kind, value in star_keys:
            if kind == "tracks":
                tracks.discard(int(value))
            elif kind == "albums":
                albums.discard(str(value))
            elif kind == "artists":
                artists.discard(str(value))
        self.settings.bookmarks = {
            "tracks": sorted(tracks),
            "albums": sorted(albums),
            "artists": sorted(artists),
        }
        for kind, value in disk_keys:
            self.disk_page.commit_bookmark_key(kind, value)
        self._reload_bookmarks()

    def _set_bookmark(
        self, kind: str, value: int | str, enabled: bool
    ) -> None:
        # Сначала сразу показываем новое состояние на карточке/строке.
        keep_visible = (
            not enabled and bool(self.settings.likes_bookmarks_only)
        )
        self.likes_page.apply_bookmark(
            kind, value, enabled, keep_visible=keep_visible
        )
        op_key = self._bookmark_op_key_for_star(kind, value)
        if not enabled:
            star_keys = {(str(kind), str(value))}
            disk_keys = self._disk_bookmark_keys_for_star(kind, value)
            self._schedule_bookmark_removal(
                op_key,
                star_keys,
                disk_keys,
                "Закладка удалится через 4 сек",
            )
            _sync_player_bookmark_state_for(self)
            return

        self._cancel_bookmark_removal(op_key)
        self._hide_top_toast()
        self._toast("Добавлено в закладки")

        data = self.settings.bookmarks
        tracks = set(data["tracks"])
        albums = set(data["albums"])
        artists = set(data["artists"])
        affected: set[int] = set()

        if kind == "tracks":
            track_id = int(value)
            affected.add(track_id)
            tracks.add(track_id)
        elif kind == "albums":
            albums.add(str(value))
        elif kind == "artists":
            artists.add(str(value))

        self.settings.bookmarks = {
            "tracks": sorted(tracks),
            "albums": sorted(albums),
            "artists": sorted(artists),
        }
        if QApplication.instance() is not None:
            QTimer.singleShot(
                0,
                lambda k=kind, v=value, a=affected: (
                    self._mirror_star_bookmark(k, v, True, a)
                ),
            )
        else:
            self._mirror_star_bookmark(kind, value, True, affected)
        _sync_player_bookmark_state_for(self)

    def _clear_bookmarks(self) -> None:
        data = self.settings.bookmarks
        if not (data["tracks"] or data["albums"] or data["artists"]):
            return
        dialog = QDialog(self.window())
        dialog.setObjectName("confirmDialog")
        dialog.setWindowTitle("Закладки")
        dialog.setModal(True)
        dialog.setFixedWidth(320)
        layout = QVBoxLayout(dialog)
        layout.setContentsMargins(22, 16, 22, 14)
        layout.setSpacing(6)
        title = QLabel("Удалить все закладки?", dialog)
        title.setObjectName("dialogTitle")
        title.setAlignment(Qt.AlignmentFlag.AlignCenter)
        title.setWordWrap(True)
        title.setStyleSheet("font-size: 16px; font-weight: 700;")
        hint = QLabel("Это действие нельзя отменить.", dialog)
        hint.setObjectName("dialogHint")
        hint.setAlignment(Qt.AlignmentFlag.AlignCenter)
        hint.setWordWrap(True)
        hint.setStyleSheet("font-size: 12px;")
        layout.addWidget(title)
        layout.addWidget(hint)
        layout.addSpacing(16)
        buttons = QHBoxLayout()
        buttons.setSpacing(10)
        buttons.addStretch(1)
        cancel = QPushButton("Отмена", dialog)
        cancel.setObjectName("ghostButton")
        cancel.setCursor(Qt.CursorShape.PointingHandCursor)
        cancel.setMinimumHeight(36)
        cancel.setMinimumWidth(96)
        cancel.clicked.connect(dialog.reject)
        remove = QPushButton("Удалить", dialog)
        remove.setCursor(Qt.CursorShape.PointingHandCursor)
        remove.setMinimumHeight(36)
        remove.setMinimumWidth(96)
        remove.setDefault(True)
        remove.setStyleSheet(
            "QPushButton {"
            " background: #E5484D; color: #FFFFFF; border: none;"
            " border-radius: 10px; padding: 8px 18px;"
            " font-size: 13px; font-weight: 700;"
            "}"
            "QPushButton:hover { background: #F05A5F; }"
            "QPushButton:pressed { background: #CC3B40; }"
        )
        remove.clicked.connect(dialog.accept)
        buttons.addWidget(cancel)
        buttons.addWidget(remove)
        buttons.addStretch(1)
        layout.addLayout(buttons)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        self._cancel_bookmark_removals()
        self.disk_page.clear_pending_bookmark_removals()
        self.settings.bookmarks = {
            "tracks": [],
            "albums": [],
            "artists": [],
        }
        self.settings.disk_bookmarks = empty_string_bookmarks()
        self.disk_page.refresh_bookmarks()
        self.likes_page.set_bookmarks(
            [],
            [],
            [],
            only=self.settings.likes_bookmarks_only,
        )
        self._toast("Все закладки удалены")

    def _ensure_likes_groups(self, force: bool = False) -> None:
        """Готовит полные данные для плиток альбомов и исполнителей."""
        if self.offline:
            tracks = list(self.likes_page.list.tracks)
            self._likes_all_tracks = tracks
            self._likes_all_loaded = True
            self.likes_page.set_group_tracks(tracks)
            return
        if self._likes_all_loaded and not force:
            self.likes_page.set_group_tracks(self._likes_all_tracks)
            return
        if self._likes_all_loading:
            return
        ids = list(self._like_ids)
        if not ids:
            # Список id ещё не пришёл: показываем то, что уже загружено.
            self._likes_all_tracks = list(self.likes_page.list.tracks)
            self._likes_all_loaded = True
            self.likes_page.set_group_tracks(self._likes_all_tracks)
            return

        self._likes_all_loading = True
        self._likes_all_request += 1
        request = self._likes_all_request
        generation = self._account_generation
        run_task(
            self.service.tracks_by_ids,
            ids,
            on_done=lambda tracks: self._on_likes_groups_ready(
                tracks, generation, request
            ),
            on_error=lambda message: self._on_likes_groups_error(
                message, generation, request
            ),
        )

    def _on_likes_groups_ready(
        self, tracks, generation: int, request: int
    ) -> None:
        if (
            generation != self._account_generation
            or request != self._likes_all_request
        ):
            return
        self._likes_all_loading = False
        self._likes_all_loaded = True
        self._likes_all_tracks = list(tracks or [])
        adopt = getattr(self, "_adopt_online_metadata_for_displayed", None)
        if callable(adopt):
            adopt(self._likes_all_tracks)
        if self._restore_stars_orbit:
            self._restore_stars_orbit_from_tracks(self._likes_all_tracks)
        if self._restore_likes_track_id:
            self._maybe_restore_likes_track(self._likes_all_tracks)
        if self._mode == "likes":
            self._finish_likes_render()
        else:
            self.likes_page.set_group_tracks(self._likes_all_tracks)
        self._scan_downloads()

    def _on_likes_groups_error(
        self, message: str, generation: int, request: int
    ) -> None:
        if (
            generation != self._account_generation
            or request != self._likes_all_request
        ):
            return
        self._likes_all_loading = False
        self._likes_all_loaded = True
        if not self._likes_all_tracks:
            self._likes_all_tracks = list(self.likes_page.list.tracks)
        if self._mode == "likes":
            self._finish_likes_render()
        else:
            self.likes_page.set_group_tracks(self._likes_all_tracks)
        logger.warning("likes: не удалось собрать плитки: %s", message)

    def _apply_likes_groups(self, tracks) -> None:
        self._likes_all_tracks = list(tracks or [])
        self._likes_all_loaded = True
        if self._likes_groups_required():
            self.likes_page.set_group_tracks(self._likes_all_tracks)

    def _load_likes_ids(self) -> None:
        if self.offline:
            self._load_offline_likes_async()
            return
        self._likes_ids_loaded = False
        self._likes_ids_failed = False
        logger.info("likes: запрос списка id")
        if (
            self._startup_liked_snapshot is None
            and self._startup_same_account
        ):
            self._startup_liked_snapshot = (
                self.service.cached_liked_ids()
            )
        generation = self._account_generation
        self._start_likes_ids_watchdog(generation)
        run_task(
            self.service.liked_track_ids,
            on_done=lambda ids: self._on_liked_ids(ids, generation),
            on_error=lambda message: self._on_likes_ids_error(
                message, generation
            ),
        )

    def _start_likes_ids_watchdog(self, generation: int) -> None:
        timer = getattr(self, "_likes_ids_timer", None)
        if timer is None:
            return
        self._likes_ids_timer_generation = generation
        timer.start()

    def _stop_likes_ids_watchdog(self, generation: int | None = None) -> None:
        timer = getattr(self, "_likes_ids_timer", None)
        if timer is None:
            return
        if generation is None or getattr(
            self, "_likes_ids_timer_generation", -1
        ) == generation:
            timer.stop()

    def _on_likes_ids_timeout(self) -> None:
        generation = int(
            getattr(self, "_likes_ids_timer_generation", -1)
        )
        if generation != self._account_generation or self.offline:
            return
        if getattr(self, "_likes_ids_loaded", False):
            return
        logger.warning("likes: таймаут запроса списка id")
        self._on_likes_ids_error("Превышено время ожидания", generation)

    def _retry_likes_ids(self, generation: int) -> None:
        if generation != self._account_generation or self.offline:
            return
        if self._likes_loading:
            return
        self._load_likes_ids()

    def _retry_likes_tracks(self, generation: int) -> None:
        if generation != self._account_generation or self.offline:
            return
        if self._likes_loading:
            return
        if getattr(self, "_likes_started", False):
            self._load_likes(reset=True)

    def _on_likes_ids_error(self, message: str, generation: int) -> None:
        if generation != self._account_generation:
            return
        self._stop_likes_ids_watchdog(generation)
        if self.offline:
            self._likes_loading = False
            self._load_offline_likes_async()
            return
        logger.warning("likes: не удалось получить id: %s", message)
        retries = int(getattr(self, "_likes_ids_retries", 0) or 0)
        if retries < 2:
            self._likes_ids_retries = retries + 1
            QTimer.singleShot(
                600 * (retries + 1),
                lambda: self._retry_likes_ids(generation),
            )
            return
        self._likes_ids_loaded = True
        self._likes_ids_failed = True
        run_task(
            self.service.offline_likes_tracks,
            on_done=lambda tracks: self._on_offline_likes(
                tracks, message, generation
            ),
            on_error=lambda _error: self._finish_likes_error(message),
        )

    def _on_offline_likes(
        self,
        tracks,
        message: str,
        generation: int,
        request: int | None = None,
    ) -> None:
        if generation != self._account_generation:
            return
        if request is not None and request != self._offline_likes_request:
            return
        self._likes_loading = False
        self._likes_ids_loaded = True
        self._likes_ids_failed = False
        if not tracks:
            self._finish_likes_error(message)
            return
        ids = [int(track.id) for track in tracks]
        self._like_ids = ids
        self._liked_ui.update(ids)
        self._downloaded_ids.update(ids)
        self._likes_offset = len(ids)
        self._likes_started = True
        self._startup_likes_pending = False
        self.likes_page.list.set_tracks(tracks, self._is_liked)
        self.likes_page.list.set_downloaded_ids(ids)
        self.likes_page.set_total(len(ids))
        self._apply_likes_groups(tracks)
        self.likes_page.set_more(False)
        if self._current is not None and self._play_context == "likes":
            self.likes_page.list.set_playing(int(self._current.id))
            self.likes_page.list.set_play_state(
                _likes_playback_visible_for(self)
            )
        if self._restore_stars_orbit:
            self._restore_stars_orbit_from_tracks(tracks)
        if self._restore_likes_track_id:
            self._maybe_restore_likes_track(tracks)
        if self._mode == "likes":
            self._finish_likes_render()
        else:
            self.likes_page.show_list(animated=False)
        track = self._radio_display_track()
        if track is not None:
            self.radio_page.set_liked(self._is_liked(int(track.id)))
        self._update_header()
        self._refresh_download_menu_states()
        if self._quiet_startup:
            # Стартовый офлайн-экран уже показывает скачанные треки,
            # отдельное уведомление при запуске только мелькало бы.
            self._quiet_startup = False
        else:
            self._toast(
                "Офлайн-режим: показаны скачанные треки из «Звёзд»"
                if self.offline
                else "Нет интернета — показаны скачанные треки из «Звёзд»"
            )

    def _leave_empty_likes(self) -> None:
        if self._mode == "likes":
            QTimer.singleShot(0, self._switch_from_empty_likes)

    def _switch_from_empty_likes(self) -> None:
        if self._mode == "likes":
            self.switch_mode("disk")

    def _finish_likes_error(self, message: str) -> None:
        self._likes_loading = False
        self._likes_started = True
        if self.offline:
            self.likes_page.list.clear_tracks()
            self._likes_all_tracks = []
            self._like_ids = []
        if not self.likes_page.list.tracks:
            if self.offline:
                self.likes_page.show_empty(
                    "В «Звёздах» нет скачанных треков",
                    "Подключитесь к сети и загрузите треки для прослушивания "
                    "в офлайн-режиме.",
                )
            else:
                self.likes_page.show_empty(
                    "Не удалось загрузить «Звёзды»",
                    "Проверьте соединение и попробуйте ещё раз.",
                )
            self._leave_empty_likes()
        if not self.offline:
            self._likes_ids_failed = True
            logger.warning("likes: не удалось загрузить: %s", message)
            self._toast_error(message)
        self._refresh_download_menu_states()

    def _on_liked_ids(self, ids: list[int], generation: int) -> None:
        if generation != self._account_generation or self.offline:
            return
        self._stop_likes_ids_watchdog(generation)
        self._likes_ids_failed = False
        self._likes_ids_retries = 0
        self._likes_ids_loaded = True
        self._like_ids = list(ids)
        logger.info("likes: получено id %s", len(ids))
        self._liked_ui.update(ids)
        self.likes_page.set_total(len(ids))
        track = self._radio_display_track()
        if track is not None:
            self.radio_page.set_liked(self._is_liked(int(track.id)))
        self._update_header()
        self._refresh_download_menu_states()
        if (
            self._mode == "likes"
            or self._feed_wanted
            or self._restore_stars_orbit
        ):
            self._feed_wanted = False
            if not self._likes_started:
                self._load_likes(reset=True)
        self._startup_likes_ids_ready = True
        self._maybe_cleanup_unliked_downloads(
            self._startup_liked_snapshot, ids, generation
        )
        self._maybe_startup_likes_download()
        if self._likes_groups_required():
            self._ensure_likes_groups()

    def _load_likes(self, reset: bool = False, append: bool = False) -> None:
        if self.offline:
            self._load_offline_likes_async()
            return
        if self._likes_loading:
            return
        if not self._like_ids:
            if not self._likes_ids_loaded:
                self.likes_page.show_loading("Загружаем «Звёзды»…")
                return
            self._likes_started = True
            self._abort_stars_orbit_restore()
            self.likes_page.show_empty(
                "В «Звёздах» нет треков",
                "Ставьте ♥ на треках — они появятся здесь.",
            )
            self.likes_page.set_more(False)
            self._leave_empty_likes()
            return
        if reset:
            self._likes_offset = 0
            self._likes_started = True
        # «Звёзды» загружаем целиком: так список не догружается рывками
        # при прокрутке, а все треки сразу доступны для поиска и фильтра.
        ids = list(self._like_ids[self._likes_offset :])
        if not ids:
            self.likes_page.set_more(False)
            return
        self._likes_loading = True
        logger.info("likes: загрузка треков %s", len(ids))
        if reset or not self.likes_page.list.tracks:
            self.likes_page.show_loading("Загружаем «Звёзды»…")
        self._autoplay_after_load = append and self._autoplay_after_load
        generation = self._account_generation
        run_task(
            self.service.tracks_by_ids,
            ids,
            on_done=lambda tracks: self._on_likes(
                tracks, reset, len(ids), generation
            ),
            on_error=lambda message: self._on_likes_error(message, generation),
        )

    def _load_more_likes(self) -> None:
        if self._likes_loading or not self._likes_started:
            return
        if len(self._like_ids) > self._likes_offset:
            self._load_likes(append=True)

    def _on_likes(
        self, tracks: list[Track], reset: bool, requested: int, generation: int
    ) -> None:
        if generation != self._account_generation or self.offline:
            return
        self._likes_loading = False
        self._likes_ids_failed = False
        self._likes_tracks_retries = 0
        if reset:
            self.likes_page.list.set_tracks(tracks, self._is_liked)
        else:
            self.likes_page.list.append_tracks(tracks, self._is_liked)
        adopt = getattr(self, "_adopt_online_metadata_for_displayed", None)
        if callable(adopt):
            adopt(tracks)
        if self._play_context == "likes" and self._current is not None:
            self.likes_page.list.set_playing(int(self._current.id))
            self.likes_page.list.set_play_state(
                _likes_playback_visible_for(self)
            )
        self._likes_offset += requested
        self._likes_started = True
        self.likes_page.set_more(len(self._like_ids) > self._likes_offset)
        self._update_header()
        if self._restore_stars_orbit:
            self._restore_stars_orbit_from_tracks(
                list(self.likes_page.list.tracks)
            )
        if self._restore_likes_track_id:
            self._maybe_restore_likes_track(
                list(self.likes_page.list.tracks)
            )
        if reset:
            self._scan_downloads()
        if self._autoplay_after_load:
            self._autoplay_after_load = False
            if tracks and not _continuous_playback_for(self):
                self._play_track(tracks[0], context="likes")
        if self.likes_page.list.tracks:
            if not self._likes_groups_required():
                self._likes_all_tracks = list(
                    self.likes_page.list.tracks
                )
                self._likes_all_loaded = bool(
                    self._like_ids
                    and self._likes_offset >= len(self._like_ids)
                )
            self._finish_likes_render()
        else:
            self._abort_stars_orbit_restore()
            if self._restore_likes_track_id:
                self._restore_likes_track_id = 0
                self._restore_likes_position = 0
            self.likes_page.show_empty(
                "В «Звёздах» нет треков",
                "Ставьте ♥ на треках — они появятся здесь.",
            )
            self._leave_empty_likes()

    def _select_likes_if_idle(self) -> None:
        """В «Звёздах» трек не выбирается автоматически до запуска."""
        return

    def _select_likes_track_paused(self, track: Track) -> None:
        """Показывает первый трек «Звёзд», но не запускает воспроизведение."""
        self._likes_track = track
        self._likes_position = 0
        self._likes_duration = int(
            getattr(track, "duration_ms", 0) or 0
        )
        self.radio_page.set_loading(False)
        self.radio_page.release_loading()
        self._restore_likes_ui()

    def _on_likes_error(self, message: str, generation: int) -> None:
        if generation != self._account_generation:
            return
        if self.offline:
            self._likes_loading = False
            self._load_offline_likes_async()
            return
        self._likes_loading = False
        self._autoplay_after_load = False
        retries = int(getattr(self, "_likes_tracks_retries", 0) or 0)
        if retries < 1:
            self._likes_tracks_retries = retries + 1
            logger.warning("likes: ошибка загрузки треков: %s", message)
            QTimer.singleShot(
                700,
                lambda: self._retry_likes_tracks(generation),
            )
            return
        run_task(
            self.service.offline_likes_tracks,
            on_done=lambda tracks: self._merge_offline_likes(
                tracks, message, generation
            ),
            on_error=lambda _error: self._finish_likes_page_error(message),
        )

    def _merge_offline_likes(
        self, tracks, message: str, generation: int
    ) -> None:
        if generation != self._account_generation:
            return
        if not tracks:
            self._finish_likes_page_error(message)
            return
        self.likes_page.list.refresh_covers(tracks)
        existing = {int(t.id) for t in self.likes_page.list.tracks}
        missing = [
            track for track in tracks if int(track.id) not in existing
        ]
        if missing:
            self.likes_page.list.append_tracks(missing, self._is_liked)
        ids = [int(track.id) for track in tracks]
        self._downloaded_ids.update(ids)
        self.likes_page.list.set_downloaded_ids(ids)
        if not self._like_ids:
            self._like_ids = ids
        self._likes_offset = len(self._like_ids)
        self._likes_started = True
        self._apply_likes_groups(self.likes_page.list.tracks)
        self.likes_page.set_more(False)
        if self._current is not None and self._play_context == "likes":
            self.likes_page.list.set_playing(int(self._current.id))
            self.likes_page.list.set_play_state(
                _likes_playback_visible_for(self)
            )
        if self._restore_stars_orbit:
            self._restore_stars_orbit_from_tracks(
                self.likes_page.list.tracks
            )
        if self._restore_likes_track_id:
            self._maybe_restore_likes_track(self.likes_page.list.tracks)
        if self._mode == "likes":
            self._finish_likes_render()
        else:
            self.likes_page.show_list(animated=False)
        self._update_header()
        self._refresh_download_menu_states()
        self._toast(
            "Офлайн-режим: показаны скачанные треки из «Звёзд»"
            if self.offline
            else "Нет интернета — показаны скачанные треки из «Звёзд»"
        )

    def _finish_likes_page_error(self, message: str) -> None:
        self._likes_started = False
        if not self.likes_page.list.tracks:
            self._abort_stars_orbit_restore()
            if self.offline:
                self.likes_page.show_empty(
                    "В «Звёздах» нет скачанных треков",
                    "Подключитесь к сети и загрузите треки для прослушивания "
                    "в офлайн-режиме.",
                )
            else:
                self.likes_page.show_empty(
                    "Не удалось загрузить треки", message
                )
            self._leave_empty_likes()
        if not self.offline:
            logger.warning(
                "likes: не удалось загрузить треки: %s", message
            )
            self._toast_error(message)

    def _load_offline_likes_async(self) -> None:
        if self._likes_loading:
            return
        if _downloads_scan_pending_for(self):
            self._offline_waiting_for_scan = True
            self.likes_page.show_loading("Загружаем «Звёзды»…")
            return
        self._likes_loading = True
        self._offline_likes_request += 1
        request = self._offline_likes_request
        self.likes_page.show_loading("Загружаем «Звёзды»…")
        generation = self._account_generation
        run_task(
            self.service.offline_likes_tracks,
            on_done=lambda tracks: self._on_offline_likes(
                tracks, "Офлайн-режим", generation, request
            ),
            on_error=lambda _error: self._finish_likes_error(
                "Офлайн-режим"
            ),
        )

    def _offline_orbit_message(self) -> None:
        self.radio_page.set_loading(False)
        self.radio_page.show_message(
            "Нет скачанных треков",
            "Подключитесь к сети и загрузите треки или добавьте музыку "
            "в «Проводник» для прослушивания в офлайн-режиме.",
        )

    def _load_offline_orbit(self, reset: bool) -> None:
        if self._wave_loading:
            return
        preserve_visible = bool(
            getattr(self, "_offline_preserve_current", False)
            and getattr(self, "_current", None) is not None
        )
        if _downloads_scan_pending_for(self):
            self._wave_loading = False
            self._offline_waiting_for_scan = True
            if not preserve_visible:
                self.radio_page.set_loading(True, orbit=True)
            return
        self._wave_loading = True
        if (reset or not self._offline_pool) and not preserve_visible:
            self.radio_page.set_loading(True, orbit=True)
        generation = self._account_generation
        run_task(
            self.service.offline_likes_tracks,
            on_done=lambda tracks: self._on_offline_orbit_likes(
                tracks, reset, generation
            ),
            on_error=lambda _error: self._on_offline_orbit_error(generation),
        )

    def _on_offline_orbit_likes(
        self, tracks, reset: bool, generation: int
    ) -> None:
        if generation != self._account_generation or not self.offline:
            return
        likes = list(tracks or [])
        if likes:
            self._on_offline_orbit_pool(likes, reset, generation)
            return
        if self._start_offline_local_orbit_fallback(reset, generation):
            return

    def _resume_offline_after_scan(self) -> None:
        if not getattr(self, "_offline_waiting_for_scan", False):
            return
        if not getattr(self, "offline", False):
            self._offline_waiting_for_scan = False
            return
        if _downloads_scan_pending_for(self):
            return
        self._offline_waiting_for_scan = False
        self._load_offline_likes_async()
        self._load_wave(reset=True)

    def _offline_local_library_tracks(self) -> list:
        disk_page = getattr(self, "disk_page", None)
        if disk_page is None:
            return []
        getter = getattr(disk_page, "tracks", None)
        tracks = list(getter() if callable(getter) else (getter or []))
        if not tracks:
            cached = getattr(disk_page, "has_cached_library", None)
            folder = getattr(
                getattr(self, "settings", None), "disk_music_dir", None
            )
            if folder is None:
                folder = getattr(
                    getattr(disk_page, "_settings", None),
                    "disk_music_dir",
                    None,
                )
            has_folder = False
            if folder:
                try:
                    has_folder = Path(folder).is_dir()
                except (TypeError, ValueError, OSError):
                    has_folder = False
            if has_folder or (callable(cached) and cached()):
                activate = getattr(disk_page, "activate", None)
                if callable(activate):
                    activate()
                tracks = list(getter() if callable(getter) else (getter or []))
        return [
            track
            for track in tracks
            if not getattr(track, "stream_url", "")
        ]

    def _start_offline_local_orbit_fallback(
        self, reset: bool, generation: int
    ) -> bool:
        if generation != self._account_generation or not self.offline:
            return False
        tracks = self._offline_local_library_tracks()
        if not tracks:
            disk_page = getattr(self, "disk_page", None)
            scanning = bool(getattr(disk_page, "_scanning", False))
            if scanning:
                self._offline_local_orbit_pending = generation
                self._wave_loading = False
                return True
            self._offline_local_orbit_pending = 0
            self._wave_loading = False
            self._wave_loaded = True
            self._offline_pool = []
            self._offline_queue = []
            self._offline_index = -1
            self._wave_tracks = []
            self._wave_track = None
            self._autoplay_after_load = False
            self._offline_orbit_message()
            self._mark_offline_orbit_ready()
            return False
        self._offline_local_orbit_pending = 0
        self._wave_loading = False
        self._wave_loaded = True
        self._autoplay_after_load = False
        self._offline_pool = []
        self._offline_queue = []
        self._offline_index = -1
        self._offline_shuffle = True
        self._local_orbit_folder = None
        self._local_orbit_recursive = False
        self._disk_repeat_mode = "shuffle"
        self._disk_shuffle_queue = []
        self._disk_shuffle_index = -1
        self._disk_shuffle_signature = ()
        start_track = random.choice(tracks)
        self._start_local_orbit(tracks, start_track=start_track)
        persist = getattr(self, "_persist_repeat_modes", None)
        if callable(persist):
            persist()
        self._mark_offline_orbit_ready()
        return True

    def _on_offline_local_orbit_ready(self) -> None:
        generation = int(
            getattr(self, "_offline_local_orbit_pending", 0) or 0
        )
        if not generation or not getattr(self, "offline", False):
            return
        if getattr(self, "_local_orbit_active", False):
            self._offline_local_orbit_pending = 0
            return
        if generation != self._account_generation:
            self._offline_local_orbit_pending = 0
            return
        if getattr(self, "_offline_pool", None):
            self._offline_local_orbit_pending = 0
            return
        self._start_offline_local_orbit_fallback(False, generation)

    def _on_offline_local_orbit_scan_finished(self, *_args) -> None:
        self._on_offline_local_orbit_ready()

    def _on_offline_orbit_pool(
        self, tracks, reset: bool, generation: int
    ) -> None:
        if generation != self._account_generation or not self.offline:
            return
        self._wave_loading = False
        self._wave_loaded = True
        self._offline_pool = list(tracks or [])
        if self._local_orbit_in_use():
            self._offline_queue = []
            self._offline_index = -1
            self._mark_offline_orbit_ready()
            return
        if (
            getattr(self, "_offline_preserve_current", False)
            and getattr(self, "_current", None) is not None
        ):
            # Переход в офлайн из «Орбиты - Звёзды»: текущий трек
            # продолжает звучать, а скачанные треки встают в очередь после
            # него (или становятся следующими, если его нет в кэше).
            self._offline_preserve_current = False
            current = self._current
            current_id = int(current.id)
            in_pool = any(
                int(track.id) == current_id for track in self._offline_pool
            )
            if in_pool:
                rest = [
                    track
                    for track in self._offline_pool
                    if int(track.id) != current_id
                ]
                if getattr(self, "_offline_shuffle", False):
                    random.shuffle(rest)
                queue = [current, *rest]
                index = 0
            else:
                if self._offline_pool and getattr(
                    self, "_offline_shuffle", False
                ):
                    queue = self._shuffled_offline(current=current)
                else:
                    queue = list(self._offline_pool)
                index = -1
            self._offline_queue = queue
            self._offline_index = index
            self._wave_tracks = list(queue)
            self._wave_track = current
            self._sync_orbit_repeat_ui()
            self.radio_page.set_loading(False)
            self._mark_offline_orbit_ready()
            return
        if not self._offline_pool:
            self._wave_tracks = []
            self._wave_track = None
            self._offline_queue = []
            self._offline_index = -1
            self._autoplay_after_load = False
            self._offline_orbit_message()
            self._mark_offline_orbit_ready()
            return
        if reset or not self._offline_queue:
            if getattr(self, "_offline_shuffle", False):
                self._offline_queue = self._shuffled_offline()
            else:
                self._offline_queue = list(self._offline_pool)
            self._offline_index = 0
        current_index = -1
        if self._current is not None:
            current_index = next(
                (
                    position
                    for position, track in enumerate(self._offline_queue)
                    if int(track.id) == int(self._current.id)
                ),
                -1,
            )
        keep_current = (
            self._current is not None and current_index >= 0
        )
        if keep_current:
            self._offline_index = current_index
        self._wave_tracks = list(self._offline_queue)
        self._sync_orbit_repeat_ui()
        self.radio_page.set_loading(False)
        if reset and not keep_current:
            first = self._offline_queue[self._offline_index]
            self._wave_track = first
            self.radio_page.set_track(first, self._is_liked(int(first.id)))
            duration = int(getattr(first, "duration_ms", 0) or 0)
            self._wave_duration = duration
            self.radio_page.set_duration(duration)
            self.radio_page.set_position(0)
            self._apply_position_ui(duration, 0)
            if self._autoplay_after_load:
                self._autoplay_after_load = False
                QTimer.singleShot(
                    0,
                    lambda track=first: self._play_track(
                        track, context="wave", force=True
                    ),
                )
        self._mark_offline_orbit_ready()

    def _mark_offline_orbit_ready(self) -> None:
        self._startup_offline_orbit_ready = True
        self._mark_startup_content_ready()

    def _mark_startup_content_ready(self) -> None:
        """Стартовый контент построен: можно показывать окно."""
        if self._startup_content_ready:
            return
        self._startup_content_ready = True
        self._startup_covers_ready = not self.loader.has_pending()
        if not self._startup_covers_ready:
            # Обложки могут грузиться из сети — не держим окно скрытым.
            QTimer.singleShot(1200, self._on_startup_covers_timeout)
        self._maybe_startup_ready()

    def _on_startup_covers_timeout(self) -> None:
        if self._startup_ready_sent:
            return
        self._startup_covers_ready = True
        self._maybe_startup_ready()

    def _on_disk_view_ready(self) -> None:
        """Проводник отрисовал стартовую страницу."""
        if self._startup_ready_sent:
            return
        self._startup_disk_ready = True
        self._startup_covers_ready = not self.loader.has_pending()
        logger.info(
            "startup: проводник готов, обложки ожидаются=%s",
            not self._startup_covers_ready,
        )
        if not self._startup_covers_ready:
            QTimer.singleShot(1200, self._on_startup_covers_timeout)
        self._maybe_startup_ready()

    def _on_covers_idle(self) -> None:
        if self._startup_ready_sent:
            return
        if not (self._startup_content_ready or self._startup_disk_ready):
            return
        self._startup_covers_ready = True
        self._maybe_startup_ready()

    def _startup_screen_ready(self) -> bool:
        base = (
            self._startup_downloads_ready
            and self._startup_covers_ready
        )
        if self.radio_page._guest_mode:
            return self._startup_disk_ready and base
        if self._startup_disk_ready and self._mode == "disk":
            return base
        return self._startup_content_ready and base

    def _maybe_startup_ready(self) -> None:
        """Ждёт готовности стартового экрана и даёт обложкам дорисоваться."""
        if not self._startup_screen_ready():
            return
        self._startup_reveal_timer.start(320)

    def _emit_startup_ready(self) -> None:
        if self._startup_ready_sent or not self._startup_screen_ready():
            return
        self._startup_ready_sent = True
        logger.info("startup: стартовый экран готов")
        self.startupReady.emit()

    def _on_offline_orbit_error(self, generation: int) -> None:
        if generation != self._account_generation or not self.offline:
            return
        self._wave_loading = False
        self._wave_loaded = True
        if self._local_orbit_in_use():
            self._mark_offline_orbit_ready()
            return
        self._offline_orbit_message()
        self._mark_offline_orbit_ready()

    def _shuffled_offline(self, current=None) -> list[Track]:  # noqa: ANN001
        items = list(self._offline_pool)
        random.shuffle(items)
        if len(items) > 1 and self._last_offline_artist:
            for index in range(1, len(items)):
                if (
                    track_artists(items[index])
                    != self._last_offline_artist
                ):
                    items[0], items[index] = items[index], items[0]
                    break
        if current is not None and len(items) > 1:
            current_id = int(getattr(current, "id", 0) or 0)
            if int(getattr(items[0], "id", 0) or 0) == current_id:
                for index in range(1, len(items)):
                    if int(getattr(items[index], "id", 0) or 0) != current_id:
                        items[0], items[index] = items[index], items[0]
                        break
        return items

    def _orbit_repeat_mode(self) -> str:
        if getattr(self, "_orbit_shuffle_active", False):
            return "shuffle"
        if getattr(self, "offline", False) and getattr(
            self, "_offline_shuffle", False
        ):
            return "shuffle"
        return "track" if getattr(self, "_repeat", False) else "off"

    def _likes_repeat_mode(self) -> str:
        if getattr(self, "_likes_shuffle", False):
            return "shuffle"
        return "track" if getattr(self, "_likes_repeat", False) else "off"

    def _echo_repeat_mode(self) -> str:
        return "track" if getattr(self, "_echo_repeat", False) else "off"

    def _orbit_linked_to_likes(self) -> bool:
        return bool(
            getattr(self, "_orbit_link_source", None) == "likes"
            or getattr(self, "_orbit_shuffle_active", False)
            or getattr(self, "_orbit_shuffle_pool", None)
            or getattr(self, "_restore_stars_orbit", False)
        )

    def _linked_repeat_keys(self, key: str) -> set[str]:
        linked = {key}
        if key in {"wave", "disk"} and getattr(
            self, "_local_orbit_active", False
        ):
            linked.update(("wave", "disk"))
        if key in {"wave", "likes"} and self._orbit_linked_to_likes():
            linked.update(("wave", "likes"))
        return linked

    def _sync_likes_repeat_flags(self, mode: str) -> None:
        self._likes_shuffle = mode == "shuffle"
        self._likes_repeat = mode == "track"

    @staticmethod
    def _speed_key_for_mode(mode: str | None) -> str:
        if mode == "likes":
            return "likes"
        if mode == "search":
            return "echo"
        if mode == "disk":
            return "disk"
        return "wave"

    @staticmethod
    def _speed_key_for_context(context: str | None) -> str:
        if context == "likes":
            return "likes"
        if context in {"echo", "search"}:
            return "echo"
        if context in {"disk", "local"}:
            return "disk"
        return "wave"

    def _linked_speed_keys(self, key: str) -> set[str]:
        linked = {key}
        if key in {"wave", "disk"} and getattr(
            self, "_local_orbit_active", False
        ):
            linked.update(("wave", "disk"))
        if key in {"wave", "likes"} and self._orbit_linked_to_likes():
            linked.update(("wave", "likes"))
        return linked

    def _audio_speed_key(self) -> str | None:
        player = getattr(self, "player", None)
        context = getattr(self, "_player_context", None) or getattr(
            self, "_audio_context", None
        )
        if context is None:
            return None
        has_audio = bool(
            getattr(player, "has_source", False)
            or getattr(self, "_loading_track_id", None) is not None
            or getattr(self, "_background_load", False)
        )
        if not has_audio:
            return None
        return self._speed_key_for_context(context)

    def _set_player_rate_only(self, rate: float) -> None:
        self.player.set_rate(rate)
        set_playback_rate(rate)

    def _sync_tab_speed_ui(self, mode: str | None = None) -> None:
        key = self._speed_key_for_mode(
            getattr(self, "_mode", "wave") if mode is None else mode
        )
        rate = float(
            getattr(self, "_speed_by_tab", {}).get(key, 1.0)
        )
        self.radio_page.set_speed(rate)
        audio_key = self._audio_speed_key()
        if audio_key is None or audio_key in self._linked_speed_keys(key):
            self._set_player_rate_only(rate)

    def _apply_speed_for_context(self, context: str | None) -> float:
        key = self._speed_key_for_context(context)
        rate = float(
            getattr(self, "_speed_by_tab", {}).get(key, 1.0)
        )
        self._set_player_rate_only(rate)
        active_key = self._speed_key_for_mode(
            getattr(self, "_mode", "wave")
        )
        if active_key == key or active_key in self._linked_speed_keys(key):
            self.radio_page.set_speed(rate)
        return rate

    def _sync_orbit_speed_from(self, source_mode: str | None) -> None:
        source_key = self._speed_key_for_mode(source_mode)
        if source_key in {"likes", "disk"}:
            speeds = getattr(self, "_speed_by_tab", None)
            if speeds is not None:
                speeds["wave"] = speeds.get(source_key, 1.0)

    def _capture_orbit_source(self):
        mode = getattr(self, "_mode", None)
        key = self._speed_key_for_mode(mode)
        if key not in {"likes", "disk"}:
            return None
        if key == "likes":
            if getattr(self, "_likes_shuffle", False):
                repeat = "shuffle"
            elif getattr(self, "_likes_repeat", False):
                repeat = "track"
            else:
                repeat = "off"
        else:
            repeat = getattr(self, "_disk_repeat_mode", "off")
        speeds = getattr(self, "_speed_by_tab", None) or {}
        speed = float(speeds.get(key, 1.0))
        return key, speed, repeat

    def _apply_orbit_source_sync(
        self, source, force_mode: str | None = None
    ) -> None:  # noqa: ANN001
        if not source:
            self._orbit_link_source = None
            persist = getattr(self, "_persist_repeat_modes", None)
            if callable(persist):
                persist()
            return
        key, speed, repeat = source
        self._orbit_link_source = key
        speeds = getattr(self, "_speed_by_tab", None)
        if speeds is not None:
            speeds["wave"] = speed
        if key != "likes":
            return
        mode = force_mode or repeat
        if mode == "shuffle":
            self._repeat = False
            self._likes_repeat = False
            if getattr(self, "offline", False):
                self._offline_shuffle = True
                self._orbit_shuffle_active = False
            else:
                self._orbit_shuffle_active = True
            persist = getattr(self, "_persist_repeat_modes", None)
            if callable(persist):
                persist()
            return
        if mode == "track":
            self._repeat = True
            self._likes_repeat = True
            self._orbit_shuffle_active = False
            persist = getattr(self, "_persist_repeat_modes", None)
            if callable(persist):
                persist()
            return
        self._repeat = False
        self._likes_repeat = False
        self._orbit_shuffle_active = False
        persist = getattr(self, "_persist_repeat_modes", None)
        if callable(persist):
            persist()

    def _restore_tab_repeat_modes(self) -> None:
        settings = self.settings
        wave_mode = settings.wave_repeat_mode
        self._repeat = wave_mode == "track"
        if wave_mode == "shuffle" and getattr(self, "offline", False):
            self._offline_shuffle = True
        likes_mode = settings.likes_repeat_mode
        self._likes_repeat = likes_mode == "track"
        self._likes_shuffle = likes_mode == "shuffle"
        self._echo_repeat = settings.echo_repeat_mode == "track"
        disk_mode = settings.disk_repeat_mode
        if disk_mode == "off":
            local_mode = settings.local_orbit_repeat
            if local_mode in {"track", "folder", "shuffle"}:
                disk_mode = local_mode
        if disk_mode in {"off", "track", "folder", "shuffle"}:
            self._disk_repeat_mode = disk_mode

    def _persist_repeat_modes(self) -> None:
        settings = getattr(self, "settings", None)
        if settings is None or not getattr(
            settings, "remember_position", False
        ):
            return
        try:
            linked_likes = self._orbit_linked_to_likes()
            orbit_mode = self._orbit_repeat_mode()
            wave_mode = (
                "off"
                if orbit_mode == "shuffle" and linked_likes
                else orbit_mode
            )
            settings.wave_repeat_mode = wave_mode
            settings.likes_repeat_mode = (
                orbit_mode if linked_likes else self._likes_repeat_mode()
            )
            settings.echo_repeat_mode = self._echo_repeat_mode()
            settings.disk_repeat_mode = self._disk_repeat_mode
            settings.local_orbit_repeat = self._disk_repeat_mode
        except Exception:  # noqa: BLE001
            pass

    def _sync_repeat_ui_for_mode(self, mode: str | None = None) -> None:
        mode = getattr(self, "_mode", "wave") if mode is None else mode
        radio = self.radio_page
        if mode == "disk":
            radio.set_local_repeat_enabled(True)
            radio.set_orbit_shuffle_enabled(False)
            radio.set_repeat_mode(self._disk_repeat_mode)
            return
        if mode == "wave":
            if getattr(self, "_local_orbit_active", False):
                radio.set_local_repeat_enabled(True)
                radio.set_orbit_shuffle_enabled(False)
                radio.set_repeat_mode(self._disk_repeat_mode)
            else:
                self._sync_orbit_repeat_ui()
            return
        if mode == "likes":
            radio.set_local_repeat_enabled(False)
            radio.set_orbit_shuffle_enabled(
                self._orbit_shuffle_cycle_active()
            )
            if self._orbit_linked_to_likes():
                repeat_mode = self._orbit_repeat_mode()
            else:
                repeat_mode = self._likes_repeat_mode()
            radio.set_repeat_mode(repeat_mode)
            return
        if mode == "search":
            radio.set_local_repeat_enabled(False)
            radio.set_orbit_shuffle_enabled(False)
            radio.set_repeat_mode(self._echo_repeat_mode())
            return
        radio.set_local_repeat_enabled(False)
        radio.set_orbit_shuffle_enabled(self._orbit_shuffle_cycle_active())
        radio.set_repeat_mode(
            "track" if getattr(self, "_repeat", False) else "off"
        )

    def _local_orbit_in_use(self) -> bool:
        return bool(
            getattr(self, "_local_orbit_active", False)
            and (
                getattr(self, "_play_context", None) == "local"
                or getattr(self, "_player_context", None) == "local"
                or getattr(self, "_audio_context", None) == "local"
            )
        )

    def _orbit_shuffle_cycle_active(self) -> bool:
        return bool(
            getattr(self, "offline", False)
            or getattr(self, "_orbit_shuffle_active", False)
            or getattr(self, "_orbit_shuffle_pool", None)
        )

    def _clear_orbit_shuffle_session(self) -> None:
        self._orbit_shuffle_active = False
        self._orbit_shuffle_pool = []
        self._orbit_shuffle_queue = []
        self._orbit_shuffle_index = -1
        self._likes_shuffle = False
        self._likes_shuffle_pool = []
        self._likes_shuffle_queue = []
        self._likes_shuffle_index = -1
        self._repeat = False
        self._orbit_link_source = None
        settings = getattr(self, "settings", None)
        if settings is not None:
            try:
                settings.stars_orbit_active = False
                settings.stars_orbit_mode = "off"
            except Exception:  # noqa: BLE001
                pass

    def _sync_orbit_repeat_ui(self) -> None:
        radio = getattr(self, "radio_page", None)
        if radio is None or getattr(radio, "_local_orbit", False):
            return
        set_local_repeat = getattr(radio, "set_local_repeat_enabled", None)
        if callable(set_local_repeat):
            set_local_repeat(False)
        set_shuffle_cycle = getattr(
            radio, "set_orbit_shuffle_enabled", None
        )
        if callable(set_shuffle_cycle):
            set_shuffle_cycle(self._orbit_shuffle_cycle_active())
        set_repeat_mode = getattr(radio, "set_repeat_mode", None)
        if callable(set_repeat_mode):
            set_repeat_mode(self._orbit_repeat_mode())

    def _rebuild_orbit_shuffle_queue(self, pool, current) -> None:  # noqa: ANN001
        pool = list(pool or [])
        if not pool:
            self._orbit_shuffle_active = False
            return
        index = self._find_index(pool, current) if current is not None else -1
        if index >= 0:
            rest = [
                item
                for position, item in enumerate(pool)
                if position != index
            ]
            random.shuffle(rest)
            queue = [pool[index], *rest]
            queue_index = 0
        else:
            queue = pool
            random.shuffle(queue)
            queue_index = 0
        self._orbit_shuffle_queue = queue
        self._orbit_shuffle_index = queue_index
        self._orbit_shuffle_active = True
        self._wave_tracks = list(queue)
        if current is not None:
            self._wave_track = current

    def _rebuild_offline_queue(self) -> None:
        pool = list(self._offline_pool)
        if not pool:
            self._offline_queue = []
            self._offline_index = -1
            self._wave_tracks = []
            return
        current = self._current if self._current is not None else self._wave_track
        current_index = (
            self._find_index(pool, current) if current is not None else -1
        )
        if getattr(self, "_offline_shuffle", False):
            if current_index >= 0:
                rest = [
                    item
                    for index, item in enumerate(pool)
                    if index != current_index
                ]
                random.shuffle(rest)
                queue = [pool[current_index], *rest]
            else:
                queue = self._shuffled_offline(current=current)
            index = 0
        else:
            queue = pool
            index = current_index if current_index >= 0 else 0
        self._offline_queue = queue
        self._offline_index = index
        self._wave_tracks = list(queue)
        if current is not None:
            self._wave_track = current

    def _offline_next(
        self, automatic: bool, background: bool = False
    ) -> None:
        current = self._current or self._wave_track
        if automatic:
            self._note_finished()
        else:
            self._note_skip()
        if not self._offline_queue:
            self._load_offline_orbit(reset=True)
            return
        index = -1
        if current is not None:
            index = next(
                (
                    position
                    for position, track in enumerate(self._offline_queue)
                    if int(track.id) == int(current.id)
                ),
                -1,
            )
        next_index = index + 1
        if next_index >= len(self._offline_queue):
            self._last_offline_artist = (
                track_artists(current) if current is not None else ""
            )
            if getattr(self, "_offline_shuffle", False):
                self._offline_queue = self._shuffled_offline(current=current)
            else:
                self._offline_queue = list(self._offline_pool)
            next_index = 0
            self._wave_tracks = list(self._offline_queue)
        self._offline_index = next_index
        self.player.stop()
        self._play_track(
            self._offline_queue[self._offline_index],
            context="wave",
            force=True,
            background=background,
        )

    def _offline_prev(self, background: bool = False) -> None:
        current = self._current or self._radio_display_track()
        if current is None or not self._offline_queue:
            return
        index = next(
            (
                position
                for position, track in enumerate(self._offline_queue)
                if int(track.id) == int(current.id)
            ),
            -1,
        )
        if index > 0:
            self._note_skip()
            self._offline_index = index - 1
            self.player.stop()
            self._play_track(
                self._offline_queue[self._offline_index],
                context="wave",
                force=True,
                background=background,
            )
        else:
            self.player.seek(0)

    def _apply_offline_ui(self) -> None:
        self.radio_page.set_offline_mode(self.offline)
        self.radio_page.set_quality_hidden(self.offline)
        self.likes_page.list.set_likes_enabled(not self.offline)
        self.likes_page.list.set_likes_visible(not self.offline)
        self.album_page.list.set_likes_enabled(not self.offline)
        if self.offline:
            self._startup_likes_pending = False
            if self._mode == "search":
                self._mode = "wave"
                self.radio_page.show_search(False)
                self.radio_page.set_active_tab("wave")
        _sync_player_bookmark_state_for(self)
        self._update_pinned_state()

    def _on_offline_mode_toggled(self, enabled: bool) -> None:
        if self.radio_page._guest_mode:
            return
        if enabled:
            self.settings.offline_mode = True
            self._enter_offline()
        else:
            self.settings.offline_mode = False
            run_task(
                self.service.profile,
                on_done=self._leave_offline,
                on_error=lambda _error: self._offline_connection_failed(),
            )

    def _stop_current_for_mode_switch(self) -> bool:
        had_track = (
            self._current is not None or self.player.has_source
        )
        if not had_track:
            return False
        self._cancel_load()
        self.service.cancel_load()
        self.player.stop()
        self._current = None
        self._wave_track = None
        self._player_context = None
        self._switching = False
        self._recovering = 0
        self._offline_preserve_current = False
        self.radio_page.set_playing(False)
        return True

    def _enter_offline(self) -> None:
        preserve_local_orbit = self._local_orbit_in_use()
        preserve_stars_orbit = bool(
            not preserve_local_orbit
            and _stars_orbit_playback_for(self)
        )
        enter_from_orbit = bool(
            getattr(self, "_mode", None) == "wave"
            and not preserve_local_orbit
        )
        self.offline = True
        _sync_service_offline_mode_for(self)
        self._clear_orbit_shuffle_session()
        self._offline_shuffle = True
        self._offline_local_orbit_pending = 0
        self._startup_likes_pending = False
        self._likes_loading = False
        self._likes_started = False
        self._likes_offset = 0
        self._likes_all_tracks = []
        self._likes_all_loaded = False
        self._likes_all_loading = False
        self._likes_all_request += 1
        if self._dl_active:
            self._download_all_cancel()
        self._offline_pool = []
        self._offline_queue = []
        self._offline_index = -1
        self._offline_preserve_current = False
        self._wave_loading = False
        # Локальный трек, локальная орбита и трек из «Звёзд» продолжают играть.
        preserve = bool(
            preserve_local_orbit
            or preserve_stars_orbit
            or (
                self._play_context in {"disk", "likes"}
                and (
                    self.player.has_source
                    or self._current is not None
                )
            )
        )
        self._offline_preserve_current = bool(
            preserve and not preserve_local_orbit
        )
        if not preserve:
            self._stop_current_for_mode_switch()
        self._autoplay_after_load = bool(enter_from_orbit and not preserve)
        self._wave_seed = None
        self._wave_seed_id = 0
        self._wave_artist_only_id = 0
        self._wave_artist_only_tracks = []
        self._wave_artist_only_page = 0
        self._wave_artist_only_has_more = False
        self._wave_station = WAVE_STATION
        self.settings.wave_seed_id = 0
        self.settings.wave_seed_title = ""
        self.settings.wave_mode = "track"
        self.settings.wave_artist_id = 0
        if not preserve_local_orbit:
            self.radio_page.set_seed_wave(None)
        self._apply_offline_ui()
        self._apply_cached_avatar()
        if preserve_local_orbit:
            self._offline_waiting_for_scan = False
            self._load_offline_likes_async()
        else:
            self._sync_orbit_repeat_ui()
            if _downloads_scan_pending_for(self):
                self._offline_waiting_for_scan = True
                self._likes_loading = False
                self.likes_page.show_loading("Загружаем «Звёзды»…")
                if not preserve:
                    self.radio_page.set_loading(True, orbit=True)
            else:
                self._offline_waiting_for_scan = False
                self._load_offline_likes_async()
                self._load_wave(reset=True)
        self._toast("Офлайн-режим включён")

    def _refresh_online_track_metadata(self, track) -> None:  # noqa: ANN001
        if track is None or getattr(track, "is_disk", False):
            return
        try:
            track_id = int(getattr(track, "id", 0) or 0)
        except (TypeError, ValueError):
            return
        if track_id <= 0:
            return
        generation = self._account_generation
        run_task(
            self.service.get_track,
            track_id,
            on_done=lambda full: self._apply_online_track_metadata(
                full, track_id, generation
            ),
            on_error=lambda _error: None,
        )

    def _apply_online_track_metadata(
        self, track, track_id: int, generation: int
    ) -> None:  # noqa: ANN001
        if generation != self._account_generation or track is None:
            return
        for name in (
            "_likes_track",
            "_wave_track",
            "_echo_track",
            "_disk_track",
        ):
            current = getattr(self, name, None)
            if current is not None and int(getattr(current, "id", 0) or 0) == track_id:
                setattr(self, name, track)
        displayed = getattr(self.radio_page, "_track", None)
        displayed_id = 0
        if displayed is not None:
            try:
                displayed_id = int(getattr(displayed, "id", 0) or 0)
            except (TypeError, ValueError):
                displayed_id = 0
        if displayed_id != track_id:
            return
        self._current = track
        self.radio_page.replace_track_metadata(
            track, self._is_liked(track_id)
        )
        self.player_title.setText(track_title(track))
        self.player_meta.setText(track_meta(track))
        self.player_cover.set_url(
            track_cover_url(track, "400x400"), "400x400"
        )
        self._update_bitrate(track)

    def _adopt_online_metadata_for_displayed(
        self, tracks
    ) -> None:
        """????????? ??????-???????? ???????? ????? ??????? ???????."""
        displayed = getattr(self.radio_page, "_track", None)
        if displayed is None:
            return
        try:
            track_id = int(getattr(displayed, "id", 0) or 0)
        except (TypeError, ValueError):
            return
        if track_id <= 0:
            return
        for track in tracks or []:
            if track is None or track is displayed:
                continue
            try:
                if int(getattr(track, "id", 0) or 0) != track_id:
                    continue
            except (TypeError, ValueError):
                continue
            generation = getattr(self, "_account_generation", 0)
            self._apply_online_track_metadata(track, track_id, generation)
            return

    def _leave_offline(self, profile) -> None:
        display_track = getattr(self.radio_page, "_track", None)
        if display_track is None:
            display_track = self._current
        preserve_local_orbit = self._local_orbit_in_use()
        self._clear_orbit_shuffle_session()
        self._offline_shuffle = True
        self._offline_preserve_current = False
        self.settings.offline_mode = False
        if isinstance(profile, dict):
            self.service.cache_profile(profile)
        self.offline = False
        _sync_service_offline_mode_for(self)
        self._offline_waiting_for_scan = False
        self._offline_local_orbit_pending = 0
        was_disk_playing = (
            self._play_context == "disk" and self.player.is_playing
        )
        was_likes_playing = (
            self._play_context == "likes" and self.player.is_playing
        )
        self._autoplay_after_load = False
        if not was_disk_playing and not preserve_local_orbit:
            self._stop_current_for_mode_switch()
        if was_likes_playing:
            self.switch_mode("wave")
        self._offline_likes_request += 1
        self._wave_loading = False
        self._likes_loading = False
        self._likes_started = False
        self._likes_offset = 0
        self._likes_all_tracks = []
        self._likes_all_loaded = False
        self._likes_all_loading = False
        self._likes_all_request += 1
        self._offline_pool = []
        self._offline_queue = []
        self._offline_index = -1
        if self._local_orbit_active and not preserve_local_orbit:
            self._stop_local_orbit()
        self._apply_offline_ui()
        self._load_likes_ids()
        if preserve_local_orbit:
            pass
        elif was_likes_playing:
            self._refresh_wave()
        elif not was_disk_playing:
            if self._mode == "wave":
                # Вернулись в онлайн из офлайн-орбиты: обновляем
                # и сразу включаем свежую орбиту.
                self._refresh_wave()
            else:
                self._load_wave(reset=True)
        generation = self._account_generation
        run_task(
            self.service.fetch_avatar_url,
            on_done=lambda url: self._on_account_avatar(url, generation),
            on_error=lambda _error: None,
        )
        if not preserve_local_orbit:
            self._refresh_online_track_metadata(display_track)
        self._toast("Онлайн-режим включён")

    def _offline_connection_failed(self) -> None:
        self._apply_offline_ui()
        self._toast("Нет соединения — офлайн-режим остался включён")

    def _load_wave(self, reset: bool = False) -> None:
        if reset and self._local_orbit_active:
            self._stop_local_orbit()
        if reset:
            self._orbit_shuffle_active = False
        if self.offline:
            self._load_offline_orbit(reset)
            return
        if self._wave_artist_only_id:
            if reset:
                # «Обновить орбиту» в artist-only режиме: заново
                # запрашиваем первую страницу этого исполнителя.
                self._fetch_artist_only_first()
                return
            if self._wave_artist_only_has_more:
                if self._wave_loading:
                    return
                self._wave_loading = True
                token = self._seed_request
                artist_id = self._wave_artist_only_id
                page = self._wave_artist_only_page
                run_task(
                    self.service.artist_tracks_page,
                    int(artist_id),
                    int(page),
                    100,
                    on_done=lambda result: self._on_artist_only_next(
                        result, token
                    ),
                    on_error=lambda message: self._on_artist_only_page_error(
                        message, token
                    ),
                )
                return
            # Все страницы исполнителя уже загружены — перемешиваем
            # накопленный список и начинаем его заново.
            self._replenish_artist_only()
            return
        if self._wave_loading:
            return
        self._wave_loading = True
        if reset or not self._wave_tracks:
            self.radio_page.set_loading(True, orbit=True)
        queue = None
        if not reset and self._wave_tracks:
            queue = int(self._wave_tracks[-1].id)
        generation = self._account_generation
        run_task(
            self.service.wave_tracks,
            queue,
            self._wave_station,
            on_done=lambda result: self._on_wave(result, reset, generation),
            on_error=lambda message: self._on_wave_error(message, generation),
        )

    def _on_wave(self, result, reset: bool, generation: int) -> None:
        if generation != self._account_generation or self.offline:
            return
        tracks, liked, batch_id = result
        self._wave_loading = False
        self._wave_loaded = True

        existing = {int(track.id) for track in self._wave_tracks}
        added: list[Track] = []
        for track in tracks:
            track_id = int(track.id)
            if track_id in existing:
                continue
            existing.add(track_id)
            added.append(track)

        if reset:
            self._wave_tracks = added
        else:
            self._wave_tracks.extend(added)

        if batch_id:
            self._wave_batch_id = batch_id

        if reset and self._wave_seed_id:
            seed = next(
                (
                    track
                    for track in self._wave_tracks
                    if int(track.id) == self._wave_seed_id
                ),
                None,
            )
            if seed is not None:
                self._wave_seed = seed
                self._wave_tracks = self._queue_with_current(
                    self._wave_tracks, seed
                )

        for track_id, value in liked.items():
            if value:
                self._liked_ui.add(track_id)
        if reset:
            self._wave_liked.clear()
            self._wave_liked.update(t for t, v in liked.items() if v)

        self.radio_page.set_loading(False)
        restored = False
        if reset and self._restore_track_id:
            saved_id = self._restore_track_id
            saved_position = self._restore_position
            self._restore_track_id = 0
            self._restore_position = 0
            found = next(
                (track for track in self._wave_tracks if int(track.id) == saved_id),
                None,
            )
            if found is not None:
                self._apply_restored_track(found, saved_position)
            else:
                generation = self._restore_generation
                run_task(
                    self.service.get_track,
                    saved_id,
                    on_done=lambda track: self._apply_restored_track(
                        track, saved_position, generation
                    ),
                    on_error=lambda _error: self._fallback_first_track(),
                )
            restored = True
        if self._current is None and not restored:
            if self._wave_tracks:
                first = self._wave_tracks[0]
                self._wave_track = first
                self.radio_page.set_track(first, self._is_liked(int(first.id)))
                self.radio_page.set_position(0)
            else:
                self.radio_page.show_message(
                    "Орбита пока молчит",
                    "Нажмите ↻, чтобы попробовать снова",
                )
        elif self._mode == "wave" and self._current is not None:
            self.radio_page.set_liked(self._is_liked(int(self._current.id)))

        if self._autoplay_after_load:
            self._autoplay_after_load = False
            target = self._wave_track
            if target is None and added:
                target = added[0]
            if target is not None:
                self._play_track(target, context="wave")
        if not restored:
            self._mark_startup_content_ready()

    def _apply_restored_track(
        self, track: Track, position: int, generation: int | None = None
    ) -> None:
        if generation is not None and generation != self._restore_generation:
            return
        if self._current is not None:
            return
        self._wave_track = track
        if all(int(item.id) != int(track.id) for item in self._wave_tracks):
            self._wave_tracks.insert(0, track)
        self._clear_track_info()
        self._set_track_ui(track)
        duration = int(getattr(track, "duration_ms", 0) or 0)
        self._wave_duration = duration
        if duration > 0:
            position = min(position, max(0, duration - 1000))
        self._wave_position = position
        self.radio_page.set_duration(duration)
        self.radio_page.set_position(position)
        self.radio_page.set_playing(False)
        if self.settings.autoplay_on_start:
            QTimer.singleShot(
                0,
                lambda: self._play_track(
                    track, context="wave", force=True, start_at=position
                ),
            )
        self._mark_startup_content_ready()

    def _begin_stars_orbit_restore(self) -> None:
        mode = self._restore_stars_orbit_mode
        if mode not in {"off", "track", "shuffle"}:
            mode = "shuffle"
            self._restore_stars_orbit_mode = mode
        self._orbit_shuffle_active = mode == "shuffle"
        self._orbit_shuffle_pool = []
        self._orbit_shuffle_queue = []
        self._orbit_shuffle_index = -1
        self._repeat = mode == "track"
        self._likes_shuffle = False
        self._wave_loading = True
        self._wave_loaded = False
        self.radio_page.set_seed_wave(None)
        self.radio_page.set_seed_wave_title("Орбита - Звёзды")
        self.radio_page.set_local_orbit(False)
        self.radio_page.set_loading(True, orbit=True)
        self._sync_orbit_repeat_ui()

    def _restore_stars_orbit_from_tracks(self, tracks) -> None:  # noqa: ANN001
        if not self._restore_stars_orbit:
            return
        unique: list[Track] = []
        seen: set[int] = set()
        for track in tracks or []:
            if track is None:
                continue
            try:
                track_id = int(track.id)
            except (TypeError, ValueError):
                continue
            if track_id in seen:
                continue
            seen.add(track_id)
            unique.append(track)
        if not unique:
            return
        saved_id = int(self._restore_track_id or 0)
        saved_position = max(0, int(self._restore_position))
        target = next(
            (item for item in unique if int(item.id) == saved_id),
            None,
        )
        if target is not None:
            self._finish_stars_orbit_restore(
                target, saved_position, unique
            )
            return
        self._restore_stars_orbit_tracks = list(unique)
        if self._restore_stars_orbit_fetching:
            return
        self._restore_stars_orbit_fetching = True
        generation = self._account_generation

        def done(full) -> None:  # noqa: ANN001
            self._restore_stars_orbit_fetching = False
            if (
                generation != self._account_generation
                or not self._restore_stars_orbit
            ):
                return
            pool_now = list(self._restore_stars_orbit_tracks)
            if full is not None:
                try:
                    full_id = int(full.id)
                except (TypeError, ValueError):
                    full_id = 0
                if full_id > 0 and all(
                    int(item.id) != full_id for item in pool_now
                ):
                    pool_now.insert(0, full)
                self._finish_stars_orbit_restore(
                    full, saved_position, pool_now
                )
            elif pool_now:
                self._finish_stars_orbit_restore(pool_now[0], 0, pool_now)

        def failed(_error) -> None:
            self._restore_stars_orbit_fetching = False
            if (
                generation != self._account_generation
                or not self._restore_stars_orbit
            ):
                return
            pool_now = list(self._restore_stars_orbit_tracks)
            if pool_now:
                self._finish_stars_orbit_restore(pool_now[0], 0, pool_now)

        if self.offline:
            failed("")
        else:
            run_task(
                self.service.get_track,
                saved_id,
                on_done=done,
                on_error=failed,
            )

    def _finish_stars_orbit_restore(
        self, track, position: int, pool  # noqa: ANN001
    ) -> None:
        if track is None:
            return
        self._restore_stars_orbit = False
        self._restore_stars_orbit_fetching = False
        self._restore_stars_orbit_tracks = []
        self._restore_track_id = 0
        self._restore_position = 0
        unique: list[Track] = []
        seen: set[int] = set()
        track_id = int(track.id)
        for item in pool or []:
            if item is None:
                continue
            try:
                item_id = int(item.id)
            except (TypeError, ValueError):
                continue
            if item_id in seen:
                continue
            seen.add(item_id)
            unique.append(item)
        if track_id not in seen:
            unique.insert(0, track)
            seen.add(track_id)
        mode = self._restore_stars_orbit_mode
        if mode not in {"off", "track", "shuffle"}:
            mode = "shuffle"
        duration = max(0, int(getattr(track, "duration_ms", 0) or 0))
        position = max(0, int(position))
        if duration > 0:
            position = min(position, max(0, duration - 1000))
        self._offline_shuffle = False
        self._orbit_shuffle_pool = list(unique)
        self._likes_shuffle = False
        self._likes_shuffle_pool = []
        self._likes_shuffle_queue = []
        self._likes_shuffle_index = -1
        self._repeat = mode == "track"
        self._orbit_shuffle_active = mode == "shuffle"
        if mode == "shuffle":
            rest = [
                item for item in unique if int(item.id) != track_id
            ]
            random.shuffle(rest)
            queue = [track, *rest]
            self._orbit_shuffle_queue = queue
            self._orbit_shuffle_index = 0
            self._wave_tracks = list(queue)
        else:
            self._orbit_shuffle_queue = []
            self._orbit_shuffle_index = -1
            self._wave_tracks = list(unique)
        self._wave_loaded = True
        self._wave_loading = False
        self._wave_seed = None
        self._wave_seed_id = 0
        self._wave_station = ""
        self._wave_batch_id = None
        self.settings.wave_seed_id = 0
        self.settings.wave_seed_title = ""
        self.settings.wave_artist_id = 0
        self.settings.stars_orbit_active = True
        self.settings.stars_orbit_mode = mode
        self.settings.wave_mode = (
            "shuffle" if mode == "shuffle" else "track"
        )
        self._wave_track = track
        self._wave_position = position
        self._wave_duration = duration
        self._current = track
        self._play_context = "wave"
        self._clear_track_info()
        self.radio_page.set_seed_wave(None)
        self.radio_page.set_seed_wave_title("Орбита - Звёзды")
        self.radio_page.set_local_orbit(False)
        self.radio_page.set_loading(False)
        self.radio_page.release_loading()
        self._set_track_ui(track)
        self.radio_page.set_duration(duration)
        self.radio_page.set_position(position)
        self.radio_page.set_playing(False)
        self._apply_position_ui(duration, position)
        self._sync_orbit_repeat_ui()
        if not self._restore_likes_track_id:
            self._likes_track = track
            self._likes_position = position
            self._likes_duration = duration
        if self.settings.autoplay_on_start:
            QTimer.singleShot(
                0,
                lambda: self._play_track(
                    track, context="wave", force=True, start_at=position
                ),
            )
        self._mark_startup_content_ready()

    def _abort_stars_orbit_restore(self) -> None:
        if (
            not self._restore_stars_orbit
            and not self._restore_stars_orbit_fetching
        ):
            return
        self._restore_stars_orbit = False
        self._restore_stars_orbit_fetching = False
        self._restore_stars_orbit_tracks = []
        self._restore_track_id = 0
        self._restore_position = 0
        self._orbit_shuffle_active = False
        self._orbit_shuffle_pool = []
        self._orbit_shuffle_queue = []
        self._orbit_shuffle_index = -1
        self._repeat = False
        self._wave_loading = False
        self.settings.stars_orbit_active = False
        self.settings.stars_orbit_mode = "off"
        self._load_wave(reset=True)

    def _apply_restored_likes_track(
        self, track, position: int, saved_id: int | None = None
    ) -> None:
        if track is None:
            return
        if saved_id is not None and int(track.id) != int(saved_id):
            return
        self._restore_likes_track_id = 0
        self._restore_likes_position = 0
        self._restore_likes_fetching = False
        duration = max(0, int(getattr(track, "duration_ms", 0) or 0))
        position = max(0, int(position))
        if duration > 0:
            position = min(position, max(0, duration - 1000))
        self._likes_track = track
        self._likes_position = position
        self._likes_duration = duration
        if (
            self._mode == "likes"
            and not self.player.has_source
            and not self._restore_stars_orbit
        ):
            self.radio_page.set_loading(False)
            self.radio_page.release_loading()
            self._restore_likes_ui()

    def _maybe_restore_likes_track(self, tracks=None) -> None:  # noqa: ANN001
        saved_id = int(self._restore_likes_track_id or 0)
        if not saved_id:
            return
        position = int(self._restore_likes_position or 0)
        candidates: list = []
        candidates.extend(tracks or [])
        candidates.extend(self._likes_all_tracks)
        candidates.extend(self.likes_page.list.tracks)
        target = None
        for item in candidates:
            if item is not None and int(item.id) == saved_id:
                target = item
                break
        if target is not None:
            self._apply_restored_likes_track(target, position, saved_id)
            return
        if self._restore_likes_fetching:
            return
        self._restore_likes_fetching = True
        generation = self._account_generation

        def done(full) -> None:  # noqa: ANN001
            self._restore_likes_fetching = False
            if generation != self._account_generation:
                return
            if int(self._restore_likes_track_id or 0) != saved_id:
                return
            if full is None:
                self._restore_likes_track_id = 0
                self._restore_likes_position = 0
                return
            self._apply_restored_likes_track(full, position, saved_id)

        def failed(_error) -> None:
            self._restore_likes_fetching = False
            if generation != self._account_generation:
                return
            if int(self._restore_likes_track_id or 0) == saved_id:
                self._restore_likes_track_id = 0
                self._restore_likes_position = 0

        if self.offline:
            failed("")
        else:
            run_task(
                self.service.get_track,
                saved_id,
                on_done=done,
                on_error=failed,
            )

    def _fallback_first_track(self) -> None:
        if self._current is not None or not self._wave_tracks:
            return
        first = self._wave_tracks[0]
        self._wave_track = first
        self.radio_page.set_track(first, self._is_liked(int(first.id)))
        self.radio_page.set_position(0)
        self._mark_startup_content_ready()

    def _refresh_wave(self, keep_seed: bool = False) -> None:
        if self._local_orbit_active:
            self._stop_local_orbit()
        self._clear_orbit_shuffle_session()
        self._orbit_link_source = None
        self._sync_orbit_repeat_ui()
        self._restore_track_id = 0
        self._restore_position = 0
        self._restore_generation += 1
        self._play_token += 1
        self._load_watchdog.stop()
        self._loading_track_id = None
        self.download_button.setEnabled(False)
        self.service.cancel_load()
        if not keep_seed:
            self._wave_seed = None
            self._wave_seed_id = 0
            self._wave_artist_only_id = 0
            self._wave_artist_only_tracks = []
            self._wave_artist_only_page = 0
            self._wave_artist_only_has_more = False
            self._wave_station = WAVE_STATION
            self.radio_page.set_seed_wave(None)
            self.settings.wave_seed_id = 0
            self.settings.wave_seed_title = ""
            self.settings.wave_mode = "track"
            self.settings.wave_artist_id = 0
        self._seed_play_next = False
        self._seed_request += 1
        self._update_pinned_state()
        self.settings.wave_track_id = 0
        self.settings.wave_position = 0
        self.settings.wave_saved_at = 0
        if self._wave_loading:
            return
        self.player.stop()
        self._current = None
        self._wave_track = None
        self._wave_tracks.clear()
        self._wave_position = 0
        self._wave_duration = 0
        self._wave_loaded = False
        self._wave_radio_sent = False
        self._player_context = None
        self._autoplay_after_load = True
        self._load_wave(reset=True)

    def _on_wave_error(self, message: str, generation: int) -> None:
        if generation != self._account_generation:
            return
        if self.offline:
            self._wave_loading = False
            self._load_offline_orbit(reset=True)
            return
        self._wave_loading = False
        self._autoplay_after_load = False
        self.radio_page.set_loading(False)
        if not self._wave_tracks:
            self.radio_page.show_message("Не удалось включить орбиту", message)
        self._toast_error(message)
        self._mark_startup_content_ready()

    @staticmethod
    def _queue_with_current(
        tracks: list[Track], current: Track | None
    ) -> list[Track]:
        ordered: list[Track] = []
        seen: set[int] = set()
        if current is not None:
            ordered.append(current)
            seen.add(int(current.id))
        for track in tracks:
            track_id = int(track.id)
            if track_id in seen:
                continue
            seen.add(track_id)
            ordered.append(track)
        return ordered

    def _advance_likes_shuffle(
        self, forward: bool = True, background: bool = False
    ) -> None:
        """Следующий трек в режиме «Перемешать треки» для «Звёзд»."""
        current = (
            self._audio_track
            if background
            else (self._current or self._likes_track)
        )
        queue = self._likes_shuffle_queue
        if not queue:
            pool = self._orbit_shuffle_tracks()
            if not pool and current is not None:
                pool = [current]
            if not pool:
                return
            self._likes_shuffle_pool = list(pool)
            queue = list(pool)
            random.shuffle(queue)
            self._likes_shuffle_queue = queue
            self._likes_shuffle_index = -1
        index = self._find_index(queue, current) if current else -1
        if forward:
            index = index + 1 if index >= 0 else 0
            if index >= len(queue):
                pool = self._orbit_shuffle_tracks()
                if pool:
                    self._likes_shuffle_pool = list(pool)
                    queue = list(pool)
                    random.shuffle(queue)
                    self._likes_shuffle_queue = queue
                index = 0
        else:
            index -= 1
            if index < 0:
                self.player.seek(0)
                return
        if not queue:
            return
        target = queue[index % len(queue)]
        if (
            current is not None
            and len(queue) > 1
            and int(target.id) == int(current.id)
        ):
            step = 1 if forward else -1
            index = (index + step) % len(queue)
            target = queue[index]
        self._likes_shuffle_index = index
        self.player.stop()
        self._play_track(
            target,
            context="likes",
            force=True,
            background=background,
        )

    def _live_likes_track(self) -> tuple[Track | None, int, int]:
        """Трек, который прямо сейчас звучит в «Звёздах»."""
        if not (
            getattr(self, "_play_context", None) == "likes"
            and getattr(self, "_player_context", None) == "likes"
            and getattr(self, "_audio_context", None) == "likes"
        ):
            return None, 0, 0
        track = getattr(self, "_current", None)
        player = getattr(self, "player", None)
        if (
            track is None
            or not bool(getattr(player, "has_source", False))
            or not bool(getattr(player, "is_playing", False))
        ):
            return None, 0, 0
        try:
            position = max(0, int(getattr(player, "position", 0) or 0))
        except (TypeError, ValueError):
            position = 0
        try:
            duration = max(
                0,
                int(getattr(player, "duration", 0) or 0),
                int(getattr(self, "_likes_duration", 0) or 0),
                int(getattr(track, "duration_ms", 0) or 0),
            )
        except (TypeError, ValueError):
            duration = 0
        return track, position, duration

    def _shuffle_likes_in_orbit(self) -> None:
        """Перемешивает все треки «Звёзд» и запускает их в «Орбите»."""
        tracks = self._orbit_shuffle_tracks()
        if not tracks:
            self._toast(
                "Нет скачанных треков для орбиты"
                if self.offline
                else "В «Звёздах» нет треков для орбиты"
            )
            return
        live_current, live_position, live_duration = MainPage._live_likes_track(
            self
        )
        capture = getattr(self, "_capture_orbit_source", None)
        source = capture() if callable(capture) else None
        if self.offline:
            self._start_offline_orbit_shuffle(tracks, source=source)
            return
        self._clear_orbit_shuffle_session()
        apply_source = getattr(self, "_apply_orbit_source_sync", None)
        if callable(apply_source):
            apply_source(source, force_mode="shuffle")
        self._offline_shuffle = False
        self._orbit_shuffle_active = True
        pool = list(tracks)
        if live_current is not None and all(
            int(track.id) != int(live_current.id) for track in pool
        ):
            pool.insert(0, live_current)
        self._orbit_shuffle_pool = pool
        if live_current is not None:
            rest = [
                track
                for track in pool
                if int(track.id) != int(live_current.id)
            ]
            random.shuffle(rest)
            queue = [live_current, *rest]
        else:
            queue = self._shuffled_orbit_queue()
        self._orbit_shuffle_queue = queue
        self._orbit_shuffle_index = 0
        self._wave_tracks = list(queue)
        self._wave_loaded = True
        self._wave_loading = False
        self._wave_seed = None
        self._wave_seed_id = 0
        self._wave_station = ""
        self._wave_batch_id = None
        self.settings.wave_seed_id = 0
        self.settings.wave_seed_title = ""
        self.settings.wave_mode = "shuffle"
        self.settings.wave_uid = getattr(self, "_account_uid", "")
        self.settings.stars_orbit_active = True
        self.settings.stars_orbit_mode = "shuffle"
        first = queue[0]
        if live_current is not None:
            # Трек уже играет в «Звёздах» — переносим его в «Орбиту»
            # без перезапуска, с той же позиции.
            self._wave_track = live_current
            self._wave_position = live_position
            self._wave_duration = live_duration
            self._current = live_current
            self._likes_track = live_current
            self._likes_position = live_position
            self._likes_duration = live_duration
            self._audio_track = live_current
            self._audio_context = "wave"
            self._player_context = "wave"
        else:
            self._wave_track = first
            self._wave_position = 0
            self._wave_duration = max(
                0, int(getattr(first, "duration_ms", 0) or 0)
            )
        self.radio_page.set_seed_wave(None)
        self.radio_page.set_seed_wave_title("Орбита - Звёзды")
        self.radio_page.set_local_orbit(False)
        if self._local_orbit_active:
            self._stop_local_orbit()
        if live_current is not None:
            if self._mode != "wave":
                self.switch_mode("wave")
            else:
                self._restore_wave_ui()
                self.radio_page.ensure_player_visible()
            self._sync_likes_playback_active()
            self._sync_orbit_repeat_ui()
            self._toast("Орбита перемешана")
            return
        if self._mode != "wave":
            self.switch_mode("wave")
        else:
            self._restore_wave_ui()
        self._play_track(first, context="wave", force=True)
        self._sync_orbit_repeat_ui()
        self._toast("Орбита перемешана")

    def _start_offline_orbit_shuffle(
        self, tracks, source=None
    ) -> None:  # noqa: ANN001
        pool = list(tracks or []) or list(
            getattr(self, "_offline_pool", None) or []
        )
        if not pool:
            self._toast("Нет скачанных треков для орбиты")
            return
        live_current, live_position, live_duration = MainPage._live_likes_track(
            self
        )
        self._offline_pool = list(pool)
        self._clear_orbit_shuffle_session()
        if source is None:
            capture = getattr(self, "_capture_orbit_source", None)
            source = capture() if callable(capture) else None
        apply_source = getattr(self, "_apply_orbit_source_sync", None)
        if callable(apply_source):
            apply_source(source, force_mode="shuffle")
        self._offline_shuffle = True
        if live_current is not None:
            if all(
                int(track.id) != int(live_current.id)
                for track in self._offline_pool
            ):
                self._offline_pool.insert(0, live_current)
            rest = [
                track
                for track in self._offline_pool
                if int(track.id) != int(live_current.id)
            ]
            random.shuffle(rest)
            queue = [live_current, *rest]
        else:
            queue = self._shuffled_offline()
        self._offline_queue = queue
        self._offline_index = 0
        self._wave_tracks = list(queue)
        self._wave_loaded = True
        self._wave_loading = False
        self._wave_seed = None
        self._wave_seed_id = 0
        self._wave_station = ""
        self._wave_batch_id = None
        self.settings.wave_seed_id = 0
        self.settings.wave_seed_title = ""
        self.settings.wave_mode = "shuffle"
        first = queue[0]
        if live_current is not None:
            self._wave_track = live_current
            self._wave_position = live_position
            self._wave_duration = live_duration
            self._current = live_current
            self._likes_track = live_current
            self._likes_position = live_position
            self._likes_duration = live_duration
            self._audio_track = live_current
            self._audio_context = "wave"
            self._player_context = "wave"
            self._offline_preserve_current = False
        else:
            self._wave_track = first
            self._wave_position = 0
            self._wave_duration = max(
                0, int(getattr(first, "duration_ms", 0) or 0)
            )
        self.radio_page.set_seed_wave(None)
        self.radio_page.set_seed_wave_title("Орбита - Звёзды")
        self.radio_page.set_local_orbit(False)
        if self._local_orbit_active:
            self._stop_local_orbit()
        if live_current is not None:
            if self._mode != "wave":
                self.switch_mode("wave")
            else:
                self._restore_wave_ui()
                self.radio_page.ensure_player_visible()
            self._sync_likes_playback_active()
            self._sync_orbit_repeat_ui()
            self._toast("Орбита перемешана")
            return
        if self._mode != "wave":
            self.switch_mode("wave")
        else:
            self._restore_wave_ui()
        self._play_track(first, context="wave", force=True)
        self._sync_orbit_repeat_ui()
        self._toast("Орбита перемешана")

    def _orbit_shuffle_tracks(self) -> list[Track]:
        tracks = list(
            self._likes_all_tracks or self.likes_page.list.tracks
        )
        if not tracks:
            tracks = list(self.likes_page.playback_tracks)
        if self.offline:
            tracks = [
                track
                for track in tracks
                if int(track.id) in self._downloaded_ids
            ]
        unique: list[Track] = []
        seen: set[int] = set()
        for track in tracks:
            track_id = int(track.id)
            if track_id in seen:
                continue
            seen.add(track_id)
            unique.append(track)
        return unique

    def _shuffled_orbit_queue(self) -> list[Track]:
        items = list(self._orbit_shuffle_pool)
        random.shuffle(items)
        return items

    def _advance_orbit_shuffle(
        self, forward: bool, background: bool = False
    ) -> None:
        queue = self._orbit_shuffle_queue
        if not queue:
            self._orbit_shuffle_active = False
            return
        if forward:
            index = self._orbit_shuffle_index + 1
            if index >= len(queue):
                self._orbit_shuffle_queue = self._shuffled_orbit_queue()
                self._wave_tracks = list(self._orbit_shuffle_queue)
                queue = self._orbit_shuffle_queue
                index = 0
        else:
            index = self._orbit_shuffle_index - 1
            if index < 0:
                self.player.seek(0)
                return
        target = queue[index % len(queue)]
        current = getattr(self, "_current", None)
        if (
            current is not None
            and len(queue) > 1
            and int(target.id) == int(current.id)
        ):
            step = 1 if forward else -1
            index = (index + step) % len(queue)
            target = queue[index]
        self._orbit_shuffle_index = index
        self.player.stop()
        self._play_track(
            target,
            context="wave",
            force=True,
            background=background,
        )

    def _advance_orbit_ordered(
        self, forward: bool, background: bool = False
    ) -> None:
        tracks = list(
            getattr(self, "_wave_tracks", None)
            or getattr(self, "_orbit_shuffle_pool", None)
            or []
        )
        if not tracks:
            return
        current = (
            self._audio_track
            if background
            else (
                self._current
                or self._audio_track
                or getattr(self, "_wave_track", None)
            )
        )
        index = self._find_index(tracks, current) if current is not None else -1
        if forward:
            if index < 0:
                index = 0
            elif index >= len(tracks) - 1:
                index = 0
            else:
                index += 1
            target = tracks[index]
        else:
            if index <= 0:
                self.player.seek(0)
                return
            index -= 1
            target = tracks[index]
        self.player.stop()
        self._play_track(
            target,
            context="wave",
            force=True,
            background=background,
        )

    def _seed_wave_from_current(self) -> None:
        track = self._current or self._radio_display_track()
        if track is None:
            self._toast("Сначала включите трек")
            return
        self._start_wave_from_track(
            track, play_next=self._mode in {"likes", "album", "albums"}
        )

    def _start_wave_from_track(
        self,
        track: Track,
        play_next: bool,
        station: str | None = None,
        display_title: str | None = None,
    ) -> None:
        capture = getattr(self, "_capture_orbit_source", None)
        source = capture() if callable(capture) else None
        if self._local_orbit_active:
            self._stop_local_orbit()
        self._clear_orbit_shuffle_session()
        apply_source = getattr(self, "_apply_orbit_source_sync", None)
        if callable(apply_source):
            apply_source(source)
        self._seed_play_next = play_next
        self._wave_seed = track
        self._wave_seed_id = int(track.id)
        self._wave_artist_only_id = 0
        self._wave_artist_only_tracks = []
        self._wave_artist_only_page = 0
        self._wave_artist_only_has_more = False
        self._artist_only_play_now = False
        station = station or f"track:{self._wave_seed_id}"
        self._wave_station = station
        mode = "track"
        artist_id = 0
        if station.startswith("artist:"):
            mode = "artist_radio"
            try:
                artist_id = max(0, int(station.split(":", 1)[1]))
            except (TypeError, ValueError, IndexError):
                artist_id = 0
        title = display_title or track_title(track)
        self._wave_batch_id = None
        self._wave_radio_sent = True
        self.settings.wave_seed_id = self._wave_seed_id
        self.settings.wave_seed_title = title
        self.settings.wave_mode = mode
        self.settings.wave_artist_id = artist_id
        self.radio_page.set_seed_wave(track)
        self.radio_page.set_seed_wave_title(title)
        self._seed_request += 1
        token = self._seed_request
        self._update_pinned_state()
        run_task(
            self.service.wave_radio_started,
            self._wave_station,
            on_error=lambda _error: None,
        )
        run_task(
            self.service.wave_tracks,
            None,
            self._wave_station,
            on_done=lambda result: self._on_seed_wave(result, token),
            on_error=lambda message: self._on_seed_wave_error(
                message, token
            ),
        )

    def _pinned_source_track(self) -> Track | None:
        # Закрепляем именно звучащий сейчас трек, в каком бы режиме
        # он ни играл: обычная орбита, радио или artist-only.
        return self._current or self._radio_display_track()

    def _pin_current_wave(self) -> None:
        track = self._pinned_source_track()
        if track is None:
            self._toast("Сначала включите трек")
            return
        seed_id = int(track.id)
        pins = self.settings.pinned_waves
        if any(pin["id"] == seed_id for pin in pins):
            self._toast("Орбита уже закреплена")
            return
        try:
            cover = track_cover_url(track, "200x200") or ""
        except Exception:  # noqa: BLE001
            cover = ""
        pins.append(
            {
                "id": seed_id,
                "title": track_title(track),
                "artist": track_artists(track),
                "cover": cover,
            }
        )
        self.settings.set_pinned_waves(pins)
        self._refresh_pinned_waves()
        self._toast("Орбита закреплена")

    def _unpin_wave(self, seed_id: int) -> None:
        seed_id = int(seed_id)
        pins = [
            pin
            for pin in self.settings.pinned_waves
            if pin["id"] != seed_id
        ]
        if len(pins) == len(self.settings.pinned_waves):
            return
        self.settings.set_pinned_waves(pins)
        was_active = (
            self._wave_seed_id == seed_id and self._wave_track is not None
        )
        self._refresh_pinned_waves()
        self._toast("Орбита откреплена")
        if was_active:
            # Активная орбита откреплена — начинаем свежую, как по «Обновить орбиту».
            self._refresh_wave()

    @staticmethod
    def _artist_id_for_track(track: Track | None) -> int:
        if track is None:
            return 0
        for artist in getattr(track, "artists", None) or []:
            try:
                artist_id = int(getattr(artist, "id", 0) or 0)
            except (TypeError, ValueError):
                artist_id = 0
            if artist_id > 0:
                return artist_id
        for album in getattr(track, "albums", None) or []:
            for artist in getattr(album, "artists", None) or []:
                try:
                    artist_id = int(getattr(artist, "id", 0) or 0)
                except (TypeError, ValueError):
                    artist_id = 0
                if artist_id > 0:
                    return artist_id
        return 0

    @staticmethod
    def _artist_radio_title(track: Track | None) -> str:
        artist = track_artists(track).strip() if track is not None else ""
        return f"Радио: {artist}" if artist else "Радио исполнителя"

    def _start_artist_only_from_menu(
        self, track: Track | None, artist_id: int
    ) -> None:
        if self.offline:
            self._toast("В офлайн-режиме радио недоступно")
            return
        if track is None:
            self._toast("Сначала включите трек")
            return
        if int(artist_id) <= 0:
            self._toast("Не удалось определить исполнителя")
            return
        self._start_artist_only(track, int(artist_id))

    def _start_artist_radio_from_menu(
        self, track: Track | None, artist_id: int
    ) -> None:
        if self.offline:
            self._toast("В офлайн-режиме радио недоступно")
            return
        if track is None:
            self._toast("Сначала включите трек")
            return
        if int(artist_id) <= 0:
            self._toast("Не удалось определить исполнителя")
            return
        self._start_wave_from_track(
            track,
            play_next=True,
            station=f"artist:{int(artist_id)}",
            display_title=self._artist_radio_title(track),
        )

    def _start_pinned_artist_only(self, seed_id: int) -> None:
        if self.offline:
            self._toast("В офлайн-режиме радио недоступно")
            return
        run_task(
            self.service.get_track,
            int(seed_id),
            on_done=self._start_artist_only_from_pinned,
            on_error=lambda _error: self._toast_top_error(
                "Не удалось запустить исполнителя"
            ),
        )

    def _start_artist_only_from_pinned(self, track: Track | None) -> None:
        if track is None:
            return
        artist_id = self._artist_id_for_track(track)
        if artist_id <= 0:
            self._toast("Не удалось определить исполнителя")
            return
        self._start_artist_only(track, artist_id)

    def _start_artist_only(self, track: Track, artist_id: int) -> None:
        capture = getattr(self, "_capture_orbit_source", None)
        source = capture() if callable(capture) else None
        if self._local_orbit_active:
            self._stop_local_orbit()
        self._clear_orbit_shuffle_session()
        apply_source = getattr(self, "_apply_orbit_source_sync", None)
        if callable(apply_source):
            apply_source(source)
        self._seed_play_next = True
        self._wave_seed = track
        self._wave_seed_id = int(track.id)
        self._wave_artist_only_id = int(artist_id)
        self._wave_artist_only_tracks = []
        self._wave_artist_only_page = 0
        self._wave_artist_only_has_more = True
        self._wave_station = f"artist:{int(artist_id)}"
        self._wave_batch_id = None
        self._wave_radio_sent = True
        self._artist_only_play_now = True
        title = track_artists(track) or "Исполнитель"
        self.settings.wave_seed_id = self._wave_seed_id
        self.settings.wave_seed_title = title
        self.settings.wave_mode = "artist_only"
        self.settings.wave_artist_id = int(artist_id)
        self.radio_page.set_seed_wave(track)
        self.radio_page.set_seed_wave_title(title)
        self.radio_page.set_loading(True, orbit=True)
        self._seed_request += 1
        self._update_pinned_state()
        self._fetch_artist_only_first()

    def _fetch_artist_only_first(self) -> None:
        if self._wave_artist_only_id <= 0:
            return
        self._wave_artist_only_tracks = []
        self._wave_artist_only_page = 0
        self._wave_artist_only_has_more = True
        self._wave_loading = True
        self.radio_page.set_loading(True, orbit=True)
        token = self._seed_request
        run_task(
            self.service.artist_tracks_page,
            int(self._wave_artist_only_id),
            0,
            100,
            on_done=lambda result: self._on_artist_only_first(
                result, token
            ),
            on_error=lambda message: self._on_artist_only_error(
                message, token
            ),
        )

    @staticmethod
    def _merge_artist_only_tracks(
        pool: list[Track], tracks: list[Track]
    ) -> list[Track]:
        seen: set[int] = set()
        for track in pool:
            try:
                seen.add(int(track.id))
            except (TypeError, ValueError):
                continue
        added: list[Track] = []
        for track in tracks or []:
            if track is None:
                continue
            try:
                track_id = int(track.id)
            except (TypeError, ValueError):
                continue
            if track_id in seen:
                continue
            seen.add(track_id)
            pool.append(track)
            added.append(track)
        return added

    def _on_artist_only_first(self, result, token: int) -> None:
        if token != self._seed_request or self._wave_artist_only_id <= 0:
            return
        tracks, has_more = result if result else ([], False)
        tracks = [track for track in tracks or [] if track is not None]
        if not tracks:
            self._on_artist_only_error(
                "У исполнителя не найдено треков", token
            )
            return
        self._merge_artist_only_tracks(
            self._wave_artist_only_tracks, tracks
        )
        self._wave_artist_only_page = 1
        self._wave_artist_only_has_more = bool(has_more)
        queue = list(tracks)
        random.shuffle(queue)
        self._wave_tracks = queue
        play_now = self._artist_only_play_now
        self._artist_only_play_now = False
        self._wave_track = queue[0]
        self._wave_position = 0
        self._wave_duration = 0
        self._wave_loading = False
        self._wave_loaded = True
        self._seed_play_next = False
        self.radio_page.set_loading(False)
        if self._mode != "wave":
            self.switch_mode("wave")
        self.radio_page.set_track(
            queue[0], self._is_liked(int(queue[0].id))
        )
        self.radio_page.set_position(0)
        restored = False
        if not play_now and self._restore_track_id:
            saved_id = self._restore_track_id
            saved_position = self._restore_position
            self._restore_track_id = 0
            self._restore_position = 0
            found = next(
                (
                    track
                    for track in self._wave_tracks
                    if int(track.id) == saved_id
                ),
                None,
            )
            if found is not None:
                self._apply_restored_track(found, saved_position)
            else:
                generation = self._restore_generation
                run_task(
                    self.service.get_track,
                    saved_id,
                    on_done=lambda track: self._apply_restored_track(
                        track, saved_position, generation
                    ),
                    on_error=lambda _error: None,
                )
            restored = True
        if play_now or (self._autoplay_after_load and not restored):
            self._autoplay_after_load = False
            self._play_track(
                self._wave_track or queue[0], context="wave", force=True
            )
        self._update_pinned_state()

    def _on_artist_only_next(self, result, token: int) -> None:
        if token != self._seed_request or self._wave_artist_only_id <= 0:
            return
        tracks, has_more = result if result else ([], False)
        tracks = [track for track in tracks or [] if track is not None]
        added = self._merge_artist_only_tracks(
            self._wave_artist_only_tracks, tracks
        )
        self._wave_artist_only_page += 1
        self._wave_artist_only_has_more = bool(has_more)
        if not added:
            self._wave_loading = False
            if self._wave_artist_only_has_more:
                # Страница оказалась без новых треков — пробуем
                # следующую, не останавливая текущее воспроизведение.
                self._load_wave(reset=False)
                return
            self._replenish_artist_only()
            return
        random.shuffle(added)
        self._wave_tracks.extend(added)
        self._wave_loading = False
        self._wave_loaded = True
        self.radio_page.set_loading(False)
        if self._autoplay_after_load:
            self._autoplay_after_load = False
            self._play_track(added[0], context="wave", force=True)
        self._update_pinned_state()

    def _replenish_artist_only(self) -> None:
        self._wave_loading = False
        self._wave_loaded = True
        tracks = [track for track in self._wave_artist_only_tracks]
        if not tracks:
            self.radio_page.set_loading(False)
            self._toast_top_error("У исполнителя не найдено треков")
            return
        random.shuffle(tracks)
        self._wave_tracks = tracks
        self.radio_page.set_loading(False)
        if self._autoplay_after_load:
            self._autoplay_after_load = False
            self._play_track(tracks[0], context="wave", force=True)
        self._update_pinned_state()

    def _on_artist_only_page_error(self, message: str, token: int) -> None:
        if token != self._seed_request or self._wave_artist_only_id <= 0:
            return
        # Если часть треков уже загружена, ошибка следующей страницы
        # не должна обрывать воспроизведение: просто зацикливаем
        # уже полученный список.
        if self._wave_artist_only_tracks:
            self._wave_artist_only_has_more = False
            self._replenish_artist_only()
            return
        self._on_artist_only_error(message, token)

    def _on_artist_only_error(self, message: str, token: int) -> None:
        if token != self._seed_request:
            return
        self._seed_play_next = False
        self._wave_artist_only_id = 0
        self._wave_artist_only_tracks = []
        self._wave_artist_only_page = 0
        self._wave_artist_only_has_more = False
        self._wave_loading = False
        self.radio_page.set_loading(False)
        self._toast_top_error(message)

    def _start_pinned_artist_radio(self, seed_id: int) -> None:
        if self.offline:
            self._toast("В офлайн-режиме радио недоступно")
            return
        run_task(
            self.service.get_track,
            int(seed_id),
            on_done=self._start_artist_radio_from_pinned,
            on_error=lambda _error: self._toast_top_error(
                "Не удалось запустить радио исполнителя"
            ),
        )

    def _start_artist_radio_from_pinned(self, track: Track | None) -> None:
        if track is None:
            return
        artist_id = self._artist_id_for_track(track)
        if artist_id <= 0:
            self._toast("Не удалось определить исполнителя")
            return
        self._start_wave_from_track(
            track,
            play_next=True,
            station=f"artist:{artist_id}",
            display_title=self._artist_radio_title(track),
        )

    def _start_pinned_track_wave(self, seed_id: int) -> None:
        if self.offline:
            self._toast("В офлайн-режиме радио недоступно")
            return
        run_task(
            self.service.get_track,
            int(seed_id),
            on_done=lambda track: (
                self._start_wave_from_track(track, play_next=True)
                if track is not None
                else None
            ),
            on_error=lambda _error: self._toast_top_error(
                "Не удалось запустить орбиту по треку"
            ),
        )

    def _open_pinned_album(self, seed_id: int) -> None:
        if self.offline:
            self._toast("В офлайн-режиме альбомы недоступны")
            return
        run_task(
            self.service.get_track,
            int(seed_id),
            on_done=self._open_album_from_pinned,
            on_error=lambda _error: self._toast_top_error(
                "Не удалось открыть альбом"
            ),
        )

    def _open_album_from_pinned(self, track: Track | None) -> None:
        if track is None:
            return
        albums = getattr(track, "albums", None) or []
        if not albums:
            self._toast("У этого трека нет альбома")
            return
        try:
            album_id = int(getattr(albums[0], "id", 0) or 0)
        except (TypeError, ValueError):
            album_id = 0
        if album_id <= 0:
            self._toast("У этого трека нет альбома")
            return
        self._open_album(album_id)

    def _open_pinned_albums(self, seed_id: int) -> None:
        if self.offline:
            self._toast("В офлайн-режиме альбомы недоступны")
            return
        run_task(
            self.service.get_track,
            int(seed_id),
            on_done=self._open_albums_from_pinned,
            on_error=lambda _error: self._toast_top_error(
                "Не удалось открыть альбомы"
            ),
        )

    def _open_albums_from_pinned(self, track: Track | None) -> None:
        if track is None:
            return
        artist_id = 0
        for artist in getattr(track, "artists", None) or []:
            try:
                artist_id = int(getattr(artist, "id", 0) or 0)
            except (TypeError, ValueError):
                artist_id = 0
            if artist_id > 0:
                break
        if artist_id <= 0:
            for album in getattr(track, "albums", None) or []:
                for artist in getattr(album, "artists", None) or []:
                    try:
                        artist_id = int(getattr(artist, "id", 0) or 0)
                    except (TypeError, ValueError):
                        artist_id = 0
                    if artist_id > 0:
                        break
                if artist_id > 0:
                    break
        if artist_id <= 0:
            self._toast("Не удалось определить исполнителя")
            return
        self._open_all_albums(artist_id)

    def _unpin_all_waves(self) -> None:
        pins = self.settings.pinned_waves
        if not pins:
            return
        if not confirm_action(
            self.window(),
            "Открепить все орбиты?",
            "Все закреплённые орбиты будут откреплены. "
            "Это действие нельзя отменить.",
            "Да",
            "Нет",
        ):
            return
        active_ids = {int(pin["id"]) for pin in pins}
        was_active = (
            self._wave_track is not None
            and self._wave_seed_id in active_ids
        )
        self.settings.set_pinned_waves([])
        self._refresh_pinned_waves()
        self._toast("Орбиты откреплены")
        if was_active:
            self._refresh_wave()

    def _activate_pinned_wave(self, seed_id: int) -> None:
        if self.offline:
            self._toast(
                "В офлайн-режиме закреплённые орбиты недоступны"
            )
            return
        seed_id = int(seed_id)
        if self._local_orbit_active:
            self._stop_local_orbit()
        if (
            self._wave_seed_id == seed_id
            and self._wave_track is not None
        ):
            if self._mode != "wave":
                self.switch_mode("wave")
            self._toggle_play()
            self._update_pinned_state()
            return
        if not any(
            pin["id"] == seed_id for pin in self.settings.pinned_waves
        ):
            return
        if self._loading_track_id is not None:
            self._cancel_load()
        run_task(
            self.service.get_track,
            seed_id,
            on_done=self._start_pinned_wave,
            on_error=lambda _error: self._toast_top_error(
                "Не удалось запустить закреплённую орбиту"
            ),
        )

    def _start_pinned_wave(self, track: Track) -> None:
        if track is None:
            return
        self._start_wave_from_track(track, play_next=True)

    def _pinned_playing(self) -> bool:
        return bool(
            not self.offline
            and self.player.is_playing
            and self._play_context == "wave"
        )

    def _update_pinned_state(self) -> None:
        active = 0 if self.offline else self._wave_seed_id
        self.radio_page.set_pinned_state(active, self._pinned_playing())

    def _refresh_pinned_waves(self) -> None:
        self.radio_page.set_pinned_waves(
            self.settings.pinned_waves,
            self._wave_seed_id,
        )
        self._update_pinned_state()

    def _on_seed_wave(self, result, token: int) -> None:
        if token != self._seed_request or self._wave_seed is None:
            return
        tracks, liked, batch_id = result
        self._wave_tracks = self._queue_with_current(
            list(tracks), self._wave_seed
        )
        if self._wave_track is None and self._wave_tracks:
            self._wave_track = self._wave_tracks[0]
        if batch_id:
            self._wave_batch_id = batch_id
        for track_id, value in liked.items():
            if value:
                self._liked_ui.add(track_id)
        if self._seed_play_next:
            self._seed_play_next = False
            self.switch_mode("wave")
        if len(self._wave_tracks) > 1:
            # Трек-затравка не доигрываем: сразу переходим к следующему.
            self._play_track(self._wave_tracks[1], context="wave")
        self._update_pinned_state()

    def _on_seed_wave_error(self, message: str, token: int) -> None:
        if token != self._seed_request:
            return
        self._wave_seed = None
        self._wave_seed_id = 0
        self._wave_artist_only_id = 0
        self._wave_artist_only_tracks = []
        self._wave_artist_only_page = 0
        self._wave_artist_only_has_more = False
        self._seed_play_next = False
        self._wave_station = WAVE_STATION
        self.radio_page.set_seed_wave(None)
        self.settings.wave_seed_id = 0
        self.settings.wave_seed_title = ""
        self.settings.wave_mode = "track"
        self.settings.wave_artist_id = 0
        self._update_pinned_state()
        self._toast_top_error(message)

    def _close_seed_wave(self) -> None:
        if self._local_orbit_active:
            # Крестик на закреплённом «Проводнике» закрывает локальную
            # орбиту и обновляет обычную.
            self._stop_local_orbit()
            self._refresh_wave()
            return
        if (
            not self._wave_seed_id
            and self._wave_seed is None
            and not self._orbit_shuffle_active
            and not getattr(self, "_orbit_shuffle_pool", None)
        ):
            return
        # Как обычное «Обновить орбиту»: останавливаем трек и стартуем заново.
        self._refresh_wave()

    def _share_current_track(self) -> None:
        if self._mode == "album" and self._album_id > 0:
            current = self._current
            share_track = (
                current is not None
                and self._album_played_id > 0
                and int(current.id) == int(self._album_played_id)
            )
            if share_track:
                album_id = getattr(
                    (current.albums or [None])[0], "id", None
                )
                if album_id:
                    url = (
                        "https://music.yandex.ru/album/"
                        f"{int(album_id)}/track/{int(current.id)}"
                    )
                else:
                    url = (
                        "https://music.yandex.ru/track/"
                        f"{int(current.id)}"
                    )
                message = "Ссылка на трек скопирована"
            else:
                url = (
                    "https://music.yandex.ru/album/"
                    f"{int(self._album_id)}"
                )
                message = "Ссылка на альбом скопирована"
            QApplication.clipboard().setText(url)
            self._toast(message)
            return
        track = self._current or self._radio_display_track()
        if track is None:
            return
        album_id = None
        if track.albums:
            album_id = getattr(track.albums[0], "id", None)
        if album_id:
            url = (
                f"https://music.yandex.ru/album/{int(album_id)}"
                f"/track/{int(track.id)}"
            )
        else:
            url = f"https://music.yandex.ru/track/{int(track.id)}"
        QApplication.clipboard().setText(url)
        self._toast("Ссылка на трек скопирована")

    # -------------------------------------------------------------- playback

    def _radio_display_track(self) -> Track | None:
        if self._current is not None:
            return self._current
        if _is_background_playback_for(self):
            return None
        if self._wave_track is not None:
            return self._wave_track
        return self._wave_tracks[0] if self._wave_tracks else None

    def _play_from_page(self, track: Track, page: TrackPage) -> None:
        self._play_track(track, context="likes")

    # ------------------------------------------------------- repeat / timer

    def _repeat_mode_changed(self, mode: str) -> None:
        local_context = bool(
            getattr(self.radio_page, "_local_repeat", False)
            or getattr(self, "_mode", None) == "disk"
            or (
                getattr(self, "_mode", None) == "wave"
                and getattr(self, "_local_orbit_active", False)
            )
        )
        if local_context:
            self._disk_repeat_mode = (
                mode
                if mode in {"off", "track", "folder", "shuffle"}
                else "off"
            )
            self._disk_shuffle_queue = []
            self._disk_shuffle_index = -1
            self._disk_shuffle_signature = ()
            self._local_shuffle_queue = []
            self._local_shuffle_index = -1
            self._local_shuffle_signature = ()
            self._local_shuffle_history = []
            self._local_shuffle_forward = []
            self._toast(
                {
                    "off": "Повтор выключен",
                    "track": "Повтор трека включён",
                    "folder": "Повтор папки включён",
                    "shuffle": "Перемешивание папки включено",
                }[self._disk_repeat_mode]
            )
            persist = getattr(self, "_persist_repeat_modes", None)
            if callable(persist):
                persist()
            return
        mode_name = getattr(self, "_mode", None)
        orbit_linked = bool(
            getattr(self, "_orbit_link_source", None) == "likes"
            or getattr(self, "_orbit_shuffle_active", False)
            or getattr(self, "_orbit_shuffle_pool", None)
        )
        orbit_context = mode_name == "wave" or (
            mode_name == "likes"
            and (_stars_orbit_attached_for(self) or orbit_linked)
        )
        if orbit_context:
            offline = bool(getattr(self, "offline", False))
            was_shuffle = bool(
                getattr(self, "_offline_shuffle", False)
                if offline
                else getattr(self, "_orbit_shuffle_active", False)
            )
            linked_likes = bool(
                getattr(self, "_orbit_link_source", None) == "likes"
                or getattr(self, "_orbit_shuffle_active", False)
                or getattr(self, "_orbit_shuffle_pool", None)
                or getattr(self, "_restore_stars_orbit", False)
                or mode_name == "likes"
            )
            self._repeat = mode == "track"
            if linked_likes:
                self._likes_shuffle = False
                self._likes_repeat = mode == "track"
            if offline:
                self._offline_shuffle = mode == "shuffle"
                self._orbit_shuffle_active = False
                rebuild = getattr(self, "_rebuild_offline_queue", None)
                if callable(rebuild) and hasattr(self, "_offline_pool"):
                    rebuild()
            elif mode == "shuffle":
                pool = list(
                    getattr(self, "_orbit_shuffle_pool", None) or []
                )
                if pool:
                    current = (
                        getattr(self, "_current", None)
                        or getattr(self, "_audio_track", None)
                        or getattr(self, "_wave_track", None)
                    )
                    rebuild_orbit = getattr(
                        self, "_rebuild_orbit_shuffle_queue", None
                    )
                    if callable(rebuild_orbit):
                        rebuild_orbit(pool, current)
                    else:
                        queue = list(pool)
                        random.shuffle(queue)
                        self._orbit_shuffle_queue = queue
                        self._orbit_shuffle_index = 0
                        self._orbit_shuffle_active = True
                        self._wave_tracks = list(queue)
                    settings = getattr(self, "settings", None)
                    if settings is not None:
                        try:
                            settings.wave_mode = "shuffle"
                        except Exception:  # noqa: BLE001
                            pass
            else:
                active = bool(
                    getattr(self, "_orbit_shuffle_active", False)
                )
                self._orbit_shuffle_active = False
                if active:
                    pool = list(
                        getattr(self, "_orbit_shuffle_pool", None) or []
                    )
                    if pool:
                        self._wave_tracks = list(pool)
                        current = (
                            getattr(self, "_current", None)
                            or getattr(self, "_audio_track", None)
                            or getattr(self, "_wave_track", None)
                        )
                        if current is not None:
                            self._wave_track = current
                    self._orbit_shuffle_queue = []
                    self._orbit_shuffle_index = -1
                    settings = getattr(self, "settings", None)
                    if settings is not None:
                        try:
                            settings.wave_mode = "track"
                        except Exception:  # noqa: BLE001
                            pass
            settings = getattr(self, "settings", None)
            if settings is not None and not offline:
                has_stars_orbit = bool(
                    getattr(self, "_orbit_shuffle_pool", None)
                    or getattr(self, "_orbit_shuffle_active", False)
                    or getattr(settings, "stars_orbit_active", False)
                )
                if has_stars_orbit:
                    try:
                        settings.stars_orbit_active = True
                        settings.stars_orbit_mode = (
                            mode
                            if mode in {"off", "track", "shuffle"}
                            else "off"
                        )
                    except Exception:  # noqa: BLE001
                        pass
            if mode == "shuffle":
                self._toast("Перемешивание орбиты включено")
            elif was_shuffle:
                self._toast("Перемешивание орбиты выключено")
            elif self._repeat:
                self._toast("Повтор трека включён")
            else:
                self._toast("Повтор трека выключен")
            persist = getattr(self, "_persist_repeat_modes", None)
            if callable(persist):
                persist()
            return
        if mode_name == "search":
            self._echo_repeat = mode == "track"
            self._toast(
                "Повтор трека включён"
                if self._echo_repeat
                else "Повтор трека выключен"
            )
            persist = getattr(self, "_persist_repeat_modes", None)
            if callable(persist):
                persist()
            return
        if mode_name == "likes" or mode_name is None:
            self._likes_shuffle = mode == "shuffle"
            self._likes_repeat = mode == "track"
            if mode_name is None:
                self._repeat = False
            if self._likes_shuffle:
                self._likes_shuffle_pool = []
                self._likes_shuffle_queue = []
                self._likes_shuffle_index = -1
                self._toast("Перемешивание «Звёзд» включено")
            else:
                self._toast(
                    "Повтор трека включён"
                    if self._likes_repeat
                    else "Повтор трека выключен"
                )
            persist = getattr(self, "_persist_repeat_modes", None)
            if callable(persist):
                persist()
            return
        self._repeat = mode == "track"
        self._toast(
            "Повтор трека включён"
            if self._repeat
            else "Повтор трека выключен"
        )
        persist = getattr(self, "_persist_repeat_modes", None)
        if callable(persist):
            persist()

    def _on_track_finished(self) -> None:
        if _audio_context_visible_for(self):
            self._sync_visible_audio_track()
        if _shuffle_in_likes_view_for(self) and self._repeat:
            self._note_finished()
            self._play_track(
                self._current,
                context="wave",
                force=True,
                background=True,
            )
            return
        if _is_background_playback_for(self):
            self._background_next(automatic=True)
            return
        if self._current is None:
            return
        if self._timer_track_finished():
            return
        if self._play_context == "local":
            self._local_next(automatic=True)
            return
        if (
            self._play_context == "disk"
            and self._disk_repeat_mode != "off"
        ):
            self._disk_repeat_play()
            return
        context = self._play_context
        if context == "likes":
            repeat_current = bool(getattr(self, "_likes_repeat", False))
        elif context == "echo":
            repeat_current = bool(getattr(self, "_echo_repeat", False))
        else:
            repeat_current = bool(self._repeat)
        if repeat_current:
            self._note_finished()
            orbit_in_likes = _shuffle_in_likes_view_for(self)
            self._play_track(
                self._current,
                context="wave" if orbit_in_likes else context,
                force=True,
                background=orbit_in_likes,
            )
            return
        self._next_track(automatic=True)

    def _disk_folder_tracks(self, track) -> list:
        folder = getattr(track, "folder", None)
        if folder is None:
            return []
        return [
            item
            for item in self.disk_page.tracks
            if getattr(item, "folder", None) == folder
        ]

    def _album_repeat_tracks(self, track) -> list:
        """Треки того же альбома (исполнитель + название)."""
        albums = getattr(track, "albums", None) or []
        if not albums or not getattr(albums[0], "title", ""):
            return []
        title = str(albums[0].title).casefold()
        artists = getattr(track, "artists", None) or []
        artist = (
            str(artists[0].name).casefold() if artists else ""
        )
        result = []
        seen: set[int] = set()
        candidates = list(self.disk_page.tracks) + list(
            self._local_orbit_tracks
        )
        for item in candidates:
            item_albums = getattr(item, "albums", None) or []
            if (
                not item_albums
                or str(getattr(item_albums[0], "title", "")).casefold()
                != title
            ):
                continue
            item_artists = getattr(item, "artists", None) or []
            item_artist = (
                str(item_artists[0].name).casefold()
                if item_artists
                else ""
            )
            if artist and item_artist and item_artist != artist:
                continue
            key = int(item.id)
            if key in seen:
                continue
            seen.add(key)
            result.append(item)
        return result if len(result) > 1 else []

    def _repeat_pool_for_track(self, track) -> list:
        """Папка текущего трека, иначе альбом."""
        folder = getattr(track, "folder", None)
        folder_tracks: list = []
        if folder is not None:
            folder_tracks = [
                item
                for item in self.disk_page.tracks
                if getattr(item, "folder", None) == folder
            ]
            if not folder_tracks:
                folder_tracks = [
                    item
                    for item in self._local_orbit_tracks
                    if getattr(item, "folder", None) == folder
                ]
        if len(folder_tracks) > 1:
            return folder_tracks
        album_tracks = self._album_repeat_tracks(track)
        if album_tracks:
            return album_tracks
        return folder_tracks

    def _disk_shuffle_pool(self) -> list:
        pool = list(self.disk_page.playback_tracks)
        if not pool:
            pool = list(self.disk_page.tracks)
        return [
            track
            for track in pool
            if _local_track_file_exists(track)
        ] or pool

    def _advance_disk_shuffle(
        self, forward: bool = True, background: bool = False
    ) -> None:
        pool = self._disk_shuffle_pool()
        if not pool:
            return
        signature = tuple(_track_path_key(track) for track in pool)
        if (
            not self._disk_shuffle_queue
            or signature != self._disk_shuffle_signature
        ):
            queue = list(pool)
            random.shuffle(queue)
            self._disk_shuffle_queue = queue
            self._disk_shuffle_signature = signature
            self._disk_shuffle_index = -1
        queue = self._disk_shuffle_queue
        current = self._audio_track if background else self._current
        index = self._find_index(queue, current) if current else -1
        if forward:
            index = index + 1 if index >= 0 else 0
            if index >= len(queue):
                queue = list(pool)
                random.shuffle(queue)
                self._disk_shuffle_queue = queue
                index = 0
        else:
            index -= 1
            if index < 0:
                self.player.seek(0)
                return
        target = queue[index % len(queue)]
        if (
            current is not None
            and len(queue) > 1
            and int(target.id) == int(current.id)
        ):
            step = 1 if forward else -1
            index = (index + step) % len(queue)
            target = queue[index]
        self._disk_shuffle_index = index
        self.player.stop()
        self._play_disk_track(
            target, force=True, background=background
        )

    def _disk_repeat_target(self, track):
        mode = self._disk_repeat_mode
        if mode == "off":
            return None
        if mode == "track":
            return track
        if mode == "shuffle":
            # Перемешиваем то, что сейчас открыто: папку в папке,
            # всю библиотеку в «Обложке»/«Списке» и т.д.
            pool = list(self.disk_page.playback_tracks)
            if not pool:
                pool = list(self.disk_page.tracks)
            candidates = [
                item
                for item in pool
                if int(item.id) != int(track.id)
            ] or pool
            return random.choice(candidates) if candidates else track
        tracks = self._repeat_pool_for_track(track)
        if not tracks:
            return None
        index = self._find_index(tracks, track)
        if index < 0:
            return tracks[0]
        return tracks[(index + 1) % len(tracks)]

    def _disk_repeat_play(self) -> None:
        track = self._current
        if track is None:
            return
        if self._disk_repeat_mode == "shuffle":
            self._advance_disk_shuffle(True)
            return
        target = self._disk_repeat_target(track)
        if target is None:
            return
        self.player.stop()
        self._play_disk_track(target, force=True)

    def _timer_track_finished(self) -> bool:
        if not self._timer_active or self._timer_kind != "tracks":
            return False
        self._timer_tracks_left -= 1
        if self._timer_tracks_left > 0:
            self.radio_page.update_timer_status(self._timer_status_text())
            return False
        self._fire_timer()
        return True

    def _toggle_timer_panel(self) -> None:
        self._hide_toast()
        if self.radio_page.timer_panel.isVisible():
            self.radio_page.close_timer_panel()
            return
        text = self._timer_status_text() if self._timer_active else None
        self.radio_page.open_timer_panel(text)

    def _hide_toast(self) -> None:
        if self.toast is not None:
            self.toast.hide()

    def _hide_notifications(self) -> None:
        """Скрывает оба вида уведомлений при смене вкладки."""
        self._hide_top_toast()
        self._hide_toast()

    def _start_timer(self, kind: str, value: int, action: str) -> None:
        if value <= 0:
            return
        self._timer_kind = kind
        self._timer_action = action
        self._timer_active = True
        if kind == "time":
            self._timer_deadline = time.monotonic() + value * 60
            self._timer_tracks_left = 0
            self._timer_timer.start()
            if value >= 60:
                self._toast(
                    f"Таймер: {value // 60} ч {value % 60} мин"
                )
            else:
                self._toast(f"Таймер: {value} мин")
        else:
            self._timer_tracks_left = value
            self._timer_deadline = 0.0
            self._timer_timer.stop()
            self._toast(f"Таймер: через {value} треков")
        self.radio_page.set_timer_active(True)
        self.radio_page.close_timer_panel()

    def _cancel_timer(self, notify: bool = True) -> None:
        self._timer_active = False
        self._timer_tracks_left = 0
        self._timer_deadline = 0.0
        self._timer_timer.stop()
        self.radio_page.set_timer_active(False)
        self.radio_page.show_timer_idle()
        self.radio_page.close_timer_panel()
        if notify:
            self._toast("Таймер выключен")

    def _timer_status_text(self) -> str:
        if self._timer_kind == "tracks":
            return f"Осталось треков: {max(0, self._timer_tracks_left)}"
        left = max(
            0, int(round(self._timer_deadline - time.monotonic()))
        )
        minutes, seconds = divmod(left, 60)
        hours, minutes = divmod(minutes, 60)
        if hours:
            return f"Осталось: {hours}:{minutes:02d}:{seconds:02d}"
        return f"Осталось: {minutes}:{seconds:02d}"

    def _on_timer_tick(self) -> None:
        if not self._timer_active or self._timer_kind != "time":
            return
        if self._timer_deadline - time.monotonic() <= 0:
            self._fire_timer()
            return
        self.radio_page.update_timer_status(self._timer_status_text())

    def _fire_timer(self) -> None:
        action = self._timer_action
        self._timer_active = False
        self._timer_deadline = 0.0
        self._timer_tracks_left = 0
        self._timer_timer.stop()
        self.radio_page.set_timer_active(False)
        self.radio_page.close_timer_panel()
        if action == "pause":
            self.player.pause()
            self._toast("Таймер: пауза")
        elif action == "close":
            QTimer.singleShot(150, self.window().close)
        elif action == "sleep":
            QTimer.singleShot(300, _sleep_computer)
        elif action == "shutdown":
            QTimer.singleShot(300, _shutdown_computer)

    def _playback_source_for(
        self,
        track: Track,
        download: bool = False,
        context: str | None = None,
    ):
        """Выбирает источник: скачанный файл для «Звёзд» и офлайн-орбиты."""
        if download:
            return self.service.load_track
        context = context if context is not None else self._play_context
        if context == "likes" and int(track.id) in self._downloaded_ids:
            return self.service.downloaded_playback_source
        if self._orbit_shuffle_active:
            # Перемешанная орбита: скачанные треки играем с диска,
            # чтобы переключение было таким же быстрым, как в офлайне.
            return self.service.downloaded_playback_source
        if self.offline:
            return self.service.downloaded_playback_source
        return self.service.playback_source

    def _playback_start_at(self, track, start_at: int) -> int:  # noqa: ANN001
        return _playback_start_at_for(track, start_at)

    @staticmethod
    def _timeline_duration(track) -> int:  # noqa: ANN001
        return _timeline_duration_for(track)

    def _apply_seek_markers(self, track) -> None:  # noqa: ANN001
        _apply_seek_markers_for(self, track)

    def _maybe_finish_cue_segment(self, position: int) -> None:
        if self._cue_segment_done:
            return
        context = self._player_context
        if context not in {"disk", "local"}:
            return
        track = self._audio_track
        if track is None or not getattr(track, "is_cue_segment", False):
            return
        end = max(0, int(getattr(track, "cue_end_ms", 0) or 0))
        if end > 0 and int(position) >= end - 20:
            self._cue_segment_done = True
            QTimer.singleShot(0, self._on_track_finished)

    def _remember_disk_track_index(self, track=None) -> None:  # noqa: ANN001
        if track is None:
            track = self._disk_track or self._current
        if track is None:
            self._disk_track_index = -1
            return
        tracks = self.disk_page.playback_tracks
        self._disk_track_index = self._find_index(tracks, track)

    def _play_disk_track(
        self,
        track,
        start_at: int = 0,
        force: bool = False,
        background: bool = False,
    ) -> None:
        if track is None:
            return
        self._disk_track_restored = False
        self._disk_user_track = True
        broken = getattr(self, "_broken_paths", None)
        if broken is not None:
            broken.discard(_track_path_key(track))
        if not _track_source_available(track):
            self._toast(
                "Файл удалён или повреждён — обновите библиотеку «Проводника»"
            )
            QTimer.singleShot(
                0,
                lambda track=track, background=background: (
                    self._skip_broken_track(
                        track, background, context="disk"
                    )
                ),
            )
            return
        start_position = _playback_start_at_for(track, start_at)
        clear_lists = getattr(self, "_clear_inactive_playback_lists", None)
        if callable(clear_lists):
            clear_lists("disk")
        if background:
            self._disk_track = track
            self._disk_position = start_position
            self._disk_duration = _timeline_duration_for(track)
            self._cue_segment_done = False
            self._remember_disk_track_index(track)
            if self._loading_track_id is not None:
                self.service.cancel_load()
                self._cancel_load()
            self._audio_context = "disk"
            self._audio_track = track
            self._player_context = "disk"
            self._loading_track_id = None
            self._background_load = False
            stream_url = str(getattr(track, "stream_url", "") or "")
            self._switching = True
            if stream_url:
                self.player.play_url(stream_url, start_position)
            else:
                self.player.play_file(
                    Path(track.path), start_position
                )
            self._switching = False
            return
        if self._local_orbit_active and self._play_context == "local":
            # Не разрушаем локальную орбиту: запоминаем её трек и позицию,
            # чтобы при возврате в «Орбиту» продолжить последнюю сессию.
            self._park_local_orbit()
        self.radio_page.set_local_repeat_enabled(True)
        self.radio_page.set_disk_track_active(True)
        self.radio_page.set_repeat_mode(self._disk_repeat_mode)
        if (
            not force
            and start_at <= 0
            and self._play_context == "disk"
            and self._player_context == "disk"
            and self._current is not None
            and int(self._current.id) == int(track.id)
            and self.player.has_source
        ):
            self._disk_track = track
            self.player.toggle()
            return
        self._disk_track = track
        self._disk_position = start_position
        self._disk_duration = _timeline_duration_for(track)
        self._cue_segment_done = False
        if self._disk_duration > 0:
            self._disk_position = min(
                self._disk_position, self._disk_duration
            )
        if self._loading_track_id is not None or self.radio_page.is_loading:
            self.service.cancel_load()
            self._cancel_load()
        self._play_context = "disk"
        self._player_context = "disk"
        self._audio_context = "disk"
        self._audio_track = track
        self._background_load = False
        self._current = track
        self._remember_disk_track_index(track)
        self._loading_track_id = None
        self.player_title.setText(track_title(track))
        self.player_meta.setText(track_meta(track))
        self.player_cover.set_url(
            track_cover_url(track, "400x400"), "400x400"
        )
        # Сначала оформляем новый трек: set_track() сбрасывает шкалу,
        # поэтому запускать воспроизведение нужно после него, иначе
        # длительность и позиция от BASS будут затёрты нулями.
        self.radio_page.set_track(
            track,
            False,
            duration=self._disk_duration,
            position=self._disk_position,
            markers=_seek_markers_for(track),
        )
        self.radio_page.set_track_downloaded(False)
        _sync_player_bookmark_state_for(self, track)
        _apply_seek_markers_for(self, track)
        stream_url = str(getattr(track, "stream_url", "") or "")
        self._pending_bitrate_text = (
            "Интернет-радио"
            if stream_url
            else self._bitrate_text(Path(track.path), track)
        )
        self._pending_format_info = (
            ""
            if stream_url
            else self._format_info_text(Path(track.path), track)
        )
        self.radio_page.set_bitrate("")
        self.radio_page.set_format_info("")
        self.radio_page.set_speed_locked(bool(stream_url))
        if stream_url:
            apply_rate = getattr(self, "_apply_rate", None)
            if callable(apply_rate):
                apply_rate(1.0)
        else:
            apply_speed = getattr(self, "_apply_speed_for_context", None)
            if callable(apply_speed):
                apply_speed("disk")
        self.radio_page.set_duration(self._disk_duration)
        self.radio_page.set_position(self._disk_position)
        self._apply_position_ui(self._disk_duration, self._disk_position)
        self.disk_page.set_current(int(track.id))
        self.disk_page.set_play_state(True)
        self._switching = True
        if stream_url:
            self.player.play_url(stream_url, start_position)
        else:
            self.player.play_file(Path(track.path), start_position)
        self._switching = False

    def _play_current_folder_in_orbit(self, recursive: bool) -> None:
        folder = self.disk_page.current_folder()
        tracks = self.disk_page.folder_tracks_for_orbit(bool(recursive))
        if not tracks:
            self._toast("В этой папке нет треков")
            return
        self._local_orbit_folder = folder
        self._local_orbit_recursive = bool(recursive)
        self._start_local_orbit(tracks)

    def _shuffle_current_view_in_orbit(self) -> None:
        """Отправляет текущую папку/список/альбомы/исполнителей в орбиту."""
        page = self.disk_page
        top = page._nav_stack[-1] if page._nav_stack else None
        track_list = bool(
            page._view_mode in {"cover", "list"}
            or (
                top is not None
                and top[0]
                in {"folder_tracks", "group", "artist_albums", "search"}
            )
        )
        recursive = False
        if track_list:
            folder = None
            tracks = list(page.playback_tracks)
        elif page._view_mode == "folders":
            folder = page.current_folder()
            tracks = (
                page.orbit_tracks_for_folder(folder, False)
                if folder is not None
                else []
            )
            if not tracks and folder is not None:
                # В папке только подпапки — берём всё вложенное.
                tracks = page.orbit_tracks_for_folder(folder, True)
                recursive = True
        else:
            folder = None
            tracks = list(page.playback_tracks)
        tracks = [track for track in tracks if _track_source_available(track)]
        if not tracks:
            self._toast("В этом разделе нет треков")
            return
        self._local_orbit_folder = folder
        self._local_orbit_recursive = recursive
        self._disk_repeat_mode = "shuffle"
        self._disk_shuffle_queue = []
        self._disk_shuffle_index = -1
        self._disk_shuffle_signature = ()
        self.radio_page.set_repeat_mode("shuffle")
        persist = getattr(self, "_persist_repeat_modes", None)
        if callable(persist):
            persist()
        self._start_local_orbit(tracks, start_track=random.choice(tracks))
        word = _plural(len(tracks), "трек", "трека", "треков")
        self._toast(f"Перемешано в орбите · {len(tracks)} {word}")

    def _toggle_local_orbit_bookmark(self) -> None:
        track = self._local_track or self._current
        if track is None or not self._local_orbit_active:
            return
        checked = self.disk_page.toggle_track_bookmark(track)
        self.radio_page.set_local_bookmarked(checked)

    def _toggle_player_bookmark(self) -> None:
        context = getattr(self, "_play_context", None)
        if context == "local":
            self._toggle_local_orbit_bookmark()
            return
        if context == "disk" or getattr(
            self.radio_page, "_disk_mode", False
        ):
            track = self._current or self._disk_track
            if track is None:
                return
            checked = self.disk_page.toggle_track_bookmark(track)
            self.radio_page.set_local_bookmarked(checked)
            _sync_player_bookmark_state_for(self, track)
            return
        if self.offline:
            track = self._current or self._likes_track
            if track is None:
                return
            try:
                track_id = int(track.id)
            except (TypeError, ValueError):
                return
            bookmarked = (
                track_id in _visible_star_track_bookmark_ids_for(self)
            )
            self._set_bookmark("tracks", track_id, not bookmarked)
            _sync_player_bookmark_state_for(self, track)

    def _start_local_orbit(
        self,
        tracks,  # noqa: ANN001
        start_track=None,  # noqa: ANN001
        paused: bool = False,
        start_at: int = 0,
    ) -> None:
        tracks = list(tracks)
        self._broken_paths.clear()
        self._local_shuffle_queue = []
        self._local_shuffle_index = -1
        self._local_shuffle_signature = ()
        self._local_shuffle_history = []
        self._local_shuffle_forward = []
        self._clear_orbit_shuffle_session()
        current = self._current
        resume = bool(
            not paused
            and start_track is None
            and self.player.has_source
            and current is not None
            and any(
                int(item.id) == int(current.id) for item in tracks
            )
            and (
                (
                    self._play_context == "disk"
                    and self._player_context == "disk"
                )
                or (
                    self._local_orbit_active
                    and self._player_context == "local"
                )
            )
        )
        if start_track is None:
            start_track = current if resume else tracks[0]
        position = (
            int(self.player.position)
            if resume
            else max(0, int(start_at))
        )
        self._local_orbit_tracks = tracks
        self._local_orbit_index = self._find_index(tracks, start_track)
        if self._local_orbit_index < 0:
            self._local_orbit_index = 0
        self._local_orbit_active = True
        self._orbit_link_source = "disk"
        speeds = getattr(self, "_speed_by_tab", None)
        if speeds is not None:
            speeds["wave"] = speeds.get("disk", 1.0)
        self.disk_page.set_play_state(False)
        if self._mode != "wave":
            self.switch_mode("wave", preserve=resume)
        self.radio_page.set_local_orbit(True)
        self.radio_page.set_ambient_enabled(True)
        self.radio_page.set_local_repeat_enabled(True)
        self.radio_page.set_repeat_mode(self._disk_repeat_mode)
        self._play_local_orbit_track(
            start_track,
            start_at=position,
            force=True,
            resume=resume,
            paused=paused,
        )

    def _play_local_orbit_track(
        self,
        track,
        start_at: int = 0,
        force: bool = False,
        resume: bool = False,
        paused: bool = False,
    ) -> None:  # noqa: ANN001
        if track is None:
            return
        if self._loading_track_id is not None or self.radio_page.is_loading:
            self.service.cancel_load()
            self._cancel_load()
        self._local_orbit_active = True
        broken = getattr(self, "_broken_paths", None)
        if broken is not None:
            broken.discard(_track_path_key(track))
        self._local_track = track
        self._local_position = _playback_start_at_for(track, start_at)
        self._local_duration = _timeline_duration_for(track)
        self._cue_segment_done = False
        if self._local_duration > 0:
            self._local_position = min(
                self._local_position, self._local_duration
            )
        self._local_orbit_index = self._find_index(
            self._local_orbit_tracks, track
        )
        if not paused and not _track_source_available(track):
            self._toast(
                "Файл удалён или повреждён — обновите библиотеку «Проводника»"
            )
            QTimer.singleShot(
                0,
                lambda track=track: self._skip_broken_track(
                    track, False, context="local"
                ),
            )
            return
        clear_lists = getattr(self, "_clear_inactive_playback_lists", None)
        if callable(clear_lists):
            clear_lists("local")
        self._play_context = "local"
        self._audio_context = "local"
        self._audio_track = track
        self._player_context = "local"
        self._current = track
        self.radio_page.set_local_orbit(True)
        self.radio_page.set_local_repeat_enabled(True)
        self.radio_page.set_repeat_mode(self._disk_repeat_mode)
        self.radio_page.set_loading(False)
        self.radio_page.release_loading()
        self.radio_page.set_track(
            track,
            False,
            duration=self._local_duration,
            position=self._local_position,
            markers=_seek_markers_for(track),
        )
        self.radio_page.set_track_downloaded(False)
        _apply_seek_markers_for(self, track)
        self.radio_page.set_local_bookmarked(
            self.disk_page.track_bookmarked(track)
        )
        stream_url = str(getattr(track, "stream_url", "") or "")
        keep_info = (
            resume and self.player.has_source and self.player.is_playing
        )
        if not keep_info:
            self._pending_bitrate_text = (
                "Интернет-радио"
                if stream_url
                else self._bitrate_text(Path(track.path), track)
            )
            self._pending_format_info = (
                ""
                if stream_url
                else self._format_info_text(Path(track.path), track)
            )
            self.radio_page.set_bitrate("")
            self.radio_page.set_format_info("")
        else:
            # Возврат из «Проводника»: set_disk_mode(False) уже очистил
            # строку формата, а трек не перезапускается, поэтому сигнала
            # о старте воспроизведения не будет — возвращаем её сами.
            self.radio_page.set_format_info(
                ""
                if stream_url
                else self._format_info_text(Path(track.path), track)
            )
        self.radio_page.set_speed_locked(bool(stream_url))
        if stream_url:
            apply_rate = getattr(self, "_apply_rate", None)
            if callable(apply_rate):
                apply_rate(1.0)
        else:
            apply_speed = getattr(self, "_apply_speed_for_context", None)
            if callable(apply_speed):
                apply_speed("local")
        self.radio_page.set_duration(self._local_duration)
        self.radio_page.set_position(self._local_position)
        self._apply_position_ui(
            self._local_duration, self._local_position
        )
        if paused:
            self.player.stop()
            self._player_context = None
            self.radio_page.set_playing(False)
            self.play_button.set_mode("play")
            self._flush_track_info()
        else:
            if not resume or not self.player.has_source:
                self._switching = True
                if stream_url:
                    self.player.play_url(stream_url, self._local_position)
                else:
                    self.player.play_file(
                        Path(track.path), self._local_position
                    )
                self._switching = False
            playing = bool(self.player.is_playing)
            self.radio_page.set_playing(playing)
            self.play_button.set_mode("pause" if playing else "play")
        sync_disk = getattr(self, "_sync_local_orbit_disk_ui", None)
        if sync_disk is not None:
            sync_disk(track, bool(self.player.is_playing))

    def _local_shuffle_pool(self) -> list:
        pool = list(self._local_orbit_tracks)
        existing = [
            track for track in pool if _local_track_file_exists(track)
        ]
        return existing or pool

    def _advance_local_shuffle(
        self, forward: bool = True, background: bool = False
    ) -> None:
        pool = self._local_shuffle_pool()
        if not pool:
            return
        signature = tuple(_track_path_key(track) for track in pool)
        if (
            not self._local_shuffle_queue
            or signature != self._local_shuffle_signature
        ):
            queue = list(pool)
            random.shuffle(queue)
            self._local_shuffle_queue = queue
            self._local_shuffle_signature = signature
            self._local_shuffle_index = -1
            self._local_shuffle_history = []
            self._local_shuffle_forward = []
        queue = self._local_shuffle_queue
        history = getattr(self, "_local_shuffle_history", None)
        if history is None:
            history = []
            self._local_shuffle_history = history
        forward_stack = getattr(self, "_local_shuffle_forward", None)
        if forward_stack is None:
            forward_stack = []
            self._local_shuffle_forward = forward_stack
        current = (
            self._audio_track
            if background
            else (self._current or self._local_track)
        )
        target = None
        index = -1

        def same_as_current(candidate) -> bool:  # noqa: ANN001
            return bool(
                current is not None
                and candidate is not None
                and _same_local_track(current, candidate)
            )

        orbit_tracks = getattr(self, "_local_orbit_tracks", None) or ()
        if forward:
            if forward_stack:
                target = _resolve_local_shuffle_history(
                    pool, forward_stack.pop(), orbit_tracks
                )
                if target is not None:
                    index = self._find_index(queue, target)
            if target is None:
                index = (
                    self._find_index(queue, current)
                    if current is not None
                    else -1
                )
                index = index + 1 if index >= 0 else 0
                if index >= len(queue):
                    queue = list(pool)
                    random.shuffle(queue)
                    self._local_shuffle_queue = queue
                    index = 0
                target = queue[index % len(queue)]
                if (
                    current is not None
                    and len(queue) > 1
                    and _same_local_track(target, current)
                ):
                    index = (index + 1) % len(queue)
                    target = queue[index]
            if target is not None and not same_as_current(target):
                _push_local_shuffle_history(history, current)
        elif history:
            target = _resolve_local_shuffle_history(
                pool, history.pop(), orbit_tracks
            )
            if target is not None:
                if not same_as_current(target):
                    _push_local_shuffle_history(
                        forward_stack, current
                    )
                index = self._find_index(queue, target)
        if target is None:
            index = (
                self._find_index(queue, current)
                if current is not None
                else -1
            )
            index -= 1
            if index < 0:
                self.player.seek(0)
                return
            target = queue[index % len(queue)]
            if (
                current is not None
                and len(queue) > 1
                and _same_local_track(target, current)
            ):
                index = (index - 1) % len(queue)
                target = queue[index]
            if not same_as_current(target):
                _push_local_shuffle_history(forward_stack, current)
        self._local_shuffle_index = index
        self.player.stop()
        if background:
            self._play_local_orbit_background(target)
        else:
            self._play_local_orbit_track(target, force=True)

    def _local_orbit_owns_audio(self) -> bool:
        """Сейчас звучит именно локальная орбита (в т.ч. показанная на диске)."""
        return bool(
            self._local_orbit_active
            and self.player.has_source
            and (
                self._player_context == "local"
                or (
                    self._play_context == "local"
                    and self._audio_context == "local"
                )
            )
        )

    def _local_next(
        self, automatic: bool = False, background: bool = False
    ) -> None:
        tracks = self._local_orbit_tracks
        if not tracks:
            return
        current = (
            self._audio_track
            if background
            else (self._current or self._local_track)
        )
        if current is None:
            if background:
                self._play_local_orbit_background(tracks[0])
            else:
                self._play_local_orbit_track(tracks[0], force=True)
            return
        index = self._find_index(tracks, current)
        if index < 0:
            index = self._local_orbit_index
        mode = self._disk_repeat_mode
        if automatic and mode == "track":
            if background:
                self._play_local_orbit_background(current)
            else:
                self._play_local_orbit_track(current, force=True)
            return
        if mode == "shuffle":
            self._advance_local_shuffle(True, background=background)
            return
        if mode == "folder":
            pool = self._repeat_pool_for_track(current) or tracks
            pool_index = self._find_index(pool, current)
            if pool_index < 0:
                pool_index = 0
            target = pool[(pool_index + 1) % len(pool)]
        elif index < len(tracks) - 1:
            target = tracks[index + 1]
        else:
            self.player.stop()
            if background:
                self._player_context = None
            else:
                self.radio_page.set_playing(False)
                self.play_button.set_mode("play")
            return
        self.player.stop()
        if background:
            self._play_local_orbit_background(target)
        else:
            self._play_local_orbit_track(target, force=True)

    def _local_prev(self, background: bool = False) -> None:
        tracks = self._local_orbit_tracks
        if not tracks:
            return
        if self._disk_repeat_mode == "shuffle":
            self._advance_local_shuffle(False, background=background)
            return
        current = (
            self._audio_track
            if background
            else (self._current or self._local_track)
        )
        if current is None:
            return
        index = self._find_index(tracks, current)
        if self._disk_repeat_mode == "folder":
            pool = self._repeat_pool_for_track(current) or tracks
            pool_index = self._find_index(pool, current)
            if pool_index < 0:
                pool_index = 0
            target = pool[(pool_index - 1) % len(pool)]
        elif index > 0:
            target = tracks[index - 1]
        else:
            self.player.seek(0)
            return
        self.player.stop()
        if background:
            self._play_local_orbit_background(target)
        else:
            self._play_local_orbit_track(target, force=True)

    def _play_local_orbit_background(
        self, track, start_at: int = 0
    ) -> None:  # noqa: ANN001
        if track is None:
            return
        if not _track_source_available(track):
            self._toast(
                "Файл удалён или повреждён — обновите библиотеку «Проводника»"
            )
            QTimer.singleShot(
                0,
                lambda track=track: self._skip_broken_track(
                    track, True, context="local"
                ),
            )
            return
        clear_lists = getattr(self, "_clear_inactive_playback_lists", None)
        if callable(clear_lists):
            clear_lists("local")
        self._local_orbit_active = True
        self._local_track = track
        self._local_position = _playback_start_at_for(track, start_at)
        self._local_duration = _timeline_duration_for(track)
        self._cue_segment_done = False
        self._local_orbit_index = self._find_index(
            self._local_orbit_tracks, track
        )
        self._audio_context = "local"
        self._audio_track = track
        self._player_context = "local"
        self._loading_track_id = None
        self._background_load = False
        stream_url = str(getattr(track, "stream_url", "") or "")
        self._switching = True
        if stream_url:
            self.player.play_url(stream_url, self._local_position)
        else:
            self.player.play_file(
                Path(track.path), self._local_position
            )
        self._switching = False

    def _stop_local_orbit(self) -> None:
        if not self._local_orbit_active and self._play_context != "local":
            return
        if self._player_context == "local":
            self.player.stop()
            self._player_context = None
        self._local_orbit_active = False
        if getattr(self, "_orbit_link_source", None) == "disk":
            self._orbit_link_source = None
        self._local_orbit_folder = None
        self._local_orbit_recursive = False
        self._local_track = None
        self._local_position = 0
        self._local_duration = 0
        self._local_orbit_tracks = []
        self._local_orbit_index = -1
        self._local_shuffle_queue = []
        self._local_shuffle_index = -1
        self._local_shuffle_signature = ()
        self._local_shuffle_history = []
        self._local_shuffle_forward = []
        # «Перемешать в орбите» включает shuffle и для «Проводника».
        # После открепления орбиты он не должен оставаться включённым.
        self._disk_repeat_mode = "off"
        self._disk_shuffle_queue = []
        self._disk_shuffle_index = -1
        self._disk_shuffle_signature = ()
        self._clear_saved_local_orbit()
        persist = getattr(self, "_persist_repeat_modes", None)
        if callable(persist):
            persist()
        if self._play_context == "local":
            self._play_context = None
        self.radio_page.set_local_orbit(False)
        self.radio_page.set_local_repeat_enabled(False)
        self.radio_page.set_repeat_mode(
            "track" if self._repeat else "off"
        )
        self.radio_page.set_speed_locked(False)
        if self.radio_page._guest_mode and self._guest_orbit_tracks:
            self.radio_page.set_orbit_available(True)
            self.radio_page.set_orbit_caption("Орбита - Проводник")

    def _park_local_orbit(self) -> None:
        """Останавливает орбиту и возвращает плеер «Проводника».

        Сама сессия орбиты сохраняется: трек, очередь и позиция остаются,
        чтобы при возврате в «Орбиту» можно было продолжить с того же места.
        """
        if self._player_context == "local" and self.player.has_source:
            self._local_position = max(0, int(self.player.position))
            duration = int(self.player.duration or 0)
            if duration > 0:
                self._local_duration = duration
            self.player.stop()
            self._player_context = None
        # Фокус «Проводника» остаётся на последнем локальном треке,
        # который запускал пользователь, а не на треке из «Орбиты».
        self.disk_page.set_play_state(False)
        self.radio_page.set_local_orbit(False, keep_caption=True)
        self.radio_page.set_local_repeat_enabled(True)
        self.radio_page.set_repeat_mode(self._disk_repeat_mode)
        if self.radio_page._guest_mode and self._guest_orbit_tracks:
            self.radio_page.set_orbit_available(True)
            self.radio_page.set_orbit_caption("Орбита - Проводник")

    def _restore_local_orbit_ui(self) -> None:
        """Возвращает плеер локальной орбиты без перезапуска трека."""
        track = self._local_track or self._current
        if track is None:
            return
        audio_track = getattr(self, "_audio_track", None)
        queue = list(getattr(self, "_local_orbit_tracks", None) or ())
        orbit_audio = next(
            (
                item
                for item in queue
                if audio_track is not None
                and _same_local_track(item, audio_track)
            ),
            None,
        )
        if (
            getattr(self, "_local_orbit_active", False)
            and self._player_context == "disk"
            and getattr(self.player, "has_source", False)
            and audio_track is not None
            and orbit_audio is not None
        ):
            # В «Проводнике» звучит именно трек из закреплённой орбиты:
            # забираем уже играющий источник, не запуская его заново.
            # Чужой трек «Проводника» сюда подставлять нельзя, иначе
            # плеер орбиты начнёт управлять не тем файлом.
            track = orbit_audio
            self._local_track = track
            self._audio_track = track
            self._audio_context = "local"
            self._player_context = "local"
            self._current = track
            if queue:
                self._local_orbit_index = self._find_index(queue, track)
        if self._player_context == "local" and self.player.has_source:
            self._local_position = max(0, int(self.player.position))
            duration = int(self.player.duration or 0)
            if duration > 0:
                self._local_duration = duration
        self._local_duration = max(
            self._local_duration, _timeline_duration_for(track)
        ) if getattr(track, "is_cue_segment", False) else (
            self._local_duration or _timeline_duration_for(track)
        )
        self._play_context = "local"
        self._current = track
        self.radio_page.set_local_orbit(True)
        self.radio_page.set_local_repeat_enabled(True)
        self.radio_page.set_repeat_mode(self._disk_repeat_mode)
        self.radio_page.set_track(
            track,
            False,
            duration=self._local_duration,
            position=self._local_position,
            markers=_seek_markers_for(track),
        )
        _apply_seek_markers_for(self, track)
        self.radio_page.set_local_bookmarked(
            self.disk_page.track_bookmarked(track)
        )
        stream_url = str(getattr(track, "stream_url", "") or "")
        self._pending_bitrate_text = (
            "Интернет-радио"
            if stream_url
            else self._bitrate_text(Path(track.path), track)
        )
        self._pending_format_info = (
            ""
            if stream_url
            else self._format_info_text(Path(track.path), track)
        )
        self.radio_page.set_bitrate("")
        self.radio_page.set_format_info("")
        self.radio_page.set_speed_locked(bool(stream_url))
        if stream_url:
            apply_rate = getattr(self, "_apply_rate", None)
            if callable(apply_rate):
                apply_rate(1.0)
        else:
            apply_speed = getattr(self, "_apply_speed_for_context", None)
            if callable(apply_speed):
                apply_speed("local")
        playing = (
            self._player_context == "local" and self.player.is_playing
        )
        self.radio_page.set_duration(self._local_duration)
        self.radio_page.set_position(self._local_position)
        self.radio_page.set_playing(playing)
        if playing:
            self._flush_track_info()
        self._apply_position_ui(
            self._local_duration, self._local_position
        )
        self.disk_page.set_play_state(False)

    def _play_track(
        self,
        track: Track,
        context: str | None = None,
        force: bool = False,
        start_at: int = 0,
        recover: bool = False,
        background: bool = False,
    ) -> None:
        if context == "disk" or getattr(track, "is_disk", False):
            self._play_disk_track(
                track,
                start_at=start_at,
                force=force,
                background=background,
            )
            return
        if self._local_orbit_active and not background:
            # Запуск другого трека не снимает закреплённый «Проводник»:
            # сессия орбиты ждёт возврата, пока её не закроют крестиком.
            self._park_local_orbit()
        if not recover:
            self._recovering = 0
        target = context
        if target is None:
            target = (
                self._audio_context if background else self._play_context
            )
        if target is None:
            target = self._play_context
        apply_speed = getattr(self, "_apply_speed_for_context", None)
        if callable(apply_speed):
            apply_speed(target)
        clear_lists = getattr(self, "_clear_inactive_playback_lists", None)
        if callable(clear_lists):
            clear_lists(target)
        if not background:
            self.radio_page.set_speed_locked(False)
            self.radio_page.set_local_repeat_enabled(False)
            set_shuffle_cycle = getattr(
                self.radio_page, "set_orbit_shuffle_enabled", None
            )
            if callable(set_shuffle_cycle):
                set_shuffle_cycle(self._orbit_shuffle_cycle_active())
            if target == "likes":
                if getattr(self, "_orbit_link_source", None) == "likes" or (
                    getattr(self, "_orbit_shuffle_active", False)
                    or getattr(self, "_orbit_shuffle_pool", None)
                ):
                    repeat_mode = self._orbit_repeat_mode()
                elif getattr(self, "_likes_shuffle", False):
                    repeat_mode = "shuffle"
                elif getattr(self, "_likes_repeat", False):
                    repeat_mode = "track"
                else:
                    repeat_mode = "off"
            elif target == "wave":
                repeat_mode = self._orbit_repeat_mode()
            elif target == "echo":
                repeat_mode = (
                    "track"
                    if getattr(self, "_echo_repeat", False)
                    else "off"
                )
            elif self._repeat:
                repeat_mode = "track"
            else:
                repeat_mode = "off"
            self.radio_page.set_repeat_mode(repeat_mode)
        if background:
            self._audio_context = target
            self._audio_track = track
            self._background_load = True
        else:
            if context is not None:
                self._play_context = context
            self._audio_context = self._play_context
            self._audio_track = track
            self._background_load = False
        if target == "album":
            self._album_played_id = int(track.id)
        if (
            not background
            and not force
            and self._current is not None
            and int(self._current.id) == int(track.id)
            and self.player.has_source
            and self._player_context == self._play_context
        ):
            self.player.toggle()
            return

        # Новый трек не должен подхватывать раскрутку от перемотки старого.
        reset_spin_boost()
        self._switching = True
        self._restore_generation += 1
        if not background:
            self._clear_track_info()
        self.service.begin_load(int(track.id))
        self.player.stop()
        if target == "wave":
            self._wave_track = track
            self._wave_position = max(0, int(start_at))
            self._wave_duration = 0
        elif target == "likes":
            self._likes_track = track
            self._likes_position = max(0, int(start_at))
            self._likes_duration = 0
        elif target == "echo":
            self._echo_track = track
            self._echo_position = max(0, int(start_at))
            self._echo_duration = 0
        self._pending_seek = max(0, int(start_at))

        self._play_token += 1
        token = self._play_token
        if not background:
            self._current = track
            self._sync_likes_playback_active()
            self._sync_album_playback_active()
            if target == "echo":
                self.radio_page.set_echo_playback(int(track.id), False)
        self._loading_track_id = int(track.id)
        if not background:
            if target == "likes":
                self.likes_page.list.set_loading(int(track.id), True)
            if target == "echo" and self._echo_active_list is not None:
                self._echo_active_list.set_loading(int(track.id), True)
            self.radio_page.set_loading(True, orbit=target == "wave")
            self.play_button.set_mode("loading")
            self.seek.setEnabled(False)
            self.download_button.setEnabled(False)
        self._load_watchdog.start(45000)

        download = self._download_next
        self._download_next = False
        self._last_progress = -1
        self._last_progress_at = time.monotonic()
        source = self._playback_source_for(track, download, target)
        run_task(
            source,
            track,
            self.settings.stream_quality,
            on_done=lambda result, dl=download: self._on_stream_ready(
                token,
                track,
                ("file", result[0], "", 0) if dl else result,
            ),
            on_error=lambda message: self._on_stream_error(token, message),
            on_progress=self._on_load_progress,
            with_progress=True,
        )

    def _set_track_ui(self, track: Track, cover: QPixmap | None = None) -> None:
        self.player_title.setText(track_title(track))
        self.player_meta.setText(track_meta(track))
        try:
            self.player_cover.set_url(
                track_cover_url(track, "400x400"), "400x400"
            )
        except Exception:
            self.player_cover.set_url("")
        track_id = int(track.id)
        context = self._play_context
        # У каждой вкладки свой плеер: не отмечаем трек выбранным/играющим
        # в списках других вкладок.
        if context == "likes":
            self.likes_page.list.set_playing(track_id)
            self.likes_page.list.set_loading(track_id, False)
        if context in {"album", "albums"}:
            self.album_page.list.set_playing(track_id)
            self.album_page.list.set_loading(track_id, False)
        if context == "echo":
            self.radio_page.echo_tracks.set_playing(track_id)
            self.radio_page.echo_tracks.set_loading(track_id, False)
            self.radio_page.echo_playlist_tracks.set_playing(track_id)
            self.radio_page.echo_playlist_tiles.set_playing(track_id)
            self.radio_page.echo_playlist_tracks.set_loading(
                track_id, False
            )
        if context == "echo":
            self.radio_page.center_echo_track(track_id)
        self.radio_page.set_track(
            track, self._is_liked(track_id), cover
        )
        _apply_seek_markers_for(self, None)
        self.radio_page.set_track_downloaded(
            int(track.id) in self._downloaded_ids
        )
        _sync_player_bookmark_state_for(self, track)

    def _clear_track_info(self) -> None:
        """Убирает старый битрейт и формат до начала нового воспроизведения."""
        self._pending_bitrate_text = ""
        self._pending_format_info = ""
        self.radio_page.set_bitrate("")
        self.radio_page.set_format_info("")

    def _flush_track_info(self) -> None:
        if self._pending_format_info:
            self.radio_page.set_format_info(self._pending_format_info)
        elif self._pending_bitrate_text:
            self.radio_page.set_bitrate(self._pending_bitrate_text)
        self._pending_bitrate_text = ""
        self._pending_format_info = ""

    def _prepare_track_info(self, track: Track) -> None:
        """Готовит битрейт для показа после старта воспроизведения."""
        stream_url = str(getattr(track, "stream_url", "") or "")
        if stream_url:
            text = "Интернет-радио"
        else:
            path = self._track_audio_path(track)
            text = (
                self._bitrate_text(path, track) if path is not None else ""
            )
        self._pending_bitrate_text = text
        self._pending_format_info = ""
        self.radio_page.set_bitrate("")
        self.radio_page.set_format_info("")

    def _track_audio_path(self, track: Track) -> Path | None:
        """Файл текущего трека: уже загруженный или из кэша качества."""
        try:
            track_id = int(track.id)
        except (TypeError, ValueError):
            track_id = 0
        if (
            track_id > 0
            and track_id == self._loaded_track_id
            and self._loaded_audio_path is not None
        ):
            path = self._loaded_audio_path
            try:
                if path.is_file() and path.stat().st_size > 4096:
                    return path
            except OSError:
                pass
        if getattr(track, "is_disk", False):
            raw = getattr(track, "path", None)
            return Path(raw) if raw else None
        return self._cached_audio(track)

    def _ensure_current_track_info(self) -> None:
        """Возвращает битрейт, если воспроизведение возобновили без загрузки.

        Обычный путь — _on_stream_ready и _flush_track_info. Но после
        переключения вкладок плеер может продолжить уже загруженный трек
        (toggle), и тогда сигнала о новом потоке нет.
        """
        if self._play_context in {"disk", "local"}:
            return
        if self.radio_page.has_track_info:
            return
        track = self._current
        if track is None:
            return
        try:
            track_id = int(track.id)
        except (TypeError, ValueError):
            return
        # Плеер всё ещё может держать другой трек (переход между
        # разделами) — тогда битрейт брать неоткуда.
        if (
            track_id != self._loaded_track_id
            or self._loaded_audio_path is None
        ):
            return
        self._prepare_track_info(track)
        self._flush_track_info()

    def _update_bitrate(self, track: Track, path: Path | None = None) -> None:
        if path is None:
            path = self._cached_audio(track)
        text = self._bitrate_text(path, track) if path is not None else ""
        if self.player.is_playing:
            self.radio_page.set_bitrate(text)
            return
        self._pending_bitrate_text = text
        self.radio_page.set_bitrate("")

    def _cached_audio(self, track: Track) -> Path | None:
        current = self.settings.stream_quality
        qualities = [current] + [
            quality
            for quality in ("hi-res", "mid", "low")
            if quality != current
        ]
        for quality in qualities:
            for suffix in (".flac", ".mp3"):
                path = TRACK_CACHE_DIR / f"{int(track.id)}_{quality}{suffix}"
                try:
                    if path.exists() and path.stat().st_size > 4096:
                        return path
                except OSError:
                    continue
        return None

    @staticmethod
    def _bitrate_kbps(path: Path, track: Track) -> int:
        info = None
        try:
            from mutagen import File as MutagenFile

            info = getattr(MutagenFile(str(path)), "info", None)
        except Exception:  # noqa: BLE001
            info = None
        if path.suffix.lower() in {".m4a", ".alac"}:
            payload = MainPage._mp4_audio_bytes(path)
            duration = float(getattr(info, "length", 0) or 0)
            if duration <= 0:
                duration = (
                    int(getattr(track, "duration_ms", 0) or 0) / 1000.0
                )
            if payload > 0 and duration > 0:
                # Windows показывает средний битрейт только по данным
                # mdat и округляет длительность до секунд.
                seconds = max(1, int(duration + 0.5))
                return int(payload * 8 / seconds / 1000)
        bitrate = int(getattr(info, "bitrate", 0) or 0)
        if bitrate > 0:
            suffix = path.suffix.lower()
            if suffix in {".wav", ".wave", ".aif", ".aiff"}:
                # PCM-битрейт Windows показывает без округления вверх.
                return int(bitrate / 1000)
            if suffix in {".mp1", ".mp2", ".mp3"}:
                mode = getattr(info, "bitrate_mode", None)
                mode_name = (
                    getattr(mode, "name", "") or str(mode)
                ).upper()
                if "VBR" in mode_name:
                    # Для VBR Windows показывает среднее с отбрасыванием.
                    return int(bitrate / 1000)
            return int(round(bitrate / 1000))
        try:
            size = path.stat().st_size
        except OSError:
            return 0
        duration = int(
            getattr(track, "duration_ms", 0)
            or getattr(track, "duration", 0)
            or 0
        )
        if duration <= 0 or size <= 0:
            return 0
        return int(round(size * 8 / duration))

    @staticmethod
    def _mp4_audio_bytes(path: Path) -> int:
        """Размер звуковых данных mdat без тегов, обложки и контейнера."""
        total = 0
        try:
            size = path.stat().st_size
            with path.open("rb") as handle:
                offset = 0
                while offset + 8 <= size:
                    handle.seek(offset)
                    head = handle.read(16)
                    if len(head) < 8:
                        break
                    box = int.from_bytes(head[:4], "big")
                    kind = head[4:8]
                    header = 8
                    if box == 1:
                        if len(head) < 16:
                            break
                        box = int.from_bytes(head[8:16], "big")
                        header = 16
                    elif box == 0:
                        box = size - offset
                    if box < header:
                        break
                    if kind == b"mdat":
                        total += box - header
                    offset += box
        except OSError:
            return 0
        return total

    @classmethod
    def _bitrate_text(cls, path: Path, track: Track) -> str:
        kbps = cls._bitrate_kbps(path, track)
        if kbps <= 0:
            return ""
        if path.suffix.lower() == ".flac":
            return f"FLAC · {kbps} кбит/с"
        return f"{kbps} кбит/с"

    @classmethod
    def _format_info_text(cls, path: Path, track: Track) -> str:
        """Кодек, частота дискретизации и битрейт локального файла."""
        codec = ""
        sample_rate = 0
        try:
            from mutagen import File as MutagenFile

            audio = MutagenFile(str(path))
            codec = cls._codec_name(audio, path)
            info = getattr(audio, "info", None)
            sample_rate = int(getattr(info, "sample_rate", 0) or 0)
        except Exception:  # noqa: BLE001
            pass
        if not codec:
            codec = path.suffix.lstrip(".").upper()
        kbps = cls._bitrate_kbps(path, track)
        parts = [
            part
            for part in (
                codec,
                cls._sample_rate_text(sample_rate),
                f"{kbps} кбит/с" if kbps > 0 else "",
            )
            if part
        ]
        return " · ".join(parts)

    @staticmethod
    def _codec_name(audio, path: Path) -> str:  # noqa: ANN001
        name = type(audio).__name__.lower() if audio is not None else ""
        codec = {
            "mp1": "MP1",
            "mp2": "MP2",
            "mp3": "MP3",
            "flac": "FLAC",
            "wave": "WAV",
            "aiff": "AIFF",
            "oggvorbis": "OGG Vorbis",
            "oggopus": "Opus",
            "oggtheora": "OGG",
            "aac": "AAC",
            "asf": "WMA",
            "monkeysaudio": "APE",
            "wavpack": "WavPack",
            "trueaudio": "TTA",
            "dsf": "DSD",
            "dsdiff": "DSD",
        }.get(name, "")
        if name == "mp4":
            info = getattr(audio, "info", None)
            code = str(getattr(info, "codec", "") or "").lower()
            description = str(
                getattr(info, "codec_description", "") or ""
            ).upper()
            if code == "alac" or "ALAC" in description:
                codec = "ALAC"
            elif description.startswith("AAC"):
                codec = "AAC"
        if codec:
            return codec
        return path.suffix.lstrip(".").upper()

    @staticmethod
    def _sample_rate_text(hz: int) -> str:
        if hz <= 0:
            return ""
        if hz >= 1_000_000:
            value = f"{hz / 1_000_000:.4f}".rstrip("0").rstrip(".")
            return f"{value} МГц"
        khz = hz / 1000.0
        if abs(khz - round(khz)) < 0.001:
            return f"{int(round(khz))} кГц"
        return f"{khz:.1f} кГц"

    def _on_stream_ready(
        self, token: int, track: Track, source: tuple
    ) -> None:
        if token != self._play_token:
            return
        background = self._background_load
        self._background_load = False
        self._load_watchdog.stop()
        self._loading_track_id = None
        kind, path, url, bitrate = source
        self._loaded_track_id = int(track.id)
        self._loaded_audio_path = Path(path) if path is not None else None
        if background:
            seek_to = self._pending_seek
            self._pending_seek = 0
            self._player_context = self._audio_context
            self._audio_track = track
            apply_speed = getattr(self, "_apply_speed_for_context", None)
            if callable(apply_speed):
                apply_speed(self._audio_context)
            if kind == "url":
                self.player.play_url(url, seek_to)
            else:
                self.player.play_file(path, seek_to)
            self._switching = False
            self._recovering = 0
            if self._player_context == "wave":
                self._wave_feedback_started(track)
            if self._play_context == self._audio_context:
                # Загрузка считалась фоновой, но открыта именно звучащая
                # вкладка. Карточка и шкала должны обновиться вместе с
                # музыкой, иначе трек со временем «залипнет».
                self._current = track
                self._set_track_ui(track)
                self.radio_page.set_loading(False)
                self.radio_page.release_loading()
                duration = int(self.player.duration)
                if duration > 0:
                    self.seek.setRange(0, duration)
                    self.seek.setEnabled(True)
                    self.radio_page.set_duration(duration)
                self.radio_page.set_position(int(self.player.position))
            elif _shuffle_in_likes_view_for(self):
                # Перемешанная орбита звучит поверх «Звёзд»: показываем
                # следующий трек и его индикатор прямо в списке «Звёзд».
                self._current = track
                self._likes_track = track
                self._likes_position = seek_to
                self._set_track_ui(track)
                self.radio_page.set_loading(False)
                self.radio_page.release_loading()
                duration = int(self.player.duration)
                if duration > 0:
                    self._likes_duration = duration
                    self._wave_duration = duration
                    self.seek.setRange(0, duration)
                    self.seek.setEnabled(True)
                    self.radio_page.set_duration(duration)
                self.radio_page.set_position(int(self.player.position))
                self.radio_page.set_playing(self.player.is_playing)
                self.likes_page.list.set_playing(int(track.id))
                self.likes_page.list.set_play_state(True)
                self._sync_likes_playback_active()
                self._likes_focused_track_id = int(track.id)
                QTimer.singleShot(
                    0,
                    lambda track_id=int(track.id): (
                        self.likes_page.scroll_to_track(
                            track_id, animated=None
                        )
                    ),
                )
            return
        self.download_button.setEnabled(True)
        bitrate_text = (
            f"{bitrate} кбит/с"
            if bitrate
            else (
                self._bitrate_text(path, track)
                if path is not None
                else ""
            )
        )
        # Показываем битрейт только после сигнала о реальном старте.
        self._pending_bitrate_text = bitrate_text
        self._pending_format_info = ""
        self.radio_page.set_bitrate("")
        self.radio_page.set_format_info("")

        seek_to = self._pending_seek
        self._pending_seek = 0
        self._player_context = self._play_context
        apply_speed = getattr(self, "_apply_speed_for_context", None)
        if callable(apply_speed):
            apply_speed(self._play_context)
        if kind == "url":
            self.player.play_url(url, seek_to)
        else:
            self.player.play_file(path, seek_to)
        self._switching = False
        self._set_track_ui(track)
        self.radio_page.set_loading(False)
        duration = self.player.duration
        if duration > 0:
            self.seek.setRange(0, duration)
            self.seek.setEnabled(True)
            # set_track() выше сбрасывает центральную шкалу нового трека,
            # поэтому восстанавливаем уже полученную от BASS длительность.
            self.radio_page.set_duration(duration)
        self.radio_page.set_position(self.player.position)
        self._recovering = 0
        self.radio_page.refresh_visuals()

        if self._play_context == "wave":
            self._wave_feedback_started(track)

    def _wave_feedback_started(self, track: Track) -> None:
        if self._orbit_shuffle_active or getattr(
            self, "_orbit_shuffle_pool", None
        ):
            self._wave_track = track
        elif not self.offline:
            if not self._wave_radio_sent:
                self._wave_radio_sent = True
                run_task(
                    self.service.wave_radio_started,
                    self._wave_station,
                    on_error=lambda _e: None,
                )
            run_task(
                self.service.wave_track_started,
                int(track.id),
                self._wave_batch_id,
                self._wave_station,
                on_error=lambda _e: None,
            )
            index = self._find_index(self._wave_tracks, track)
            if index >= len(self._wave_tracks) - 3:
                self._load_wave(reset=False)
        elif 0 <= self._offline_index < len(self._offline_queue):
            self._wave_track = self._offline_queue[self._offline_index]

    def _on_stream_error(self, token: int, message: str) -> None:
        if token != self._play_token:
            return
        background = self._background_load
        self._background_load = False
        self._load_watchdog.stop()
        self._switching = False
        self._loading_track_id = None
        self._player_context = None
        if background:
            if self.offline:
                self._toast("Не удалось воспроизвести скачанный трек")
            else:
                self._toast_top_error(message)
            return
        self.download_button.setEnabled(False)
        self.play_button.set_mode("play")
        self.radio_page.set_loading(False)
        if self._current is not None:
            self.likes_page.list.set_loading(int(self._current.id), False)
            if self._echo_active_list is not None:
                self._echo_active_list.set_loading(
                    int(self._current.id), False
                )
        self.seek.setEnabled(False)
        if self.offline:
            self._toast("Не удалось воспроизвести скачанный трек")
        else:
            self._toast_top_error(message)

    def _on_load_progress(self, value: int) -> None:
        if self._background_load or _is_background_playback_for(self):
            return
        value = max(0, min(100, int(value)))
        if value > self._last_progress:
            self._last_progress = value
            self._last_progress_at = time.monotonic()
            self.radio_page.set_load_progress(value)

    def _on_load_timeout(self) -> None:
        if self._current is None and self._audio_track is None:
            return
        if (
            self._last_progress >= 0
            and time.monotonic() - self._last_progress_at < 20
        ):
            self._load_watchdog.start(45000)
            return
        background = self._background_load
        self._background_load = False
        self._switching = False
        self._loading_track_id = None
        if background:
            self._player_context = None
            if self.offline:
                self._toast("Не удалось открыть скачанный трек")
            return
        self.download_button.setEnabled(False)
        self.play_button.set_mode("play")
        self.radio_page.set_loading(False)
        self.seek.setEnabled(False)
        if self.offline:
            self._toast("Не удалось открыть скачанный трек")

    def _toggle_play(self) -> None:
        if _visible_owns_audio_for(self):
            self.player.toggle()
            return
        if self._mode == "disk":
            if (
                self._local_orbit_active
                and self._play_context == "local"
                and self._player_context == "local"
                and self.player.has_source
            ):
                self.player.toggle()
                return
            if (
                self._local_orbit_active
                and self._play_context == "local"
                and self._current is not None
            ):
                # В «Проводнике» показан трек орбиты, но звучит другой
                # источник — запускаем именно орбитный трек.
                self._play_local_orbit_track(
                    self._current,
                    start_at=self._local_position,
                    force=True,
                )
                return
            if self._play_context == "disk" and self._current is not None:
                if (
                    not self.player.has_source
                    or self._player_context != "disk"
                ):
                    self._play_disk_track(
                        self._current,
                        start_at=self._disk_position,
                        force=True,
                    )
                    return
                self.player.toggle()
                return
            tracks = self.disk_page.playback_tracks
            if tracks:
                self._play_disk_track(tracks[0])
            return
        if (
            self._mode != "likes"
            and self._play_context == "local"
            and self._current is not None
        ):
            if (
                not self.player.has_source
                or self._player_context != "local"
            ):
                self._play_local_orbit_track(
                    self._current,
                    start_at=self._local_position,
                    force=True,
                )
            else:
                self.player.toggle()
            return
        if self._mode == "album":
            if self._current is not None and self.player.has_source:
                # Пауза/продолжение должны управлять тем треком, который
                # реально звучит, даже если он пришёл с «Орбиты».
                self.player.toggle()
                return
            current_in_album = (
                self._current is not None
                and self._find_index(
                    self._album_tracks, self._current
                )
                >= 0
            )
            if current_in_album:
                start_at = 0
                if self._play_context == "wave":
                    start_at = self._wave_position
                elif self._play_context == "likes":
                    start_at = self._likes_position
                elif self._play_context == "echo":
                    start_at = self._echo_position
                elif self.player.has_source:
                    start_at = max(0, int(self.player.position))
                self._play_track(
                    self._current,
                    context="album",
                    force=True,
                    start_at=start_at,
                )
                return
            if self._album_tracks:
                self._play_track(self._album_tracks[0], context="album")
            return
        if self._mode == "likes":
            # В «Звёздах» play/pause управляет треками «Звёзд». Если сейчас
            # звучит орбита или альбом, ставим их на паузу и запускаем
            # первый трек «Звёзд», а не переключаем чужое воспроизведение.
            if self._play_context != "likes":
                if self.player.is_playing:
                    self.player.pause()
                tracks = self.likes_page.playback_tracks
                if tracks:
                    self._play_track(tracks[0], context="likes")
                return
            if _shuffle_in_likes_view_for(self) and self.player.has_source:
                # В «Звёздах» показан трек перемешанной орбиты — просто
                # ставим его на паузу/продолжаем, не выходя из shuffle.
                self.player.toggle()
                return
            if self._current is not None:
                if (
                    not self.player.has_source
                    or self._player_context != "likes"
                ):
                    self._play_track(
                        self._current,
                        context="likes",
                        force=True,
                        start_at=self._likes_position,
                    )
                    return
                self.player.toggle()
                return
            tracks = self.likes_page.playback_tracks
            if tracks:
                self._play_track(tracks[0], context="likes")
            return
        if self._mode == "search":
            if self._play_context != "echo" or self._current is None:
                if self._echo_track is not None:
                    self._restore_echo_ui()
                else:
                    tracks = self.radio_page.echo_playlist_tracks.tracks
                    page = self.radio_page.echo_playlist_tracks
                    if not tracks:
                        tracks = self.radio_page.echo_tracks.tracks
                        page = self.radio_page.echo_tracks
                    if tracks:
                        self._play_echo_track(tracks[0], page)
                    return
            if self._current is not None:
                if (
                    not self.player.has_source
                    or self._player_context != "echo"
                ):
                    self._play_track(
                        self._current,
                        context="echo",
                        force=True,
                        start_at=self._echo_position,
                    )
                    return
                self.player.toggle()
            return
        if self._mode == "wave":
            track = self._wave_track or self._current
            if track is None:
                track = self._wave_tracks[0] if self._wave_tracks else None
            if track is not None:
                needs_load = (
                    not self.player.has_source
                    or self._player_context != "wave"
                    or self._current is None
                    or int(self._current.id) != int(track.id)
                )
                if needs_load:
                    position = (
                        self._wave_position
                        if int(track.id)
                        == (int(self._wave_track.id) if self._wave_track else -1)
                        else 0
                    )
                    self._play_track(
                        track, context="wave", force=True, start_at=position
                    )
                    return
            elif not self._wave_loading:
                self._load_wave(reset=True)
                return
        if self._current is None:
            return
        self.player.toggle()

    def _tracks_for_context(self) -> list[Track]:
        if self._play_context == "local":
            return self._local_orbit_tracks
        if self._play_context == "disk":
            return self.disk_page.playback_tracks
        if self._play_context == "likes":
            return self.likes_page.playback_tracks
        if self._play_context == "album":
            return self._album_tracks
        if self._play_context == "echo":
            if self._echo_tracks:
                return self._echo_tracks
            if self._echo_active_list is not None:
                return list(self._echo_active_list.tracks)
        return self._wave_tracks

    def _radio_next(self) -> None:
        self._next_track(automatic=False)

    def _radio_prev(self) -> None:
        self._prev_track()

    def _radio_like(self, liked: bool) -> None:
        track = self._radio_display_track()
        if track is not None:
            self._toggle_like(track, liked)

    def _radio_dislike(self) -> None:
        if self.offline:
            self._toast("В офлайн-режиме дизлайки недоступны")
            return
        track = self._radio_display_track()
        if track is None:
            return
        track_id = int(track.id)
        if self._is_liked(track_id):
            self._apply_like(track, False)
        run_task(
            self.service.dislike_track,
            track_id,
            on_error=self._toast_top_error,
        )
        self._toast("Этот трек больше вам не попадётся")
        self._radio_next()

    # ------------------------------------------------------------- media keys

    def _background_next(self, automatic: bool = False) -> None:
        if self._audio_track is None or self._audio_context is None:
            self._next_track(automatic)
            return
        if _audio_context_visible_for(self):
            # Звучит трек открытой вкладки. Нельзя уходить в «фоновый»
            # режим: иначе обложка, название и шкала останутся от старого
            # трека, хотя музыка продолжит играть.
            self._current = self._audio_track
            self._next_track(automatic)
            return
        saved_context = self._play_context
        saved_current = self._current
        self._play_context = self._audio_context
        self._current = self._audio_track
        try:
            self._next_track(automatic, background=True)
        finally:
            self._play_context = saved_context
            self._current = saved_current

    def _background_prev(self) -> None:
        if self._audio_track is None or self._audio_context is None:
            self._prev_track()
            return
        if _audio_context_visible_for(self):
            self._current = self._audio_track
            self._prev_track()
            return
        saved_context = self._play_context
        saved_current = self._current
        self._play_context = self._audio_context
        self._current = self._audio_track
        try:
            self._prev_track(background=True)
        finally:
            self._play_context = saved_context
            self._current = saved_current

    def media_play_pause(self) -> None:
        context = self._audio_context or self._play_context
        if not self.service.is_ready and context not in {"local", "disk"}:
            return
        logger.info("Мультимедиа: play/pause")
        mismatch = bool(
            (
                self._play_context == "local"
                and self._player_context != "local"
            )
            or (
                self._play_context == "disk"
                and self._player_context == "local"
            )
        )
        if self.player.has_source and not mismatch:
            self.player.toggle()
            return
        self._toggle_play()

    def media_next(self) -> None:
        context = self._audio_context or self._play_context
        if not self.service.is_ready and context not in {"local", "disk"}:
            return
        logger.info("Мультимедиа: следующий трек")
        if self._audio_track is not None and self._player_context is not None:
            self._background_next(automatic=False)
        elif self._radio_display_track() is None:
            self._toggle_play()
        else:
            self._next_track(automatic=False)

    def media_prev(self) -> None:
        context = self._audio_context or self._play_context
        if not self.service.is_ready and context not in {"local", "disk"}:
            return
        logger.info("Мультимедиа: предыдущий трек")
        if self._audio_track is not None and self._player_context is not None:
            self._background_prev()
        elif self._radio_display_track() is None:
            self._toggle_play()
        else:
            self._prev_track()

    def media_stop(self) -> None:
        context = self._audio_context or self._play_context
        if not self.service.is_ready and context not in {"local", "disk"}:
            return
        logger.info("Мультимедиа: стоп")
        self.player.pause()

    def _next_track(
        self, automatic: bool, background: bool = False
    ) -> None:
        if _shuffle_in_likes_view_for(self):
            # Видна вкладка «Звёзды», но звучит перемешанная орбита:
            # следующий трек берём из shuffle-очереди, не покидая её.
            if getattr(self, "offline", False):
                self._offline_next(automatic, background=True)
            elif getattr(self, "_orbit_shuffle_active", False):
                self._advance_orbit_shuffle(True, background=True)
            else:
                self._advance_orbit_ordered(True, background=True)
            return
        if self._local_orbit_owns_audio() and self._mode in {"disk", "wave"}:
            self._local_next(automatic, background=background)
            return
        if _audio_context_visible_for(self) and self._audio_track is not None:
            # Карточка могла отстать от звука: листаем от играющего трека.
            self._current = self._audio_track
        if self._mode == "album" and self._album_tracks and not background:
            # В открытом альбоме «вперёд» всегда листает список альбома,
            # даже если трек пришёл из орбиты.
            self._play_context = "album"
            QTimer.singleShot(0, self._center_album_track)
        if self._orbit_shuffle_active and self._play_context == "wave":
            self._advance_orbit_shuffle(True, background=background)
            return
        if (
            self._play_context == "wave"
            and getattr(self, "_orbit_shuffle_pool", None)
        ):
            self._advance_orbit_ordered(True, background=background)
            return
        if self._play_context == "likes" and self._likes_shuffle:
            self._advance_likes_shuffle(True, background=background)
            return
        if self.offline and self._play_context == "wave":
            self._offline_next(automatic, background=background)
            return
        if self._play_context == "local":
            self._local_next(automatic, background=background)
            return
        if (
            self._mode == "wave"
            and self._play_context != "wave"
            and not background
        ):
            # Вернулись на орбиту из альбома или «Звёзд»: следующий трек
            # должен быть из обновлённой орбиты, а не из чужой очереди.
            self._refresh_wave(keep_seed=True)
            return
        current = self._current
        if current is None:
            current = self._radio_display_track()
            if current is None:
                self._toggle_play()
                return
        else:
            if automatic:
                self._note_finished()
            else:
                self._note_skip()

        if (
            self._play_context == "disk"
            and self._disk_repeat_mode in {"folder", "shuffle"}
        ):
            if self._disk_repeat_mode == "shuffle":
                self._advance_disk_shuffle(True, background=background)
                return
            target = self._disk_repeat_target(current)
            if target is not None:
                self._play_disk_track(
                    target, force=True, background=background
                )
                return

        if (
            not automatic
            and not background
            and self._mode == "album"
            and self._album_tracks
            and self._find_index(self._album_tracks, current) >= 0
        ):
            # Открыт альбом и играет трек из него: «вперёд» листает
            # альбом, даже если воспроизведение пришло из орбиты.
            self._play_context = "album"

        tracks = self._tracks_for_context()
        index = self._find_index(tracks, current)

        if (
            index < 0
            and self._play_context == "disk"
            and tracks
            and 0 <= self._disk_track_index < len(tracks)
        ):
            # Текущий трек убрали из видимого списка (например, сняли
            # закладку в режиме «Закладки»). Играем трек, который встал
            # на его место, а не останавливаемся.
            target = tracks[self._disk_track_index]
            if current is None or int(target.id) != int(current.id):
                self.player.stop()
                self._play_track(
                    target, context="disk", background=background
                )
                return

        # В альбоме «вперёд» с последнего трека возвращает к первому,
        # а альбом из одного трека повторяет его с начала.
        if self._play_context == "album" and tracks and not automatic:
            if index < 0 or index >= len(tracks) - 1:
                target = tracks[0]
                if (
                    int(target.id) == int(current.id)
                    and self.player.has_source
                ):
                    self.player.seek(0)
                    if not self.player.is_playing:
                        self.player.toggle()
                else:
                    self.player.stop()
                    self._play_track(
                        target,
                        context="album",
                        force=True,
                        background=background,
                    )
                return

        self.player.stop()
        if 0 <= index < len(tracks) - 1:
            self._play_track(
                tracks[index + 1],
                context=self._play_context,
                background=background,
            )
            return

        if background:
            self.player.stop()
            self._player_context = None
            return
        if self._play_context == "wave":
            self._autoplay_after_load = True
            self._load_wave(reset=False)
        elif (
            self._play_context == "likes"
            and self._likes_offset < len(self._like_ids)
        ):
            self._autoplay_after_load = True
            self._load_likes(append=True)
        else:
            self.player.stop()
            self.play_button.set_mode("play")

    def _prev_track(self, background: bool = False) -> None:
        if _shuffle_in_likes_view_for(self):
            if getattr(self, "offline", False):
                self._offline_prev(background=True)
            elif getattr(self, "_orbit_shuffle_active", False):
                self._advance_orbit_shuffle(False, background=True)
            else:
                self._advance_orbit_ordered(False, background=True)
            return
        if self._local_orbit_owns_audio() and self._mode in {"disk", "wave"}:
            self._local_prev(background=background)
            return
        if _audio_context_visible_for(self) and self._audio_track is not None:
            self._current = self._audio_track
        if self._orbit_shuffle_active and self._play_context == "wave":
            self._advance_orbit_shuffle(False, background=background)
            return
        if (
            self._play_context == "wave"
            and getattr(self, "_orbit_shuffle_pool", None)
        ):
            self._advance_orbit_ordered(False, background=background)
            return
        if self._play_context == "likes" and self._likes_shuffle:
            self._advance_likes_shuffle(False, background=background)
            return
        if (
            self._play_context == "disk"
            and self._disk_repeat_mode == "shuffle"
        ):
            self._advance_disk_shuffle(False, background=background)
            return
        if self._play_context == "local":
            self._local_prev(background=background)
            return
        if self._mode == "album" and self._album_tracks and not background:
            self._play_context = "album"
            QTimer.singleShot(0, self._center_album_track)
        if self.offline and self._play_context == "wave":
            self._offline_prev(background=background)
            return
        current = self._current or self._radio_display_track()
        if current is None:
            return
        tracks = self._tracks_for_context()
        index = self._find_index(tracks, current)
        if index > 0:
            self._note_skip()
            self._play_track(
                tracks[index - 1],
                context=self._play_context,
                background=background,
            )
        else:
            self.player.seek(0)

    @staticmethod
    def _find_index(tracks: list[Track], track: Track) -> int:
        for index, item in enumerate(tracks):
            if int(item.id) == int(track.id):
                return index
        return -1

    def _note_finished(self) -> None:
        if self.offline or self._orbit_shuffle_active:
            return
        if self._play_context != "wave" or self._current is None:
            return
        seconds = max(0.0, self.player.duration / 1000)
        run_task(
            self.service.wave_track_finished,
            int(self._current.id),
            seconds,
            self._wave_batch_id,
            self._wave_station,
            on_error=lambda _e: None,
        )

    def _note_skip(self) -> None:
        if self.offline or self._orbit_shuffle_active:
            return
        if self._play_context != "wave" or self._current is None:
            return
        seconds = self.player.position / 1000
        if seconds < 5:
            return
        run_task(
            self.service.wave_skip,
            int(self._current.id),
            seconds,
            self._wave_batch_id,
            self._wave_station,
            on_error=lambda _e: None,
        )

    # ------------------------------------------------------------------ like

    def _toggle_like(self, track: Track, liked: bool) -> None:
        if self.offline:
            self._toast("В офлайн-режиме лайки недоступны")
            return
        track_id = int(track.id)
        sequence = self._like_seq.get(track_id, 0) + 1
        self._like_seq[track_id] = sequence
        self._apply_like(track, liked, defer_removal=not liked)
        if not liked:
            self._schedule_like_server_removal(track, track_id, sequence)
            return

        def done(_value) -> None:
            if self._like_seq.get(track_id) != sequence:
                return
            self._bookmark_liked_download(track)
            self._toast("Трек добавлен в «Звёзды»")

        def failed(message: str) -> None:
            # Более поздний клик по тому же треку уже мог изменить выбор.
            if self._like_seq.get(track_id) != sequence:
                return
            self._apply_like(track, False)
            self._toast_error(message)

        run_task(
            self.service.set_like,
            track_id,
            True,
            on_done=done,
            on_error=failed,
        )

    def _apply_like(
        self, track: Track, liked: bool, defer_removal: bool = False
    ) -> None:
        if self.offline:
            return
        track_id = int(track.id)
        if liked:
            self._liked_ui.add(track_id)
            self._wave_liked.add(track_id)
            self._cancel_like_removal(track_id)
            self._cancel_like_server_removal(track_id)
        else:
            self._liked_ui.discard(track_id)
            self._wave_liked.discard(track_id)
        for page in (
            self.likes_page.list,
            self.album_page.list,
            self.radio_page.echo_tracks,
            self.radio_page.echo_playlist_tracks,
        ):
            page.set_liked(track_id, liked)
        displayed = self._radio_display_track()
        if displayed is not None and int(displayed.id) == track_id:
            self.radio_page.set_liked(liked)

        if liked:
            self._hide_top_toast()
            if self._likes_started:
                if self.likes_page.list.row_for(track_id) is None:
                    self.likes_page.list.prepend_track(track, self._is_liked)
                    self._like_ids.insert(0, track_id)
                    self._likes_offset += 1
                    self.likes_page.show_list()
            elif track_id not in self._like_ids:
                self._like_ids.insert(0, track_id)
            if self._likes_all_tracks and not any(
                int(item.id) == track_id for item in self._likes_all_tracks
            ):
                self._likes_all_tracks.insert(0, track)
            self.likes_page.track_liked(track, True)
            if self._like_ids:
                self.likes_page.set_total(len(self._like_ids))
            self.likes_page.set_more(
                len(self._like_ids) > self._likes_offset
            )
            self._update_header()
        elif defer_removal:
            # Даём шанс вернуть лайк: трек исчезнет через 4 секунды.
            self._toast_top("Лайк удалится через 4 сек")
            self._schedule_like_removal(track, track_id)
        else:
            self._remove_liked_track(track, track_id)
        self._refresh_download_menu_states()

    def _schedule_like_removal(
        self, track: Track, track_id: int
    ) -> None:
        track_id = int(track_id)
        self._cancel_like_removal(track_id)
        timer = QTimer(self)
        timer.setSingleShot(True)
        timer.setInterval(4000)
        timer.timeout.connect(
            lambda tid=track_id, item=track, tm=timer: (
                self._finalize_like_removal(item, tid, tm)
            )
        )
        self._like_removal_timers[track_id] = timer
        timer.start()

    def _schedule_like_server_removal(
        self, track: Track, track_id: int, sequence: int
    ) -> None:
        track_id = int(track_id)
        self._cancel_like_server_removal(track_id)
        timer = QTimer(self)
        timer.setSingleShot(True)
        timer.setInterval(4000)
        timer.timeout.connect(
            lambda tid=track_id, item=track, seq=sequence, tm=timer: (
                self._finalize_like_server_removal(item, tid, seq, tm)
            )
        )
        self._like_server_timers[track_id] = timer
        timer.start()

    def _cancel_like_server_removal(self, track_id: int) -> None:
        timer = self._like_server_timers.pop(int(track_id), None)
        if timer is not None:
            timer.stop()
            timer.deleteLater()

    def _finalize_like_server_removal(
        self,
        track: Track,
        track_id: int,
        sequence: int,
        timer: QTimer,
    ) -> None:
        track_id = int(track_id)
        if self._like_server_timers.get(track_id) is timer:
            self._like_server_timers.pop(track_id, None)
        timer.deleteLater()
        if self._like_seq.get(track_id) != sequence:
            return
        if track_id in self._liked_ui:
            return

        def done(_value) -> None:
            if self._like_seq.get(track_id) != sequence:
                return
            path = self.service.downloaded_track_path(track_id)
            if path is None:
                self._remove_track_bookmarks({track_id})
            elif self.settings.delete_unliked_downloads:
                self._delete_unliked_download(track_id, path)
            self._toast("Трек удалён из «Звёзд»")

        def failed(message: str) -> None:
            if self._like_seq.get(track_id) != sequence:
                return
            self._apply_like(track, True)
            self._toast_error(message)

        run_task(
            self.service.set_like,
            track_id,
            False,
            on_done=done,
            on_error=failed,
        )

    def _cancel_like_removal(self, track_id: int) -> None:
        timer = self._like_removal_timers.pop(int(track_id), None)
        if timer is not None:
            timer.stop()
            timer.deleteLater()

    def _cancel_like_removals(self) -> None:
        for timer in self._like_removal_timers.values():
            timer.stop()
            timer.deleteLater()
        self._like_removal_timers.clear()
        for timer in self._like_server_timers.values():
            timer.stop()
            timer.deleteLater()
        self._like_server_timers.clear()

    def _finalize_like_removal(
        self, track: Track, track_id: int, timer: QTimer
    ) -> None:
        track_id = int(track_id)
        if self._like_removal_timers.get(track_id) is timer:
            self._like_removal_timers.pop(track_id, None)
        timer.deleteLater()
        if track_id in self._liked_ui:
            return
        self._remove_liked_track(track, track_id)

    def _remove_liked_track(self, track: Track, track_id: int) -> None:
        track_id = int(track_id)
        if self.likes_page.list.row_for(track_id) is not None:
            self.likes_page.list.remove_track(track_id)
        try:
            position = self._like_ids.index(track_id)
        except ValueError:
            position = -1
        if position >= 0:
            if position < self._likes_offset:
                self._likes_offset = max(0, self._likes_offset - 1)
            self._like_ids.pop(position)
        self._likes_all_tracks = [
            item
            for item in self._likes_all_tracks
            if int(item.id) != track_id
        ]
        self.likes_page.track_liked(track, False)
        if self._likes_started and not self.likes_page.list.tracks:
            self.likes_page.show_empty(
                "В «Звёздах» нет треков",
                "Ставьте ♥ на треках — они появятся здесь.",
            )
        self.likes_page.set_total(len(self._like_ids))
        self.likes_page.set_more(len(self._like_ids) > self._likes_offset)
        self._update_header()
        self._refresh_download_menu_states()

    def _remove_track_bookmarks(
        self,
        track_ids: set[int],
        paths: set[str] | None = None,
    ) -> None:
        """Убирает закладки трека из «Звёзд» и «Проводника»."""
        ids = {int(value) for value in (track_ids or set())}
        if not ids:
            return
        data = self.settings.bookmarks
        tracks = {int(value) for value in data["tracks"]}
        kept = tracks - ids
        if kept != tracks:
            self.settings.bookmarks = {
                "tracks": sorted(kept),
                "albums": list(data["albums"]),
                "artists": list(data["artists"]),
            }
        target = {
            self._normalized_local_path(path)
            for path in (paths or set())
            if str(path or "").strip()
        }
        if target:
            disk = self.settings.disk_bookmarks
            kept_disk = [
                path
                for path in disk["tracks"]
                if self._normalized_local_path(path) not in target
            ]
            if kept_disk != disk["tracks"]:
                self.settings.disk_bookmarks = {
                    "tracks": kept_disk,
                    "albums": list(disk["albums"]),
                    "artists": list(disk["artists"]),
                }
        self._reload_bookmarks(sync_disk=False)
        try:
            self.disk_page.refresh_bookmarks()
        except Exception:  # noqa: BLE001
            pass

    def _delete_unliked_download(
        self, track_id: int, path: Path | None = None
    ) -> None:
        run_task(
            self.service.delete_downloaded_track,
            int(track_id),
            self.settings.download_target,
            on_done=lambda removed: self._on_unliked_download_removed(
                int(track_id), bool(removed), path
            ),
            on_error=lambda _error: None,
        )

    def _maybe_cleanup_unliked_downloads(
        self,
        previous_liked: set[int] | None,
        current_liked: list[int],
        generation: int,
    ) -> None:
        if (
            not self.settings.delete_unliked_downloads
            or self.offline
            or not self._startup_same_account
            or previous_liked is None
        ):
            return
        removed_likes = set(previous_liked) - {
            int(value) for value in current_liked
        }
        if not removed_likes:
            return
        if self._unliked_cleanup_generation == generation:
            return
        self._unliked_cleanup_generation = generation
        run_task(
            self.service.downloaded_track_ids,
            self.settings.download_target,
            on_done=lambda ids: self._cleanup_unliked_downloads(
                ids, removed_likes, generation
            ),
            on_error=lambda _error: None,
        )

    def _cleanup_unliked_downloads(
        self,
        downloaded_ids: set[int],
        removed_likes: set[int],
        generation: int,
    ) -> None:
        if generation != self._account_generation:
            return
        to_delete = sorted(
            {int(value) for value in downloaded_ids} & removed_likes
        )
        if not to_delete:
            return
        paths: dict[int, str] = {}
        for track_id in to_delete:
            path = self.service.downloaded_track_path(track_id)
            if path is not None:
                paths[track_id] = str(path)
        run_task(
            self.service.delete_downloaded_tracks,
            to_delete,
            self.settings.download_target,
            on_done=lambda removed: self._on_unliked_downloads_removed(
                removed, paths
            ),
            on_error=lambda _error: None,
        )

    def _on_unliked_downloads_removed(
        self,
        track_ids,  # noqa: ANN001
        paths: dict[int, str] | None = None,
    ) -> None:
        removed = {int(value) for value in track_ids or []}
        if not removed:
            return
        if paths:
            self._remove_track_bookmarks(
                removed,
                {
                    path
                    for track_id, path in paths.items()
                    if track_id in removed
                },
            )
        self._downloaded_ids.difference_update(removed)
        for page in (
            self.likes_page.list,
            self.album_page.list,
            self.radio_page.echo_tracks,
            self.radio_page.echo_playlist_tracks,
        ):
            page.set_downloaded_ids(self._downloaded_ids)
        if (
            self._current is not None
            and int(self._current.id) in removed
        ):
            self.radio_page.set_track_downloaded(False)
        self._refresh_download_menu_states()

    def _on_unliked_download_removed(
        self,
        track_id: int,
        removed: bool,
        path: Path | None = None,
    ) -> None:
        if removed:
            self._on_unliked_downloads_removed(
                [track_id],
                {int(track_id): str(path)} if path is not None else None,
            )

    # -------------------------------------------------------------- download

    def _apply_tempo_engine(self, engine: str) -> None:
        setter = getattr(self.player, "set_tempo_engine", None)
        if callable(setter):
            setter(engine)

    def _open_settings(self) -> None:
        from app.ui.settings_dialog import SettingsDialog

        previous_dir = Path(self.settings.download_dir)
        previous_theme = self.settings.theme
        previous_disk_bookmarks_only = self.settings.disk_bookmarks_only
        dialog = SettingsDialog(
            self.settings,
            self.window(),
            profile=self.radio_page._profile,
            avatar=self.radio_page.profile_button._pixmap,
            downloaded_paths=self.service.downloaded_path_map,
        )
        dialog.audioDeviceApplied.connect(self.player.set_output_device)
        dialog.tempoEngineApplied.connect(self._apply_tempo_engine)
        dialog.themeChanged.connect(self.themeChangeRequested.emit)
        result = dialog.exec()
        set_high_refresh_enabled(self.settings.use_monitor_refresh_rate)
        if result == dialog.RESULT_LOGIN:
            self.themeChangeRequested.emit(previous_theme)
            self.loginRequested.emit()
            return
        if result == dialog.RESULT_RESET_SETTINGS:
            self._apply_reset_settings()
            self._toast("Настройки сброшены")
            return
        if result == dialog.RESULT_DELETE_LOGIN:
            self.themeChangeRequested.emit(previous_theme)
            self.logoutRequested.emit()
            return
        if result == dialog.RESULT_DELETE_PERSONAL:
            self.themeChangeRequested.emit(previous_theme)
            self._reload_bookmarks()
            self.disk_page.set_bookmarks_only(
                False, reset_to_root=previous_disk_bookmarks_only
            )
            self.disk_page.refresh_bookmarks()
            self._refresh_pinned_waves()
            self._toast("Закладки и орбиты удалены")
            return
        if result == dialog.RESULT_CLEAR_CACHE:
            self.themeChangeRequested.emit(previous_theme)
            self._clear_cache_and_rescan()
            return
        if result == dialog.RESULT_DELETE_ALL:
            self._wipe_all_data_and_exit()
            return
        if not result:
            self.themeChangeRequested.emit(previous_theme)
            return
        self.themeChangeRequested.emit(self.settings.theme)
        self._refresh_pinned_waves()
        self._reload_bookmarks()
        self.disk_page.refresh_bookmarks()
        self.player.set_output_device(self.settings.audio_device)
        self._apply_tempo_engine(self.settings.tempo_engine)
        autostart.sync(self.settings.autostart)
        if Path(self.settings.download_dir) != previous_dir:
            self._download_drive_present = (
                self._download_drive_available()
            )
            self._scan_downloads()
        if self.settings.last_save_error:
            self._toast_top_error(
                "Не удалось сохранить настройки: "
                f"{self.settings.last_save_error}"
            )
        else:
            self._toast("Настройки сохранены")

    def _clear_cache_and_rescan(self) -> None:
        """Удаляет кэш и перечитывает каталог «Проводника» без перезапуска."""
        from app.ui.settings_dialog import clear_caches, format_size

        self.service.cancel_load()
        freed, errors = clear_caches()
        self.loader.clear_memory()
        self.disk_page.rescan_catalog()
        if errors:
            self._toast_top_error(
                f"Кэш очищен частично · {format_size(freed)}. "
                "Перезапустите приложение, чтобы освободить занятые файлы."
            )
        else:
            self._toast(f"Кэш очищен · {format_size(freed)}")

    def _wipe_all_data_and_exit(self) -> None:
        """Удаляет данные приложения (кроме загрузок) и закрывает его."""
        window = self.window()
        if hasattr(window, "_allow_close"):
            window._allow_close = True
        try:
            self.settings.token = None
        except Exception:  # noqa: BLE001
            pass
        try:
            self.player.stop()
        except Exception:  # noqa: BLE001
            pass
        targets = []
        for path in (CONFIG_DIR, CACHE_DIR):
            try:
                resolved = Path(path).resolve()
            except OSError:
                resolved = Path(path)
            if resolved not in targets:
                targets.append(resolved)
        quoted = "; ".join(
            "Remove-Item -LiteralPath '{}' -Recurse -Force "
            "-ErrorAction SilentlyContinue".format(
                str(target).replace("'", "''")
            )
            for target in targets
        )
        # Удаляем папки только после выхода процесса: иначе приложение
        # успевает заново создать конфиг и часть файлов остаётся занятой.
        pid = os.getpid()
        script = (
            "$deadline = (Get-Date).AddSeconds(30); "
            f"while ((Get-Process -Id {pid} -ErrorAction SilentlyContinue) "
            " -and ((Get-Date) -lt $deadline)) "
            "{ Start-Sleep -Milliseconds 200 }; "
            f"Start-Sleep -Milliseconds 300; {quoted}"
        )
        # Обычный дочерний процесс Windows убивает вместе с приложением
        # (job object). Создаём уборщик через WMI: он переживёт выход.
        encoded = base64.b64encode(
            script.encode("utf-16le")
        ).decode("ascii")
        launcher = (
            f"$encoded = '{encoded}'; "
            "$inner = 'powershell.exe -NoProfile -WindowStyle Hidden "
            "-ExecutionPolicy Bypass -EncodedCommand ' + $encoded; "
            "$r = Invoke-CimMethod -ClassName Win32_Process "
            "-MethodName Create -Arguments @{ CommandLine = $inner }; "
            "if ($r.ReturnValue -ne 0) { exit 1 }"
        )
        launched = False
        try:
            result = subprocess.run(
                [
                    "powershell",
                    "-NoProfile",
                    "-WindowStyle",
                    "Hidden",
                    "-ExecutionPolicy",
                    "Bypass",
                    "-Command",
                    launcher,
                ],
                timeout=15,
                creationflags=getattr(
                    subprocess, "CREATE_NO_WINDOW", 0x08000000
                ),
                capture_output=True,
            )
            launched = result.returncode == 0
        except (OSError, subprocess.SubprocessError) as exc:
            logger.warning("не удалось запустить уборщик данных: %s", exc)
        if not launched:
            logger.warning("уборщик данных не создан через WMI")
        hide_tray = getattr(window, "_hide_tray", None)
        if callable(hide_tray):
            hide_tray()
        window.close()

    def _apply_reset_settings(self) -> None:
        """Применяет сброшенные настройки к уже открытому приложению."""
        set_high_refresh_enabled(self.settings.use_monitor_refresh_rate)
        self.themeChangeRequested.emit(self.settings.theme)
        self.volume_slider.blockSignals(True)
        self.volume_slider.setValue(self.settings.volume)
        self.volume_slider.blockSignals(False)
        self.player.set_volume(self.settings.volume)
        self.radio_page.set_volume(self.settings.volume)
        self.player.set_output_device(self.settings.audio_device)
        self._apply_tempo_engine(self.settings.tempo_engine)
        autostart.sync(self.settings.autostart)
        self._download_drive_present = self._download_drive_available()
        self._scan_downloads()
        self._reload_bookmarks()
        self.likes_page.set_view_mode(self.settings.likes_view)
        self.likes_page.set_animated_covers(
            self.settings.likes_animated_covers
        )
        self.likes_page.set_tiles_in_groups(
            self.settings.likes_tiles_in_groups
        )
        self.likes_page.set_tile_target(self.settings.likes_tile_size)
        self.disk_page.set_animated_covers(
            self.settings.disk_animated_covers
        )
        self.disk_page._apply_tile_target(self.settings.disk_tile_size)
        self.radio_page.set_search_tiles_in_groups(
            self.settings.search_tiles_in_groups
        )
        self.radio_page.set_search_tile_target(
            self.settings.search_tile_size
        )
        self.radio_page.set_search_animated_covers(
            self.settings.search_animated_covers
        )
        self.radio_page.set_orbit_animated_covers(
            self.settings.orbit_animated_covers
        )
        self.likes_page.set_bookmarks_only(
            self.settings.likes_bookmarks_only
        )
        self._refresh_pinned_waves()
        self._update_header()

    def _track_is_loading(self, track_id: int) -> bool:
        return self._loading_track_id == track_id

    def _download_drive_available(self) -> bool:
        anchor = self.settings.download_target.anchor
        return not anchor or Path(anchor).exists()

    def _trim_caches(self) -> None:
        run_task(trim_track_cache, on_error=lambda _error: None)
        run_task(trim_cover_cache, on_error=lambda _error: None)

    def _check_download_drive(self) -> None:
        present = self._download_drive_available()
        if self._download_drive_present is None:
            self._download_drive_present = present
            return
        if present == self._download_drive_present:
            return
        self._download_drive_present = present
        self._scan_downloads()

    def _active_download_target(self) -> Path:
        target = self.settings.download_target
        anchor = target.anchor
        if anchor and not Path(anchor).exists():
            if not self._fallback_notified:
                self._fallback_notified = True
                self._toast(
                    "Съемный диск недоступен — скачиваю в папку по умолчанию"
                )
            return DEFAULT_DOWNLOAD_DIR
        self._fallback_notified = False
        return target

    def _download_current(self) -> None:
        track = self._current or self._wave_track or self._radio_display_track()
        if track is not None:
            self._download(track)

    def _download(self, track: Track) -> None:
        if self.offline:
            self._toast("В офлайн-режиме скачивание недоступно")
            return
        track_id = int(track.id)
        download_target = self._active_download_target()
        album_id = 0
        index = 0
        album_track_ids: set[int] = set()
        if self._mode == "album" and self._album_id > 0:
            album_track_ids = {
                int(item.id) for item in self._album_tracks
            }
            if track_id in album_track_ids:
                album_id = int(self._album_id)
                for position, item in enumerate(self._album_tracks, start=1):
                    if int(item.id) == track_id:
                        index = position
                        break
        if album_id > 0:
            record = self._album_records.get(album_id) or {}
            existing = dict(record.get("tracks") or {})
            path = existing.get(track_id)
            if path is not None and Path(path).is_file():
                self._toast("Трек уже скачан")
                return
        elif track_id in self._downloaded_ids or any(
            page.is_downloaded(track_id)
            for page in (
                self.likes_page.list,
                self.album_page.list,
                self.radio_page.echo_tracks,
                self.radio_page.echo_playlist_tracks,
            )
        ):
            for page in (
                self.likes_page.list,
                self.album_page.list,
                self.radio_page.echo_tracks,
                self.radio_page.echo_playlist_tracks,
            ):
                page.mark_downloaded(track_id)
            self._toast("Трек уже скачан")
            return
        if self._dl_active:
            self._toast("Дождитесь окончания скачивания")
            return
        if self._track_is_loading(track_id):
            self._toast("Трек ещё загружается — скачайте после старта")
            return

        def set_downloading(value: bool) -> None:
            for page in (
                self.likes_page.list,
                self.album_page.list,
                self.radio_page.echo_tracks,
                self.radio_page.echo_playlist_tracks,
            ):
                page.set_downloading(track_id, value)

        set_downloading(True)

        def progress(value: int) -> None:
            for page in (
                self.likes_page.list,
                self.album_page.list,
                self.radio_page.echo_tracks,
                self.radio_page.echo_playlist_tracks,
            ):
                page.set_download_progress(track_id, value)

        def done(path: Path) -> None:
            self._downloaded_ids.add(track_id)
            for page in (
                self.likes_page.list,
                self.album_page.list,
                self.radio_page.echo_tracks,
                self.radio_page.echo_playlist_tracks,
            ):
                page.mark_downloaded(track_id)
            if self._current is not None and int(self._current.id) == track_id:
                self.radio_page.set_track_downloaded(True)
            if album_id > 0:
                self._remember_album_track(
                    album_id,
                    Path(path).parent,
                    track_id,
                    Path(path),
                    album_track_ids,
                )
            self._refresh_download_menu_states()
            self._toast_bottom(f"Скачано: {path.name}")
            if self.service.last_download_index_error:
                self._toast_error(
                    "Файл скачан, но список загрузок не сохранён — "
                    "после перезапуска он может не отобразиться."
                )

        def failed(message: str) -> None:
            set_downloading(False)
            for page in (
                self.likes_page.list,
                self.album_page.list,
                self.radio_page.echo_tracks,
                self.radio_page.echo_playlist_tracks,
            ):
                page.reset_download(track_id)
            self.service.discard_download_parts(track_id)
            self._toast_error(message)

        run_task(
            self.service.download_organized,
            track,
            download_target,
            mode=self.settings.download_layout,
            template=self.settings.download_template,
            covers=self.settings.download_covers,
            album_id=album_id,
            **self._organized_fields(track, album_id, index),
            with_progress=True,
            on_done=done,
            on_error=failed,
            on_progress=progress,
        )

    def _organized_fields(
        self, track: Track, album_id: int = 0, index: int = 0
    ) -> dict:
        """Метаданные альбома для раскладки скачанного файла."""
        album = track.albums[0] if getattr(track, "albums", None) else None
        title = str(getattr(album, "title", "") or "")
        year = int(getattr(album, "year", 0) or 0)
        cover = str(getattr(album, "cover_uri", "") or "")
        if (
            album_id > 0
            and int(album_id) == int(self._album_id)
            and self._album_title
        ):
            title = self._album_title
            current = getattr(self, "_album_obj", None)
            if current is not None:
                year = int(getattr(current, "year", 0) or 0)
                cover = str(getattr(current, "cover_uri", "") or "")
        artist = (
            track.artists[0] if getattr(track, "artists", None) else None
        )
        return {
            "album_title": title,
            "album_year": year,
            "album_cover_uri": cover,
            "artist_id": int(getattr(artist, "id", 0) or 0),
            "index": int(index or 0),
            "in_album": bool(album_id),
        }

    def _remember_album_track(
        self,
        album_id: int,
        folder: Path,
        track_id: int,
        path: Path,
        album_track_ids: set[int],
    ) -> None:
        record = self._album_records.get(album_id) or {}
        paths = dict(record.get("tracks") or {})
        paths[int(track_id)] = Path(path)
        complete = bool(album_track_ids) and album_track_ids.issubset(
            paths
        )
        self._album_records[album_id] = {
            "folder": folder,
            "tracks": paths,
            "complete": complete,
        }
        self.service.remember_album_download(
            album_id,
            folder,
            {int(track_id): Path(path)},
            complete=complete,
        )
        if complete:
            self._downloaded_album_ids.add(int(album_id))
            self.albums_page.mark_album_downloaded(int(album_id))
        self._refresh_download_menu_states()

    def _scan_downloads(self) -> None:
        self._downloads_scan_generation += 1
        generation = self._downloads_scan_generation
        run_task(
            self.service.downloaded_track_ids,
            self.settings.download_target,
            on_done=lambda ids: self._on_downloads_scanned(ids, generation),
            on_error=lambda _error: self._on_downloads_error(generation),
        )
        run_task(
            self.service.album_download_records,
            on_done=lambda records: self._on_album_downloads_scanned(
                records, generation
            ),
            on_error=lambda _error: None,
        )
        run_task(
            self.service.cleanup_image_only_folders,
            self.settings.download_target,
            on_error=lambda _error: None,
        )

    def _on_downloads_scanned(self, ids, generation: int) -> None:
        if generation != self._downloads_scan_generation:
            return
        self._downloads_scan_completed_generation = generation
        self._downloaded_ids = {int(value) for value in (ids or [])}
        self.likes_page.list.set_downloaded_ids(self._downloaded_ids)
        self.album_page.list.set_downloaded_ids(self._downloaded_ids)
        self._sync_downloaded_state()
        self._refresh_download_menu_states()
        self._apply_star_bookmarks_to_disk()
        self._startup_downloads_ready = True
        self._maybe_startup_likes_download()
        self._resume_offline_after_scan()
        self._maybe_startup_ready()

    def _on_downloads_error(self, generation: int) -> None:
        if generation != self._downloads_scan_generation:
            return
        self._downloads_scan_completed_generation = generation
        # Ошибка сканирования не должна задерживать стартовое окно.
        self._startup_downloads_ready = True
        self._resume_offline_after_scan()
        self._maybe_startup_ready()

    def _on_album_downloads_scanned(self, records, generation: int) -> None:
        if generation != self._downloads_scan_generation:
            return
        self._album_records = dict(records or {})
        self._downloaded_album_ids = {
            int(album_id)
            for album_id, record in self._album_records.items()
            if record.get("complete") and record.get("tracks")
        }
        self.albums_page.set_downloaded_album_ids(
            self._downloaded_album_ids
        )
        self._refresh_download_menu_states()

    def _sync_downloaded_state(self) -> None:
        downloaded = (
            self._current is not None
            and int(self._current.id) in self._downloaded_ids
        )
        self.radio_page.set_track_downloaded(downloaded)

    def _refresh_download_menu_states(self) -> None:
        likes_done = (
            self._likes_ids_loaded
            and bool(self._like_ids)
            and all(
                int(track_id) in self._downloaded_ids
                for track_id in self._like_ids
            )
        )
        album_id = int(self._album_id)
        album_done = (
            album_id > 0
            and album_id in self._downloaded_album_ids
        )
        album_ids = [
            int(getattr(album, "id", 0) or 0)
            for album in self.albums_page.albums
        ]
        album_ids = [value for value in album_ids if value > 0]
        albums_done = bool(album_ids) and all(
            value in self._downloaded_album_ids
            for value in album_ids
        )
        self.radio_page.set_all_likes_downloaded(likes_done)
        self.radio_page.set_current_album_downloaded(album_done)
        self.radio_page.set_all_albums_downloaded(albums_done)

    def _maybe_startup_likes_download(self) -> None:
        if not self._startup_likes_pending:
            return
        if self.offline:
            self._startup_likes_pending = False
            return
        if not (
            self._startup_likes_ids_ready
            and self._startup_downloads_ready
        ):
            return
        self._startup_likes_pending = False
        if self._dl_active or not self._like_ids:
            return
        logger.info("запуск автодокачки треков из «Звёзд»")
        self._download_all_likes(automatic=True)

    def _download_all_likes(self, automatic: bool = False) -> None:
        if self.offline:
            if not automatic:
                self._toast("В офлайн-режиме скачивание недоступно")
            return
        if self._dl_active:
            if not automatic:
                self._toast("Скачивание уже идёт")
            return
        ids = [int(value) for value in self._like_ids]
        if not ids:
            ids = [int(track.id) for track in self.likes_page.list.tracks]
        if not ids:
            if not automatic:
                self._toast("В «Звёздах» нет треков")
            return
        target = self._active_download_target()
        jobs = [
            (track_id, target, 0, 0)
            for track_id in ids
            if track_id not in self._downloaded_ids
        ]
        if not jobs:
            if not automatic:
                self._toast("Все треки из «Звёзд» уже скачаны")
            return
        self._start_download_queue(jobs)

    def _start_download_queue(
        self,
        jobs: list[tuple[int, Path, int, int]],
        cache: dict[int, Track] | None = None,
        album_meta: dict[int, tuple[str, Path]] | None = None,
        album_expected: dict[int, set[int]] | None = None,
        album_paths: dict[int, dict[int, Path]] | None = None,
    ) -> None:
        if self._dl_active:
            self._toast("Дождитесь окончания скачивания")
            return
        self._dl_generation += 1
        self._dl_active = True
        self._dl_paused = False
        self._dl_aborting = False
        self._dl_queue = list(jobs)
        self._dl_pos = 0
        self._dl_cache = dict(cache or {})
        self._dl_skip.clear()
        self._dl_errors = 0
        self._dl_event = threading.Event()
        self._dl_current = None
        self._dl_fetching = False
        self._dl_requested = []
        self._dl_album_meta = dict(album_meta or {})
        self._dl_album_expected = {
            int(key): set(value)
            for key, value in (album_expected or {}).items()
        }
        self._dl_album_paths = {
            int(key): dict(value)
            for key, value in (album_paths or {}).items()
        }
        self._update_download_indicator()
        self._download_queue_step()

    def _update_download_indicator(self) -> None:
        if not self._dl_active or not self._dl_queue:
            return
        current = min(self._dl_pos + 1, len(self._dl_queue))
        self.radio_page.show_download_progress(
            current,
            len(self._dl_queue),
            self._dl_paused,
            top_y=self._top_notification_y(28),
        )
        self._update_download_indicator_shift()

    def _download_queue_step(self, generation: int | None = None) -> None:
        if generation is not None and generation != self._dl_generation:
            return
        if not self._dl_active or self._dl_paused:
            return
        if self._dl_current is not None or self._dl_fetching:
            return
        while self._dl_pos < len(self._dl_queue):
            track_id, _base, album_id, _index = self._dl_queue[
                self._dl_pos
            ]
            if track_id in self._dl_skip:
                self._dl_pos += 1
                continue
            if (
                album_id == 0
                and track_id in self._downloaded_ids
            ):
                self._dl_pos += 1
                continue
            track = self._dl_cache.get(track_id)
            if track is None:
                row = self.likes_page.list.row_for(track_id)
                if row is not None:
                    track = row.track
                    self._dl_cache[track_id] = track
            if track is not None:
                self._start_queued_download(track)
                return
            self._fetch_download_batch()
            return
        self._finish_download_all()

    def _fetch_download_batch(self) -> None:
        self._dl_fetching = True
        requested: list[int] = []
        for track_id, _base, _album_id, _index in self._dl_queue[
            self._dl_pos : self._dl_pos + 40
        ]:
            if (
                track_id not in self._dl_cache
                and track_id not in requested
            ):
                requested.append(track_id)
        self._dl_requested = requested
        self._update_download_indicator()
        generation = self._dl_generation
        run_task(
            self.service.tracks_by_ids,
            self._dl_requested,
            on_done=lambda tracks: self._on_download_batch(tracks, generation),
            on_error=lambda message: self._on_download_batch_error(
                message, generation
            ),
        )

    def _on_download_batch(self, tracks, generation: int) -> None:
        if generation != self._dl_generation:
            return
        self._dl_fetching = False
        if not self._dl_active:
            return
        found = set()
        for track in tracks or []:
            self._dl_cache[int(track.id)] = track
            found.add(int(track.id))
        for track_id in self._dl_requested:
            if track_id not in found:
                self._dl_skip.add(track_id)
                self._dl_errors += 1
        self._dl_requested = []
        self._download_queue_step()

    def _on_download_batch_error(self, message: str, generation: int) -> None:
        if generation != self._dl_generation:
            return
        self._dl_fetching = False
        if not self._dl_active:
            return
        self._dl_active = False
        self.radio_page.hide_download_progress()
        self._record_album_progress()
        self._reset_album_download_states()
        self._dl_queue = []
        self._dl_album_meta = {}
        self._dl_album_expected = {}
        self._dl_album_paths = {}
        self._toast_error(message)

    def _start_queued_download(self, track: Track) -> None:
        if self._dl_pos >= len(self._dl_queue):
            return
        track_id = int(track.id)
        base, album_id, index = self._dl_queue[self._dl_pos][1:]
        self._dl_current = track
        self._dl_aborting = False
        self._dl_event = threading.Event()
        self.likes_page.list.set_downloading(track_id, True)
        self._update_download_indicator()
        generation = self._dl_generation
        run_task(
            self.service.download_organized,
            track,
            base,
            mode=self.settings.download_layout,
            template=self.settings.download_template,
            covers=self.settings.download_covers,
            album_id=album_id,
            **self._organized_fields(track, album_id, index),
            with_progress=True,
            stop_check=self._dl_event.is_set,
            on_done=lambda path, item=track: self._on_queued_downloaded(
                item, path, generation
            ),
            on_error=lambda message, item=track: self._on_queued_failed(
                item, message, generation
            ),
            on_progress=lambda value, tid=track_id: (
                self._on_queued_progress(tid, value, generation)
            ),
        )

    def _on_queued_progress(
        self, track_id: int, value: int, generation: int
    ) -> None:
        if generation != self._dl_generation:
            return
        self.likes_page.list.set_download_progress(track_id, value)

    def _on_queued_downloaded(
        self, track: Track, path: Path, generation: int
    ) -> None:
        if generation != self._dl_generation:
            return
        track_id = int(track.id)
        if self._dl_pos < len(self._dl_queue):
            album_id = self._dl_queue[self._dl_pos][2]
            if album_id > 0:
                self._dl_album_paths.setdefault(album_id, {})[
                    track_id
                ] = Path(path)
        self._downloaded_ids.add(track_id)
        self.likes_page.list.mark_downloaded(track_id)
        self.album_page.list.mark_downloaded(track_id)
        if self._current is not None and int(self._current.id) == track_id:
            self.radio_page.set_track_downloaded(True)
        self._dl_cache.pop(track_id, None)
        self._dl_current = None
        self._dl_aborting = False
        self._refresh_download_menu_states()
        if not self._dl_active:
            return
        self._dl_pos += 1
        self._update_download_indicator()
        QTimer.singleShot(
            0,
            lambda gen=self._dl_generation: self._download_queue_step(gen),
        )

    def _on_queued_failed(
        self, track: Track, message: str, generation: int
    ) -> None:
        if generation != self._dl_generation:
            return
        track_id = int(track.id)
        self.likes_page.list.reset_download(track_id)
        self.album_page.list.reset_download(track_id)
        self.service.discard_download_parts(track_id)
        self._dl_current = None
        if not self._dl_active:
            return
        aborted = self._dl_aborting
        self._dl_aborting = False
        if aborted:
            if self._dl_paused:
                self._update_download_indicator()
            else:
                self._download_queue_step()
            return
        if self._dl_paused:
            self._update_download_indicator()
            return
        self._dl_errors += 1
        self._dl_pos += 1
        self._dl_cache.pop(track_id, None)
        self._update_download_indicator()
        QTimer.singleShot(
            0,
            lambda gen=self._dl_generation: self._download_queue_step(gen),
        )

    def _download_all_pause(self) -> None:
        if not self._dl_active:
            return
        if self._dl_paused:
            self._dl_paused = False
            self._update_download_indicator()
            if self._dl_current is None and not self._dl_aborting:
                self._download_queue_step()
            return
        self._dl_paused = True
        if self._dl_current is not None:
            self._dl_aborting = True
            self._dl_event.set()
        self._update_download_indicator()

    def _download_all_cancel(self) -> None:
        if not self._dl_active:
            return
        self._dl_generation += 1
        self._dl_active = False
        self._dl_paused = False
        self._dl_aborting = False
        self._dl_event.set()
        if self._dl_current is not None:
            self.likes_page.list.reset_download(int(self._dl_current.id))
            self.album_page.list.reset_download(int(self._dl_current.id))
        self._dl_current = None
        self.radio_page.hide_download_progress()
        self._record_album_progress()
        self._reset_album_download_states()
        self._dl_queue = []
        self._dl_album_meta = {}
        self._dl_album_expected = {}
        self._dl_album_paths = {}
        self._toast_bottom("Скачивание отменено")

    def _finish_download_all(self) -> None:
        self._dl_generation += 1
        self._dl_active = False
        self._dl_current = None
        self._dl_aborting = False
        self.radio_page.hide_download_progress()
        total = len(self._dl_queue)
        failed = self._dl_errors
        self._record_album_progress()
        self._reset_album_download_states()
        run_task(
            self.service.cleanup_image_only_folders,
            self._active_download_target(),
            on_error=lambda _error: None,
        )
        if failed:
            self._toast_error(
                f"Скачано {max(0, total - failed)} из {total}, "
                f"ошибок: {failed}"
            )
        else:
            word = _plural(total, "трек", "трека", "треков")
            self._toast_bottom(f"Скачано: {total} {word}")
        self._dl_queue = []
        self._dl_cache.clear()
        self._dl_skip.clear()
        self._dl_album_meta = {}
        self._dl_album_expected = {}
        self._dl_album_paths = {}

    def _record_album_progress(self) -> None:
        if not self._dl_album_meta:
            return
        for album_id, (_title, fallback) in self._dl_album_meta.items():
            paths = self._dl_album_paths.get(album_id, {})
            expected = self._dl_album_expected.get(album_id, set())
            complete = bool(expected) and expected.issubset(paths)
            if paths:
                folder = Path(next(iter(paths.values()))).parent
            else:
                folder = Path(fallback)
            if paths:
                self.service.remember_album_download(
                    album_id, folder, paths, complete=complete
                )
                record = self._album_records.get(album_id) or {}
                existing = dict(record.get("tracks") or {})
                existing.update(paths)
                self._album_records[album_id] = {
                    "folder": folder,
                    "tracks": existing,
                    "complete": complete,
                }
            if complete:
                self._downloaded_album_ids.add(album_id)
                self.albums_page.mark_album_downloaded(album_id)
        self._refresh_download_menu_states()

    def _reset_album_download_states(self) -> None:
        for album_id in self._dl_album_meta:
            self.albums_page.reset_album_download(album_id)

    def _download_current_album(self) -> None:
        if self.offline:
            self._toast("В офлайн-режиме скачивание недоступно")
            return
        if self._dl_active:
            self._toast("Скачивание уже идёт")
            return
        if self._album_preparing:
            self._toast("Подготовка уже идёт")
            return
        if not self._album_tracks or self._album_id <= 0:
            self._toast("Альбом ещё загружается")
            return
        album_id = int(self._album_id)
        if album_id in self._downloaded_album_ids:
            self._toast("Альбом уже скачан")
            return
        self._queue_album_tracks(
            [
                (
                    album_id,
                    self._album_title or "Альбом",
                    list(self._album_tracks),
                )
            ]
        )

    def _download_album_by_id(self, album_id: int) -> None:
        album_id = int(album_id)
        if album_id <= 0:
            return
        if self._dl_active:
            self._toast("Скачивание уже идёт")
            self.albums_page.reset_album_download(album_id)
            return
        if album_id in self._downloaded_album_ids:
            self._toast("Альбом уже скачан")
            return
        if self._album_preparing:
            self._toast("Подготовка уже идёт")
            return
        self._album_preparing = True
        self._album_prepare_token += 1
        token = self._album_prepare_token
        self.albums_page.set_album_downloading(album_id, True)
        run_task(
            self.service.album_with_tracks,
            album_id,
            on_done=lambda result: self._on_album_ready_for_download(
                result, token, album_id
            ),
            on_error=lambda message: self._on_album_prepare_failed(
                message, token, [album_id]
            ),
        )

    def _on_album_ready_for_download(
        self, result, token: int, album_id: int
    ) -> None:
        if token != self._album_prepare_token:
            return
        self._album_preparing = False
        album, tracks = result
        if not tracks:
            self.albums_page.reset_album_download(album_id)
            self._toast_error("В альбоме нет треков")
            return
        title = str(getattr(album, "title", "") or "")
        self._queue_album_tracks(
            [(album_id, title or "Альбом", list(tracks))]
        )

    def _download_all_albums(self) -> None:
        if self.offline:
            self._toast("В офлайн-режиме скачивание недоступно")
            return
        if self._dl_active:
            self._toast("Скачивание уже идёт")
            return
        if self._album_preparing:
            self._toast("Подготовка уже идёт")
            return
        albums = [
            album
            for album in self.albums_page.albums
            if int(getattr(album, "id", 0) or 0) > 0
            and int(getattr(album, "id", 0) or 0)
            not in self._downloaded_album_ids
        ]
        if not albums:
            self._toast("Все альбомы уже скачаны")
            return
        ids = [int(getattr(album, "id", 0)) for album in albums]
        for album_id in ids:
            self.albums_page.set_album_downloading(album_id, True)
        self._album_preparing = True
        self._album_prepare_token += 1
        token = self._album_prepare_token
        self._toast("Готовим альбомы к скачиванию…")
        run_task(
            self.service.albums_with_tracks,
            ids,
            on_done=lambda results: self._on_albums_ready_for_download(
                results, token, ids
            ),
            on_error=lambda message: self._on_album_prepare_failed(
                message, token, ids
            ),
        )

    def _on_albums_ready_for_download(
        self, results, token: int, album_ids: list[int]
    ) -> None:
        if token != self._album_prepare_token:
            return
        self._album_preparing = False
        items = []
        loaded: set[int] = set()
        for album, tracks in results or []:
            album_id = int(getattr(album, "id", 0) or 0)
            title = str(getattr(album, "title", "") or "Альбом")
            items.append((album_id, title, list(tracks or [])))
            loaded.add(album_id)
        for album_id in album_ids:
            if album_id not in loaded:
                self.albums_page.reset_album_download(album_id)
        if not items:
            self._toast_error("Не удалось загрузить альбомы")
            return
        self._queue_album_tracks(items)

    def _on_album_prepare_failed(
        self, message: str, token: int, album_ids: list[int]
    ) -> None:
        if token != self._album_prepare_token:
            return
        self._album_preparing = False
        for album_id in album_ids:
            self.albums_page.reset_album_download(album_id)
        self._toast_error(message)

    def _queue_album_tracks(
        self, items: list[tuple[int, str, list[Track]]]
    ) -> None:
        if self._dl_active:
            self._toast("Скачивание уже идёт")
            for album_id, _title, _tracks in items:
                self.albums_page.reset_album_download(album_id)
            return
        jobs: list[tuple[int, Path, int, int]] = []
        cache: dict[int, Track] = {}
        album_meta: dict[int, tuple[str, Path]] = {}
        album_expected: dict[int, set[int]] = {}
        album_paths: dict[int, dict[int, Path]] = {}
        target = self._active_download_target()
        for album_id, title, tracks in items:
            if album_id <= 0:
                continue
            folder = target
            record = self._album_records.get(album_id) or {}
            existing = {
                int(key): Path(value)
                for key, value in (record.get("tracks") or {}).items()
            }
            existing = {
                track_id: path
                for track_id, path in existing.items()
                if path.is_file()
            }
            track_ids: list[int] = []
            album_jobs = 0
            for position, track in enumerate(tracks, start=1):
                try:
                    track_id = int(track.id)
                except (TypeError, ValueError):
                    continue
                if track_id in track_ids:
                    continue
                track_ids.append(track_id)
                cache[track_id] = track
                if track_id in existing:
                    continue
                jobs.append((track_id, target, album_id, position))
                album_jobs += 1
            if not track_ids:
                self.albums_page.reset_album_download(album_id)
                continue
            if (
                album_jobs == 0
                and existing
                and self.settings.download_covers
                and self.settings.download_layout != MODE_FLAT
            ):
                first = next(
                    (
                        item
                        for item in tracks
                        if int(getattr(item, "id", 0)) in existing
                    ),
                    tracks[0],
                )
                folder_path = Path(next(iter(existing.values()))).parent
                run_task(self.service.ensure_covers_for, first, folder_path)
            album_meta[album_id] = (title, folder)
            album_expected[album_id] = set(track_ids)
            album_paths[album_id] = dict(existing)
            self.albums_page.set_album_downloading(album_id, True)
        if not album_meta:
            self._toast_error("Нет треков для скачивания")
            return
        if not jobs:
            self._dl_album_meta = album_meta
            self._dl_album_expected = album_expected
            self._dl_album_paths = album_paths
            self._record_album_progress()
            self._reset_album_download_states()
            self._dl_album_meta = {}
            self._dl_album_expected = {}
            self._dl_album_paths = {}
            self._toast("Альбомы уже скачаны")
            return
        self._start_download_queue(
            jobs,
            cache=cache,
            album_meta=album_meta,
            album_expected=album_expected,
            album_paths=album_paths,
        )


    def _open_downloads(self) -> None:
        path = self._active_download_target()
        try:
            path.mkdir(parents=True, exist_ok=True)
        except OSError:
            pass
        if sys.platform == "win32":
            QProcess.startDetached("explorer.exe", [str(path)])
        else:
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(path)))

    # ----------------------------------------------------------------- player

    def _on_position(self, position: int) -> None:
        if not self.player.has_source:
            return
        self._maybe_finish_cue_segment(int(position))
        if _audio_context_visible_for(self):
            # Карточка трека могла отстать от звука после переключения
            # из трея/горячей клавиши — синхронизируем до отрисовки.
            self._sync_visible_audio_track()
        if _is_background_playback_for(self) and not _shuffle_in_likes_view_for(self):
            position = max(0, int(position))
            context = self._player_context
            if context == "wave":
                self._wave_position = position
            elif context == "likes":
                self._likes_position = position
            elif context == "echo":
                self._echo_position = position
            elif context == "disk":
                self._disk_position = position
            elif context == "local":
                self._local_position = position
            return
        if (
            self._play_context in {"disk", "local", "likes"}
            and self._player_context != self._play_context
            and not _shuffle_in_likes_view_for(self)
        ):
            return
        self._last_position = max(0, int(position))
        if _shuffle_in_likes_view_for(self):
            self._wave_position = self._last_position
        if not self.seek.isEnabled() or self.seek.maximum() <= 0:
            # Длительность могла прийти позже (BASS отдаёт 0 сразу
            # после старта некоторых файлов). Включаем шкалу, как
            # только она станет известна.
            duration = self.player.duration
            if duration > 0:
                self.seek.setRange(0, duration)
                self.seek.setEnabled(True)
        if self._seeking:
            # Отпускание мыши могло потеряться (меню, смена трека,
            # переключение устройства). Не держим шкалу замороженной.
            if QApplication.mouseButtons() & Qt.MouseButton.LeftButton:
                return
            self._seeking = False
        self.seek.setValue(position)
        self.time_current.setText(format_duration(position))
        self.radio_page.set_position(position)
        if self._play_context == "wave" and self._player_context == "wave":
            self._wave_position = position
        elif self._play_context == "likes" and self._player_context == "likes":
            self._likes_position = position
        elif self._play_context == "echo" and self._player_context == "echo":
            self._echo_position = position
        elif self._play_context == "disk" and self._player_context == "disk":
            self._disk_position = position
        elif self._play_context == "local" and self._player_context == "local":
            self._local_position = position

    def _on_player_failed(self, message: str) -> None:
        logger.warning("Ошибка воспроизведения: %s", message)
        if _audio_context_visible_for(self):
            self._sync_visible_audio_track()
        background = _is_background_playback_for(self)
        track = self._audio_track if background else self._current
        if track is None:
            if self.offline:
                self._toast("Не удалось воспроизвести скачанный трек")
            else:
                self._toast_top_error(message)
            return
        if getattr(track, "is_disk", False) and not self.player.is_streaming:
            # Локальный файл не открылся (удалён/битый): пропускаем его.
            self._toast(
                "Файл удалён или повреждён — обновите библиотеку «Проводника»"
            )
            QTimer.singleShot(
                0,
                lambda track=track, background=background: (
                    self._skip_broken_track(track, background)
                ),
            )
            return
        if self.offline:
            self._toast("Не удалось воспроизвести скачанный трек")
            return
        position = max(0, self.player.position)
        if not background:
            position = max(position, self._last_position)
        if self.player.is_streaming and self._recovering < 2:
            self._recovering += 1
            self._play_track(
                track,
                force=True,
                start_at=position,
                recover=True,
                background=background,
                context=self._audio_context if background else None,
            )
            return
        if self.player.is_streaming and self._recovering < 3:
            self._recovering += 1
            self._download_next = True
            self._play_track(
                track,
                force=True,
                start_at=position,
                recover=True,
                background=background,
                context=self._audio_context if background else None,
            )
            return
        self._toast_top_error(message)

    def _skip_broken_track(
        self,
        track,  # noqa: ANN001
        background: bool,
        context: str | None = None,
    ) -> None:
        key = _track_path_key(track)
        if context is None:
            context = self._player_context
        if not key or key in self._broken_paths:
            self._stop_broken_playback(background)
            return
        self._broken_paths.add(key)
        if context == "local":
            self._skip_broken_local_track(track, background)
        elif context == "disk":
            self._skip_broken_disk_track(track, background)
        else:
            self._stop_broken_playback(background)

    def _skip_broken_local_track(
        self, track, background: bool  # noqa: ANN001
    ) -> None:
        key = _track_path_key(track)
        tracks = [
            item
            for item in self._local_orbit_tracks
            if _track_path_key(item) != key
        ]
        if not tracks:
            self.player.stop()
            self._player_context = None
            self._stop_local_orbit()
            self.radio_page.set_playing(False)
            self.play_button.set_mode("play")
            return
        index = min(
            max(0, int(self._local_orbit_index)), len(tracks) - 1
        )
        self._local_orbit_tracks = tracks
        self._local_orbit_index = index
        target = tracks[index]
        if background:
            self._play_local_orbit_background(target)
        else:
            self._play_local_orbit_track(target, force=True)

    def _skip_broken_disk_track(
        self, track, background: bool  # noqa: ANN001
    ) -> None:
        key = _track_path_key(track)
        tracks = self.disk_page.playback_tracks
        index = next(
            (
                position
                for position, item in enumerate(tracks)
                if _track_path_key(item) == key
            ),
            -1,
        )
        if index < 0:
            self._stop_broken_playback(background)
            return
        wrapped = self._disk_repeat_mode in {"folder", "shuffle"}
        limit = len(tracks) if wrapped else len(tracks) - 1
        for step in range(1, max(0, limit) + 1):
            candidate = tracks[(index + step) % len(tracks)]
            if _track_path_key(candidate) == key:
                continue
            if _local_track_file_exists(candidate):
                self._play_disk_track(
                    candidate, force=True, background=background
                )
                return
        self._stop_broken_playback(background)

    def _stop_broken_playback(self, background: bool) -> None:
        self.player.stop()
        self._player_context = None
        if background:
            return
        if self._play_context == "disk":
            self._current = None
            self._disk_track = None
            self.disk_page.set_current(None)
            self.disk_page.set_play_state(False)
        self.radio_page.set_playing(False)
        self.play_button.set_mode("play")

    def _on_duration(self, duration: int) -> None:
        duration = max(0, int(duration))
        if _is_background_playback_for(self) and not _shuffle_in_likes_view_for(self):
            context = self._player_context
            if duration <= 0:
                return
            track = self._audio_track
            if track is not None and getattr(track, "is_cue_segment", False):
                duration = _timeline_duration_for(track)
            if context == "wave":
                self._wave_duration = duration
            elif context == "likes":
                self._likes_duration = duration
            elif context == "echo":
                self._echo_duration = duration
            elif context == "disk":
                self._disk_duration = duration
            elif context == "local":
                self._local_duration = duration
            return
        if (
            self._play_context in {"disk", "local"}
            and self._player_context != self._play_context
        ):
            return
        if (
            self._play_context in {"disk", "local"}
            and self._current is not None
            and getattr(self._current, "is_cue_segment", False)
        ):
            duration = _timeline_duration_for(self._current)
        if duration <= 0 and (
            not self.player.has_source or self.seek.maximum() > 0
        ):
            # Не обнуляем уже известную длительность: BASS может
            # прислать 0 сразу после переоткрытия потока.
            return
        self.seek.setRange(0, duration)
        self.time_total.setText(format_duration(duration))
        self.seek.setEnabled(duration > 0)
        self.radio_page.set_duration(duration)
        if _shuffle_in_likes_view_for(self):
            self._wave_duration = duration
            self._likes_duration = duration
        elif self._play_context == "wave":
            self._wave_duration = duration
        elif self._play_context == "likes" and self._player_context == "likes":
            self._likes_duration = duration
        elif self._play_context == "echo" and self._player_context == "echo":
            self._echo_duration = duration
        elif self._play_context == "disk" and self._player_context == "disk":
            self._disk_duration = duration
        elif self._play_context == "local" and self._player_context == "local":
            self._local_duration = duration

    def _seek_pressed(self) -> None:
        self._seeking = True

    def _seek_moved(self, value: int) -> None:
        self.time_current.setText(format_duration(value))

    def _seek_released(self) -> None:
        self._seeking = False
        self._seek_requested(self.seek.value())

    def _notify_seek_spin_boost(self) -> None:
        if getattr(self.player, "is_playing", False):
            trigger_spin_boost()

    def _seek_requested(self, value: int) -> None:
        self._notify_seek_spin_boost()
        position = max(0, int(value))
        track = self._current
        if (
            track is not None
            and getattr(track, "is_cue_segment", False)
            and self._play_context in {"disk", "local"}
        ):
            if self._play_context == "local":
                pool = list(self._local_orbit_tracks)
            else:
                pool = list(self.disk_page.playback_tracks)
                if not pool:
                    pool = list(self.disk_page.tracks)
            target = _cue_target_for_position(track, pool, position)
            if (
                target is not None
                and int(target.id) != int(track.id)
            ):
                if self._play_context == "local":
                    self._play_local_orbit_track(
                        target, start_at=position, force=True
                    )
                else:
                    self._play_disk_track(
                        target, start_at=position, force=True
                    )
                return
        if _visible_owns_audio_for(self):
            self.player.seek(position)
            return
        if _shuffle_in_likes_view_for(self):
            self.player.seek(position)
            self._wave_position = position
            self._likes_position = position
            self._apply_position_ui(self.seek.maximum(), position)
            return
        context = self._play_context
        if context == "disk":
            self._disk_position = position
        elif context == "likes":
            self._likes_position = position
        elif context == "echo":
            self._echo_position = position
        elif context == "wave":
            self._wave_position = position
        elif context == "local":
            self._local_position = position
        self._apply_position_ui(self.seek.maximum(), position)

    def _on_playing_changed(self, playing: bool) -> None:
        if not playing:
            clear_context: str | None = None
        elif _is_background_playback_for(self) and not _shuffle_in_likes_view_for(
            self
        ):
            clear_context = None
        else:
            clear_context = self._play_context
        clear_lists = getattr(self, "_clear_inactive_playback_lists", None)
        if callable(clear_lists):
            clear_lists(clear_context)
        if _audio_context_visible_for(self):
            self._sync_visible_audio_track()
        if _is_background_playback_for(self) and not _shuffle_in_likes_view_for(self):
            self._sync_global_playback()
            if self._mode == "likes":
                # В «Звёздах» показан свой выбранный трек на паузе, пока
                # в фоне звучит орбита с другой вкладки: play/pause этого
                # фонового трека не должен запускать вращение чужого диска.
                self.likes_page.list.set_play_state(False)
            self.save_playback_state()
            return
        self._sync_global_playback()
        self._sync_likes_playback_active()
        self._sync_album_playback_active()
        focus = self._albums_playback_focus()
        if self._mode == "albums":
            logger.info(
                "all-albums playing changed: playing=%s focus=%s",
                playing,
                focus,
            )
        self.albums_page.set_playback(focus, playing)
        if playing and self._mode == "albums" and focus > 0:
            # Возвращаемся к альбому текущего трека только при возобновлении:
            # пауза не должна дёргать список.
            self.albums_page.center_album(focus, animated=True)
        if playing:
            self._flush_track_info()
            self._ensure_current_track_info()
        self.radio_page.set_quality_hidden(
            self._play_context == "likes" or self.offline
        )
        self.play_button.set_mode("pause" if playing else "play")
        self.radio_page.set_playing(playing)
        context = self._play_context
        if context == "likes":
            if self._current is not None:
                self.likes_page.list.set_playing(int(self._current.id))
            self.likes_page.list.set_play_state(playing)
        if context == "album":
            if self._current is not None:
                self.album_page.list.set_playing(int(self._current.id))
            self.album_page.list.set_play_state(playing)
        if context in {"disk", "local"}:
            self.disk_page.set_play_state(playing)
        if context == "echo":
            self.radio_page.echo_tracks.set_play_state(playing)
            self.radio_page.echo_playlist_tracks.set_play_state(playing)
            self.radio_page.echo_playlist_tiles.set_play_state(playing)
        if self._current is not None and context == "echo":
            self.radio_page.echo_tracks.set_playing(
                int(self._current.id)
            )
            self.radio_page.echo_playlist_tracks.set_playing(
                int(self._current.id)
            )
            self.radio_page.echo_playlist_tiles.set_playing(
                int(self._current.id)
            )
            self.radio_page.set_echo_playback(
                int(self._current.id), playing
            )
            if playing and self._mode == "search":
                self.radio_page.center_echo_track(
                    int(self._current.id)
                )
        elif context != "echo":
            self.radio_page.set_echo_playback(None, False)
        if (
            playing
            and self._mode == "likes"
            and self._play_context == "likes"
            and self._current is not None
        ):
            track_id = int(self._current.id)
            animated = self._likes_focused_track_id == track_id
            self.likes_page.scroll_to_track(
                track_id, animated=True if animated else None
            )
            self._likes_focused_track_id = track_id
        if (
            playing
            and self._mode == "disk"
            and self._play_context in {"disk", "local"}
            and self._current is not None
        ):
            track_id = int(self._current.id)
            animated = self._disk_focused_track_id == track_id
            self.disk_page.center_track(
                track_id, animated=True if animated else None
            )
            self._disk_focused_track_id = track_id
        if (
            playing
            and self._mode == "album"
            and self._play_context == "album"
            and self._current is not None
        ):
            self.album_page.reveal_track(int(self._current.id))
        self._update_pinned_state()
        if not playing:
            self.save_playback_state()

    def save_playback_state(self) -> None:
        background = _is_background_playback_for(self)
        context = (
            self._audio_context if background else self._play_context
        )
        track = self._audio_track if background else self._current
        if self._closing or self._switching or track is None:
            return
        if not self.settings.remember_position:
            return
        if context == "disk":
            path = getattr(track, "path", None)
            if path is None:
                return
            position = max(0, int(self._disk_position))
            if (
                self._player_context == "disk"
                and self.player.has_source
                and self._audio_track is not None
                and int(self._audio_track.id) == int(track.id)
            ):
                position = max(0, int(self.player.position))
            self.settings.disk_track_path = str(path)
            self.settings.disk_position = position
            self.settings.disk_saved_at = time.time()
            self.settings.last_local_playback = "disk"
            # Закреплённая «Орбита - Проводник» сохраняется и тогда,
            # когда последним играл обычный трек «Проводника».
            self._save_local_orbit_session()
            return
        if context == "local":
            self.settings.last_local_playback = "local"
            self._save_local_orbit_session(track)
            return
        self.settings.last_local_playback = "other"
        if context == "likes":
            position = max(0, int(self._likes_position))
            if (
                self._player_context == "likes"
                and self.player.has_source
                and self._audio_track is not None
                and int(self._audio_track.id) == int(track.id)
            ):
                position = max(0, int(self.player.position))
            self.settings.likes_track_id = int(track.id)
            self.settings.likes_position = position
            self.settings.likes_saved_at = time.time()
            self.settings.likes_uid = self._account_uid
            return
        if context != "wave":
            return
        position = self._wave_position
        if self.player.has_source and self._audio_track is not None:
            if int(self._audio_track.id) == int(track.id):
                position = max(0, int(self.player.position))
        self.settings.wave_track_id = int(track.id)
        self.settings.wave_position = position
        self.settings.wave_saved_at = time.time()
        self.settings.wave_uid = self._account_uid
        if not self.offline and (
            self._orbit_shuffle_active
            or getattr(self, "_orbit_shuffle_pool", None)
        ):
            self.settings.likes_track_id = int(track.id)
            self.settings.likes_position = position
            self.settings.likes_saved_at = time.time()
            self.settings.likes_uid = self._account_uid
            self.settings.stars_orbit_active = True
            orbit_mode = self._orbit_repeat_mode()
            self.settings.stars_orbit_mode = (
                orbit_mode
                if orbit_mode in {"off", "track", "shuffle"}
                else "off"
            )

    def _save_local_orbit_session(self, track=None) -> None:  # noqa: ANN001
        if not self._local_orbit_active:
            return
        track = track or self._local_track or self._current
        if track is None:
            return
        path = getattr(track, "path", None)
        folder = self._local_orbit_folder or getattr(
            track, "folder", None
        )
        if path is None or folder is None:
            return
        position = max(0, int(self._local_position))
        if (
            self._player_context == "local"
            and self.player.has_source
            and self._audio_track is not None
            and int(self._audio_track.id) == int(track.id)
        ):
            position = max(0, int(self.player.position))
        self.settings.local_orbit_folder = str(folder)
        self.settings.local_orbit_recursive = bool(
            self._local_orbit_recursive
        )
        self.settings.local_orbit_track_path = str(path)
        self.settings.local_orbit_position = position
        self.settings.local_orbit_repeat = self._disk_repeat_mode
        self.settings.local_orbit_playing = bool(
            self._player_context == "local" and self.player.is_playing
        )
        self.settings.local_orbit_saved_at = time.time()

    def begin_close(self) -> None:
        self._closing = True
        self._state_timer.stop()

    def _volume_changed(self, value: int) -> None:
        self.player.set_volume(value)
        self.radio_page.set_volume(value)
        self._volume_timer.start(400)

    def _radio_volume_changed(self, value: int) -> None:
        self.player.set_volume(value)
        self.volume_slider.blockSignals(True)
        self.volume_slider.setValue(value)
        self.volume_slider.blockSignals(False)
        self.settings.volume = value

    def _quality_changed(self, quality: str) -> None:
        if quality == self.settings.stream_quality:
            self.radio_page.set_quality(quality)
            return
        self.settings.stream_quality = quality
        self.radio_page.set_quality(quality)
        track = self._current
        if track is None:
            return
        position = self.player.position
        self._play_track(track, force=True, start_at=position)

    def _speed_changed(self, rate: float) -> None:
        rate = max(0.5, min(1.5, round(float(rate), 2)))
        speeds = getattr(self, "_speed_by_tab", None)
        if speeds is None:
            self._apply_rate(rate)
            return
        key = self._speed_key_for_mode(getattr(self, "_mode", "wave"))
        linked = self._linked_speed_keys(key)
        for tab_key in linked:
            speeds[tab_key] = rate
        audio_key = self._audio_speed_key()
        if audio_key is None or audio_key in linked:
            self._apply_rate(rate)

    def _apply_rate(self, rate: float) -> None:
        self.player.set_rate(rate)
        self.radio_page.set_speed(rate)
        set_playback_rate(rate)

    def _save_volume(self) -> None:
        self.settings.volume = self.volume_slider.value()

    # ------------------------------------------------------------------ misc

    def _toast(self, text: str) -> None:
        """Обычное уведомление: по умолчанию верхний тост."""
        self._toast_top(text)

    def _toast_bottom(self, text: str) -> None:
        # Нижних тостов больше нет: все уведомления показываем сверху.
        self._toast_top(text)

    def _toast_error(self, text: str) -> None:
        self._toast_top_error(text)

    def _toast_top(self, text: str, timeout_ms: int = 4300) -> None:
        if self.top_toast is None:
            from app.ui.widgets import TopToast

            self.top_toast = TopToast(self)
            self.top_toast.dismissed.connect(
                self._on_top_toast_dismissed
            )
        self.top_toast.show_message(text, timeout_ms=timeout_ms)
        self._position_top_toast()

    def _toast_top_error(self, text: str, timeout_ms: int = 4300) -> None:
        if self.top_toast is None:
            from app.ui.widgets import TopToast

            self.top_toast = TopToast(self)
            self.top_toast.dismissed.connect(
                self._on_top_toast_dismissed
            )
        self.top_toast.show_message(
            text, error=True, timeout_ms=timeout_ms
        )
        self._position_top_toast()

    def _on_top_toast_dismissed(self) -> None:
        try:
            self._update_download_indicator_shift()
        except RuntimeError:
            pass

    def _top_notification_y(self, height: int) -> int:
        page = self.radio_page
        content_top = None
        nav = getattr(page, "nav_widget", None)
        if nav is not None:
            nav_bottom = nav.mapTo(self, QPoint(0, nav.height())).y()
        else:
            nav_bottom = 66
        if page.likes_overlay.isVisible():
            label = self.likes_page.total_label
            if label.isVisible():
                content_top = label.mapTo(self, QPoint(0, 0)).y()
            else:
                content_top = (
                    page.likes_overlay.mapTo(self, QPoint(0, 0)).y() + 46
                )
        elif page.disk_overlay.isVisible():
            label = self.disk_page.total_label
            if label.isVisible():
                content_top = label.mapTo(self, QPoint(0, 0)).y()
            else:
                content_top = (
                    page.disk_overlay.mapTo(self, QPoint(0, 0)).y() + 46
                )
        elif (
            getattr(page, "search_overlay", None) is not None
            and page.search_overlay.isVisible()
        ):
            search_input = getattr(page, "search_input", None)
            if search_input is not None and search_input.isVisible():
                content_top = search_input.mapTo(self, QPoint(0, 0)).y()
            else:
                for name in (
                    "search_row_widget",
                    "echo_search_view",
                    "echo_category_view",
                    "echo_playlist_view",
                    "echo_home_view",
                ):
                    widget = getattr(page, name, None)
                    if widget is not None and widget.isVisible():
                        content_top = widget.mapTo(self, QPoint(0, 0)).y()
                        break
        elif not (
            getattr(page, "_album_visible", False)
            or getattr(page, "_albums_visible", False)
        ):
            cover_rect = getattr(page, "_cover_rect", None)
            if callable(cover_rect):
                content_top = page.mapTo(
                    self, QPoint(0, cover_rect().top())
                ).y()
        y = nav_bottom + 2
        if content_top is not None:
            ideal = nav_bottom + (content_top - nav_bottom - height) // 2
            y = max(
                nav_bottom + 2,
                min(content_top - height - 4, ideal),
            )
        return max(8, min(self.height() - height - 12, y))

    def _update_download_indicator_shift(self) -> None:
        toast = self.top_toast
        radio = self.radio_page
        indicator = getattr(radio, "download_indicator", None)
        shift = 0
        top_y = self._top_notification_y(28)
        if (
            toast is not None
            and toast.isVisible()
            and indicator is not None
            and indicator.isVisible()
        ):
            radio_origin = radio.mapTo(self, QPoint(0, 0))
            base_x = radio_origin.x() + (
                radio.width() - indicator.width()
            ) // 2
            toast_left = toast.mapTo(self, QPoint(0, 0)).x()
            desired_x = toast_left - 12 - indicator.width()
            shift = max(0, base_x - desired_x)
            top_y = toast.y()
        radio.shift_download_indicator(shift, animate=True, top_y=top_y)

    def _hide_top_toast(self) -> None:
        toast = getattr(self, "top_toast", None)
        if toast is not None:
            toast.hide()

    def _position_top_toast(self) -> None:
        """Ставит верхнюю плашку по центру между вкладками и контентом."""
        toast = getattr(self, "top_toast", None)
        page = getattr(self, "radio_page", None)
        if toast is None or page is None:
            return
        overlay = None
        label = None
        tab = None
        content_top = None
        if page.likes_overlay.isVisible():
            overlay = page.likes_overlay
            label = self.likes_page.total_label
            tab = page.tab_stars
        elif page.disk_overlay.isVisible():
            overlay = page.disk_overlay
            label = self.disk_page.total_label
            tab = page.tab_disk
        elif (
            getattr(page, "search_overlay", None) is not None
            and page.search_overlay.isVisible()
        ):
            search_input = getattr(page, "search_input", None)
            if search_input is not None and search_input.isVisible():
                content_top = search_input.mapTo(self, QPoint(0, 0)).y()
            else:
                for name in (
                    "search_row_widget",
                    "echo_search_view",
                    "echo_category_view",
                    "echo_playlist_view",
                    "echo_home_view",
                ):
                    widget = getattr(page, name, None)
                    if widget is not None and widget.isVisible():
                        content_top = widget.mapTo(self, QPoint(0, 0)).y()
                        break
        elif not (
            getattr(page, "_album_visible", False)
            or getattr(page, "_albums_visible", False)
        ):
            cover_rect = getattr(page, "_cover_rect", None)
            if callable(cover_rect):
                content_top = page.mapTo(
                    self, QPoint(0, cover_rect().top())
                ).y()
        x = max(16, (self.width() - toast.width()) // 2)
        nav = getattr(page, "nav_widget", None)
        if nav is not None:
            nav_bottom = nav.mapTo(self, QPoint(0, nav.height())).y()
        else:
            nav_bottom = 66
        y = nav_bottom + 2
        if overlay is not None:
            if label is not None and label.isVisible():
                content_top = label.mapTo(self, QPoint(0, 0)).y()
                if tab is not None and tab.isVisible():
                    tab_pos = tab.mapTo(self, QPoint(0, 0))
                    x = tab_pos.x() + (tab.width() - toast.width()) // 2
            else:
                content_top = overlay.mapTo(self, QPoint(0, 0)).y() + 46
        if content_top is not None:
            ideal = nav_bottom + (
                content_top - nav_bottom - toast.height()
            ) // 2
            y = max(
                nav_bottom + 2,
                min(content_top - toast.height() - 4, ideal),
            )
        x = max(12, min(self.width() - toast.width() - 12, x))
        y = max(8, min(self.height() - toast.height() - 12, y))
        toast.move(x, y)
        toast.raise_()
        update_shift = getattr(
            self, "_update_download_indicator_shift", None
        )
        if callable(update_shift):
            update_shift()

    def _raise_top_toast(self, *_args) -> None:
        toast = getattr(self, "top_toast", None)
        if toast is not None and toast.isVisible():
            self._position_top_toast()
            toast.raise_()

    def _position_toast(self) -> None:
        if self.toast is None:
            return
        page = self.radio_page
        button = page.repeat_button
        overlay = page.likes_overlay
        if overlay.isVisible():
            origin = overlay.mapTo(self, QPoint(0, 0))
            x = origin.x() + (overlay.width() - self.toast.width()) // 2
            label = self.likes_page.total_label
            if label.isVisible():
                label_top = label.mapTo(self, QPoint(0, 0)).y()
                stars = page.tab_stars
                if stars.isVisible():
                    stars_pos = stars.mapTo(self, QPoint(0, 0))
                    gap_top = stars_pos.y() + stars.height()
                    x = stars_pos.x() + (stars.width() - self.toast.width()) // 2
                else:
                    gap_top = origin.y()
                y = gap_top + max(
                    0,
                    (label_top - gap_top - self.toast.height()) // 2,
                )
            else:
                y = origin.y() + 46
        elif page.disk_overlay.isVisible():
            origin = page.disk_overlay.mapTo(self, QPoint(0, 0))
            x = origin.x() + (page.disk_overlay.width() - self.toast.width()) // 2
            label = self.disk_page.total_label
            if label.isVisible():
                label_top = label.mapTo(self, QPoint(0, 0)).y()
                tab = page.tab_disk
                if tab.isVisible():
                    tab_pos = tab.mapTo(self, QPoint(0, 0))
                    gap_top = tab_pos.y() + tab.height()
                    x = tab_pos.x() + (tab.width() - self.toast.width()) // 2
                else:
                    gap_top = origin.y()
                y = gap_top + max(
                    0,
                    (label_top - gap_top - self.toast.height()) // 2,
                )
            else:
                y = origin.y() + 46
        elif button.isVisible():
            origin = button.mapTo(self, QPoint(0, 0))
            gap = max(8, int(round(button.width() * 0.65)))
            x = origin.x() + button.width() + gap
            y = origin.y() + (button.height() - self.toast.height()) // 2
        else:
            cover = page._cover_rect()
            title = page.title_label.geometry()
            origin = page.mapTo(self, QPoint(0, 0))
            gap_top = cover.bottom() + 1
            gap_bottom = title.top()
            y = gap_top + max(3, (gap_bottom - gap_top - self.toast.height()) // 2)
            x = cover.center().x() - self.toast.width() // 2
        x = max(12, min(self.width() - self.toast.width() - 12, x))
        y = max(12, min(self.height() - self.toast.height() - 12, y))
        self.toast.move(x, y)
        self.toast.raise_()

    def resizeEvent(self, event) -> None:  # noqa: N802
        super().resizeEvent(event)
        if self.toast is not None and self.toast.isVisible():
            self._position_toast()
        if self.top_toast is not None and self.top_toast.isVisible():
            self._position_top_toast()


class MainWindow(QMainWindow):
    @staticmethod
    def _startup_window_size() -> tuple[int, int]:
        screen = QGuiApplication.primaryScreen()
        if screen is None:
            return 1000, 950
        ratio = screen.devicePixelRatio()
        physical_width = int(round(screen.size().width() * ratio))
        physical_height = int(round(screen.size().height() * ratio))
        if physical_width < 1920 or physical_height < 1080:
            return 550, 520
        if physical_width < 2560 or physical_height < 1440:
            return 900, 620
        return 1000, 950

    def __init__(
        self,
        service: MusicService,
        settings: Settings,
        loader: CoverLoader,
    ) -> None:
        super().__init__()
        self.service = service
        self.settings = settings
        self.loader = loader
        self.player = create_player(settings.volume, self)
        self._apply_tempo_engine(settings.tempo_engine)
        self.player.set_output_device(settings.audio_device)

        self.setWindowTitle(APP_NAME)
        self.setMinimumSize(1000, 520)
        start_width, start_height = self._startup_window_size()
        self.resize(start_width, start_height)
        self.setWindowIcon(self._build_icon())
        # Тёмный фон окна обязателен: при быстром ресайзе Windows успевает
        # показать ещё не закрашенную полосу у движущейся грани.
        self.setAutoFillBackground(True)
        self.setAttribute(Qt.WidgetAttribute.WA_OpaquePaintEvent, True)

        self._media_hotkeys: set[int] = set()
        self._media_registered = False
        self._media_actions: dict[int, object] = {}
        self._centered_once = False
        self._restore_attempts = 0
        self._main_started = False
        self._guest = False
        self._account_available = False
        self._allow_close = False
        self._deferred_show = False
        self._start_minimized = False
        self._startup_login_only = False
        self._startup_revealed = False
        self._tray_hook_rect: tuple[int, int, int, int] | None = None
        self._transition_freeze: ScreenFreeze | None = None
        self._transition_token = 0
        self._transition_poll: QTimer | None = None

        root = QWidget(self)
        root.setObjectName("root")
        root.setAutoFillBackground(True)
        layout = QVBoxLayout(root)
        layout.setContentsMargins(0, 0, 0, 0)
        self.stack = QStackedWidget(root)
        layout.addWidget(self.stack)
        self.setCentralWidget(root)

        self.auth_page = AuthPage(self)
        self.main_page = MainPage(service, settings, loader, self.player)
        self.main_page.startupReady.connect(self._reveal_startup)
        self.stack.addWidget(self.auth_page)
        self.stack.addWidget(self.main_page)
        self.login_page = WebLoginPage(service, self)
        self.stack.addWidget(self.login_page)
        self.login_page.loggedIn.connect(self._on_login_logged_in)
        self.login_page.cancelRequested.connect(self._on_login_cancelled)
        self._setup_tray()
        self.stack.setCurrentWidget(self.main_page)

        self._media_actions = {
            0x9011: self.main_page.media_play_pause,
            0x9012: self.main_page.media_next,
            0x9013: self.main_page.media_prev,
            0x9014: self.main_page.media_stop,
        }

        # Полностью убираем ограничение минимального размера окна:
        # раскладки больше не навязывают свой минимум.
        for widget in (
            self,
            self.centralWidget(),
            self.stack,
            self.main_page,
            self.main_page.radio_page,
            self.main_page.likes_page,
        ):
            layout = widget.layout()
            if layout is not None:
                layout.setSizeConstraint(
                    QLayout.SizeConstraint.SetNoConstraint
                )
            widget.setMinimumSize(0, 0)
        self.setMinimumSize(1000, 520)

        self.auth_page.loginRequested.connect(self._begin_login)
        self.main_page.loginRequested.connect(self._begin_login)
        self.main_page.logoutRequested.connect(self._logout)
        self.main_page.themeChangeRequested.connect(self._apply_theme)

        QTimer.singleShot(0, self._bootstrap)

    def _apply_tempo_engine(self, engine: str) -> None:
        setter = getattr(self.player, "set_tempo_engine", None)
        if callable(setter):
            setter(engine)

    def _build_icon(self):
        from app.icon import build_icon

        return build_icon()

    def paintEvent(self, event) -> None:  # noqa: N802, ANN001
        painter = QPainter(self)
        painter.fillRect(
            event.rect(), self.palette().color(QPalette.ColorRole.Window)
        )
        painter.end()
        super().paintEvent(event)

    def showEvent(self, event) -> None:  # noqa: N802
        super().showEvent(event)
        if not self._centered_once:
            self._centered_once = True
            self._center_on_screen()
        apply_title_bar(self, current_theme() == "dark")
        if not self._media_registered:
            QTimer.singleShot(0, self._register_media_keys)

    def _center_on_screen(self) -> None:
        screen = self.screen() or QGuiApplication.primaryScreen()
        if screen is None:
            return
        frame = self.frameGeometry()
        frame.moveCenter(screen.availableGeometry().center())
        self.move(frame.topLeft())

    def resizeEvent(self, event) -> None:  # noqa: N802
        super().resizeEvent(event)
        if self._transition_freeze is not None and self._transition_freeze.isVisible():
            parent = self.centralWidget() or self
            self._transition_freeze.setGeometry(parent.rect())
            self._transition_freeze.raise_()
        # Во время интерактивного ресайза Windows успевает показать
        # растянутый старый кадр. Синхронная перерисовка убирает шлейф.
        if self.isVisible():
            self.repaint()

    def changeEvent(self, event) -> None:  # noqa: N802, ANN001
        super().changeEvent(event)
        if event.type() == QEvent.Type.WindowStateChange:
            QTimer.singleShot(0, self._refresh_radio_page)

    def _refresh_radio_page(self) -> None:
        page = getattr(self.main_page, "radio_page", None)
        if page is not None:
            page.refresh_visuals()

    # ------------------------------------------------------- screen freeze

    def _begin_window_transition(self) -> int:
        """Замораживает текущий кадр перед крупной сменой экрана."""
        self._transition_token += 1
        token = self._transition_token
        if not self.isVisible():
            return token
        parent = self.centralWidget() or self
        if self._transition_freeze is None:
            self._transition_freeze = ScreenFreeze(parent)
        freeze = self._transition_freeze
        freeze.cover(parent)
        freeze.setGeometry(parent.rect())
        freeze.show()
        freeze.raise_()
        return token

    def _end_window_transition_when(
        self,
        token: int,
        *,
        ready=None,
        min_ms: int = 120,
        timeout_ms: int = 1400,
    ) -> None:
        """Снимает заморозку, когда новый экран действительно готов."""
        if token != self._transition_token:
            return
        started = time.monotonic()
        if self._transition_poll is not None:
            self._transition_poll.stop()
            self._transition_poll.deleteLater()
        poll = QTimer(self)
        poll.setInterval(25)
        self._transition_poll = poll

        def finish() -> None:
            if token != self._transition_token:
                return
            self._transition_token += 1
            if self._transition_poll is poll:
                self._transition_poll = None
            poll.stop()
            poll.deleteLater()
            if self._transition_freeze is not None:
                self._transition_freeze.hide()
            parent = self.centralWidget() or self
            parent.repaint()

        def check() -> None:
            if token != self._transition_token:
                poll.stop()
                return
            elapsed_ms = (time.monotonic() - started) * 1000.0
            if elapsed_ms >= timeout_ms:
                finish()
                return
            if elapsed_ms < min_ms:
                return
            if ready is not None and not ready():
                return
            finish()

        poll.timeout.connect(check)
        poll.start()
        check()

    def _main_screen_ready(self) -> bool:
        if self.stack.currentWidget() is not self.main_page:
            return False
        page = self.main_page
        if page._mode == "disk":
            return self._disk_screen_ready()
        return bool(page._startup_content_ready) and not self.loader.has_pending()

    def _disk_screen_ready(self) -> bool:
        if self.stack.currentWidget() is not self.main_page:
            return False
        page = self.main_page
        if page._mode != "disk":
            return False
        if not page.radio_page.disk_overlay.isVisible():
            return False
        if not page._startup_disk_ready:
            return False
        if not page.disk_page.is_view_settled():
            return False
        return not self.loader.has_pending()

    def _apply_theme(self, theme: str) -> None:
        theme = "light" if theme == "light" else "dark"
        # Повторная заявка той же темы (например, «Сохранить» после живого
        # предпросмотра) не должна заново перекрашивать всё дерево виджетов.
        if theme == current_theme():
            return
        app = QApplication.instance()
        if app is not None:
            apply_theme(app, theme)
        apply_title_bar(self, theme == "dark")
        self.main_page.set_theme(theme)
        self.main_page.update()
        self.update()

    # ------------------------------------------------------------ media keys

    def _register_media_keys(self) -> None:
        if self._media_registered:
            return
        self._media_registered = True
        if sys.platform != "win32":
            return
        user32 = ctypes.windll.user32
        hwnd = int(self.winId())
        for hotkey_id, (vk, name) in MEDIA_HOTKEYS.items():
            try:
                registered = bool(
                    user32.RegisterHotKey(hwnd, hotkey_id, MOD_NOREPEAT, vk)
                )
            except Exception:  # noqa: BLE001
                registered = False
            if registered:
                self._media_hotkeys.add(hotkey_id)
                logger.info("Мультимедиа-клавиша зарегистрирована: %s", name)
            else:
                logger.warning(
                    "Не удалось зарегистрировать мультимедиа-клавишу %s "
                    "(возможно, занята другим приложением)",
                    name,
                )
        if not self._media_hotkeys:
            self._install_media_shortcuts()

    def _install_media_shortcuts(self) -> None:
        fallbacks = (
            ("Key_MediaTogglePlayPause", self.main_page.media_play_pause),
            ("Key_MediaPlay", self.main_page.media_play_pause),
            ("Key_MediaNext", self.main_page.media_next),
            ("Key_MediaPrevious", self.main_page.media_prev),
            ("Key_MediaStop", self.main_page.media_stop),
        )
        for name, action in fallbacks:
            key = getattr(Qt.Key, name, None)
            if key is not None:
                QShortcut(QKeySequence(key), self, activated=action)

    def _unregister_media_keys(self) -> None:
        if sys.platform != "win32" or not self._media_hotkeys:
            return
        user32 = ctypes.windll.user32
        hwnd = int(self.winId())
        for hotkey_id in self._media_hotkeys:
            try:
                user32.UnregisterHotKey(hwnd, hotkey_id)
            except Exception:  # noqa: BLE001
                pass
        self._media_hotkeys.clear()

    def nativeEvent(self, event_type, message):  # noqa: N802
        if sys.platform == "win32":
            try:
                msg = wintypes.MSG.from_address(int(message))
                if msg.message == WM_HOTKEY:
                    action = self._media_actions.get(int(msg.wParam))
                    if action is not None:
                        action()
                        return True, 0
            except Exception:  # noqa: BLE001
                pass
        return super().nativeEvent(event_type, message)

    def defer_startup_show(self, minimized: bool = False) -> None:
        """Показывает окно только после готовности стартового экрана."""
        self._deferred_show = True
        self._start_minimized = bool(minimized)
        # Страховка: если загрузка затянулась или упала без колбэка,
        # окно всё равно должно появиться.
        QTimer.singleShot(10000, self._reveal_startup)

    def _reveal_startup(self) -> None:
        if not self._deferred_show or self._startup_revealed:
            return
        self._startup_revealed = True
        if self._start_minimized:
            return
        logger.info("startup: показываем готовое окно")
        page = self.main_page
        if page._mode == "disk":
            # Пока окно скрыто, раскладка ещё не финальная. Показываем
            # его без перерисовки, доводим фокус на трек и только потом
            # открываем готовый кадр — без рывка после появления.
            self.setUpdatesEnabled(False)
            try:
                self.show()
                self.raise_()
                page.disk_page.settle_pending_focus(instant=True)
            finally:
                self.setUpdatesEnabled(True)
            self.repaint()
            return
        self.show()
        self.raise_()
        # Первый кадр рисуем сразу целиком, без «дорисовывания» на глазах.
        self.repaint()

    def _bootstrap(self) -> None:
        if self._startup_login_only:
            return
        token = self.settings.token
        if not token:
            self._start_guest()
            return
        self._restore_attempts = 0
        self._try_restore(token)

    def _start_guest(self) -> None:
        """Запуск без аккаунта: сразу офлайн-плеер и локальная музыка."""
        self._guest = True
        self._account_available = False
        self._main_started = True
        self.main_page.radio_page.set_guest_mode(True)
        self.stack.setCurrentWidget(self.main_page)
        self.main_page.show()
        self.main_page.start({"offline": True})
        self._show_tray()
        self._apply_account_gate()

    def _apply_account_gate(self) -> None:
        available = self._account_available and not self._guest
        radio = self.main_page.radio_page
        radio.set_account_available(available)
        radio.set_guest_mode(not available)
        if not available:
            self.main_page._prepare_guest_orbit()
        if not available and self.main_page._mode in {
            "likes",
            "search",
            "wave",
        }:
            self.main_page.switch_mode("disk")

    def _try_restore(self, token: str) -> None:
        self.stack.setCurrentWidget(self.main_page)
        self.main_page.show()
        self.auth_page.set_busy(True)
        run_task(
            self.service.restore,
            token,
            self.settings.offline_mode,
            on_done=self._enter_main,
            on_error=self._on_restore_error,
        )

    def _on_restore_error(self, message: str) -> None:
        self._restore_attempts += 1
        logger.warning(
            "Не удалось восстановить сессию (попытка %s): %s",
            self._restore_attempts,
            message,
        )
        token = self.settings.token
        if token and self._restore_attempts < 3:
            QTimer.singleShot(
                900, lambda: self._try_restore(token)
            )
            return
        self._restore_failed(message)

    # ------------------------------------------------------------------ auth

    def _begin_login(self) -> None:
        self.auth_page.set_busy(True)
        self.auth_page.set_error("")
        self.login_page.reset()
        self.stack.setCurrentWidget(self.login_page)

    def _on_login_cancelled(self) -> None:
        self.login_page.stop()
        self.auth_page.set_busy(False)
        self.auth_page.set_error("")
        if self._main_started:
            self.stack.setCurrentWidget(self.main_page)
        else:
            self.stack.setCurrentWidget(self.auth_page)

    def _on_login_logged_in(self, token: str, profile: dict) -> None:
        transition = self._begin_window_transition()
        self.settings.token = token
        self.settings.offline_mode = False
        self.auth_page.set_error("")
        self._enter_main(profile)
        self._end_window_transition_when(
            transition,
            ready=self._main_screen_ready,
            min_ms=160,
            timeout_ms=2200,
        )
        if (
            not self.settings.token_persisted
            or self.settings.last_save_error
        ):
            QTimer.singleShot(
                0,
                lambda: self.main_page._toast_top_error(
                    "Не удалось сохранить вход в конфигурацию. "
                    "После перезапуска может потребоваться войти снова."
                ),
            )

    def _enter_main(self, profile: dict) -> None:
        if self._main_started and not self._guest:
            return
        local_state = None
        if self.main_page._local_orbit_active and self.main_page._local_track is not None:
            local_state = (
                list(self.main_page._local_orbit_tracks),
                self.main_page._local_track,
                (
                    int(self.main_page.player.position)
                    if self.main_page.player.has_source
                    else int(self.main_page._local_position)
                ),
                self.main_page._disk_repeat_mode,
                self.main_page._local_orbit_folder,
                self.main_page._local_orbit_recursive,
                bool(self.main_page.player.is_playing),
            )
        if local_state is not None:
            # Вход в аккаунт не должен ставить локальную орбиту на паузу:
            # сохраняем её состояние и восстановим его после входа.
            self.main_page.save_playback_state()
        self._main_started = True
        self._guest = False
        self.main_page.radio_page.set_guest_mode(False)
        self._account_available = bool(
            self.settings.token
            or profile.get("name")
            or profile.get("email")
            or profile.get("login")
            or profile.get("uid")
        )
        self.service.cache_profile(profile)
        self.auth_page.set_busy(False)
        self.stack.setCurrentWidget(self.main_page)
        self.main_page.start(profile, quiet=self._deferred_show)
        self.main_page.switch_mode("wave")
        self._apply_account_gate()
        if local_state is not None:
            (
                tracks,
                track,
                position,
                repeat,
                folder,
                recursive,
                playing,
            ) = local_state
            # Отменяем отложенное восстановление из настроек: ниже
            # возвращаем именно то состояние, которое было на момент входа.
            self.main_page._pending_local_orbit_restore = False
            self.main_page._local_orbit_folder = folder
            self.main_page._local_orbit_recursive = recursive
            self.main_page._disk_repeat_mode = repeat
            self.main_page._start_local_orbit(
                tracks,
                start_track=track,
                start_at=position,
                paused=not playing,
            )
        self._show_tray()

    def _setup_tray(self) -> None:
        self.tray = QSystemTrayIcon(self.windowIcon(), self)
        self.tray.setToolTip("")
        menu = QMenu(self)
        menu.setWindowFlags(
            menu.windowFlags()
            | Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.NoDropShadowWindowHint
        )
        menu.setAttribute(
            Qt.WidgetAttribute.WA_TranslucentBackground, True
        )
        restore = menu.addAction("Развернуть")
        restore.triggered.connect(self._restore_from_tray)
        menu.addSeparator()
        self._tray_pause_action = menu.addAction("Пауза")
        self._tray_pause_action.triggered.connect(
            self.main_page.media_play_pause
        )
        next_track = menu.addAction("Следующий трек")
        next_track.triggered.connect(self.main_page.media_next)
        prev_track = menu.addAction("Предыдущий трек")
        prev_track.triggered.connect(self.main_page.media_prev)
        menu.addSeparator()
        quit_action = menu.addAction("Закрыть приложение")
        quit_action.triggered.connect(self._quit_from_tray)
        menu.aboutToShow.connect(self._update_tray_menu)
        self._tray_menu = menu
        self.tray.activated.connect(self._on_tray_activated)
        self._tray_hover_inside = False
        self._tray_wheel_hook = TrayWheelHook(
            lambda: self._tray_hook_rect
        )
        self._tray_rect_timer = QTimer(self)
        self._tray_rect_timer.setInterval(1500)
        self._tray_rect_timer.timeout.connect(self._update_tray_rect)
        self._tray_wheel_timer = QTimer(self)
        self._tray_wheel_timer.setInterval(50)
        self._tray_wheel_timer.timeout.connect(self._drain_tray_wheel)
        self._tray_hover_timer = QTimer(self)
        self._tray_hover_timer.setSingleShot(True)
        self._tray_hover_timer.setInterval(350)
        self._tray_hover_timer.timeout.connect(self._show_tray_mini)
        self._tray_hide_timer = QTimer(self)
        self._tray_hide_timer.setSingleShot(True)
        self._tray_hide_timer.setInterval(320)
        self._tray_hide_timer.timeout.connect(self._maybe_hide_tray_mini)
        self._tray_mini = TrayMiniPlayer(self.loader)
        self._tray_mini.prevRequested.connect(
            self.main_page.media_prev
        )
        self._tray_mini.playRequested.connect(
            self.main_page.media_play_pause
        )
        self._tray_mini.nextRequested.connect(
            self.main_page.media_next
        )
        self._tray_mini.hovered.connect(
            self._tray_hide_timer.stop
        )
        self._tray_mini.left.connect(self._schedule_tray_mini_hide)
        self.player.playingChanged.connect(
            lambda _playing: self._update_tray_mini()
        )

    def _show_tray(self) -> None:
        if not QSystemTrayIcon.isSystemTrayAvailable():
            return
        self.tray.show()
        self._update_tray_rect()
        self._tray_rect_timer.start()
        self._tray_wheel_timer.start()
        self._tray_wheel_hook.start()

    def _hide_tray(self) -> None:
        self._tray_rect_timer.stop()
        self._tray_wheel_timer.stop()
        self._tray_wheel_hook.stop()
        self._hide_tray_mini()
        self._tray_hover_inside = False
        self._tray_hook_rect = None
        self.tray.hide()

    def _restore_from_tray(self) -> None:
        self._hide_tray_mini()
        page = getattr(self, "main_page", None)
        if page is not None and page._mode == "disk":
            self.setUpdatesEnabled(False)
            try:
                self.showNormal()
                page.disk_page.settle_pending_focus(instant=True)
            finally:
                self.setUpdatesEnabled(True)
            self.repaint()
        else:
            self.showNormal()
        self.raise_()
        self.activateWindow()

    def _toggle_window_from_tray(self) -> None:
        if self.isVisible() and not self.isMinimized():
            self._hide_tray_mini()
            self.hide()
            return
        self._restore_from_tray()

    def _on_tray_activated(
        self, reason: QSystemTrayIcon.ActivationReason
    ) -> None:
        if reason == QSystemTrayIcon.ActivationReason.Context:
            self._show_tray_menu()
        elif reason == QSystemTrayIcon.ActivationReason.Trigger:
            self._toggle_window_from_tray()

    def _show_tray_menu(self) -> None:
        self._hide_tray_mini()
        menu = self._tray_menu
        self._update_tray_menu()
        menu.adjustSize()
        rect = self.tray.geometry()
        screen = QGuiApplication.screenAt(rect.center())
        if screen is None:
            screen = self.screen()
        if screen is not None:
            area = screen.availableGeometry()
        else:
            area = QApplication.primaryScreen().availableGeometry()
        x = rect.center().x() - menu.width() // 2
        y = rect.y() - menu.height() - 10
        if y < area.top() + 4:
            y = rect.y() + rect.height() + 10
        x = max(area.left() + 4, min(area.right() - menu.width() - 4, x))
        y = max(area.top() + 4, min(area.bottom() - menu.height() - 4, y))
        menu.exec(QPoint(x, y))

    def _update_tray_menu(self) -> None:
        playing = self.player.is_playing
        self._tray_pause_action.setText(
            "Пауза" if playing else "Воспроизвести"
        )

    def _update_tray_rect(self) -> None:
        if not self.tray.isVisible():
            self._tray_hook_rect = None
            return
        # Периодически пробуем поднять хук, если предыдущая установка
        # не удалась или поток завершился.
        self._tray_wheel_hook.start()
        rect = self.tray.geometry()
        if rect.isNull() or rect.width() <= 0 or rect.height() <= 0:
            self._tray_hook_rect = None
            return
        screen = QGuiApplication.screenAt(rect.center())
        if screen is None:
            screen = self.screen()
        if screen is None:
            self._tray_hook_rect = None
            return
        dpr = float(screen.devicePixelRatio() or 1.0)
        logical = screen.geometry()
        physical = monitor_physical_rects().get(
            screen.name().casefold()
        )
        if physical is not None:
            base_x = physical[0] + round(
                (rect.x() - logical.x()) * dpr
            )
            base_y = physical[1] + round(
                (rect.y() - logical.y()) * dpr
            )
        else:
            base_x = round(rect.x() * dpr)
            base_y = round(rect.y() * dpr)
        self._tray_hook_rect = (
            base_x,
            base_y,
            max(1, round(rect.width() * dpr)),
            max(1, round(rect.height() * dpr)),
        )

    def _drain_tray_wheel(self) -> None:
        self._check_tray_hover()
        total = 0
        while True:
            try:
                total += int(self._tray_wheel_hook.events.get_nowait())
            except queue.Empty:
                break
        if not total:
            return
        step = int(round(total / 120.0 * 5.0))
        if step == 0:
            step = 1 if total > 0 else -1
        slider = self.main_page.volume_slider
        slider.setValue(max(0, min(100, slider.value() + step)))

    def _check_tray_hover(self) -> None:
        rect = self.tray.geometry()
        inside = (
            self.tray.isVisible()
            and not rect.isNull()
            and rect.contains(QCursor.pos())
        )
        if inside == self._tray_hover_inside:
            return
        self._tray_hover_inside = inside
        if inside:
            self._tray_hide_timer.stop()
            if not self._tray_mini.isVisible():
                self._tray_hover_timer.start()
        else:
            self._tray_hover_timer.stop()
            if self._tray_mini.isVisible():
                self._schedule_tray_mini_hide()

    def _tray_mini_animated_enabled(self) -> bool:
        page = getattr(self, "main_page", None)
        settings = self.settings
        context = ""
        if page is not None:
            context = str(
                getattr(page, "_audio_context", None)
                or getattr(page, "_play_context", None)
                or ""
            )
        if context == "disk":
            return bool(settings.disk_animated_covers)
        if context == "local":
            return bool(
                settings.orbit_animated_covers
                or settings.disk_animated_covers
            )
        if context == "echo":
            return bool(settings.search_animated_covers)
        if context == "likes":
            return bool(settings.likes_animated_covers)
        if context == "wave":
            return bool(settings.orbit_animated_covers)
        tab = getattr(
            getattr(page, "radio_page", None), "_active_tab", "wave"
        )
        if tab == "likes":
            return bool(settings.likes_animated_covers)
        if tab == "search":
            return bool(settings.search_animated_covers)
        if tab == "disk":
            return bool(settings.disk_animated_covers)
        return bool(settings.orbit_animated_covers)

    def _update_tray_mini(self) -> None:
        track = (
            self.main_page._audio_track
            or self.main_page._current
        )
        animated = bool(
            track is not None and self._tray_mini_animated_enabled()
        )
        self._tray_mini.set_animated(animated)
        cover_size = self._tray_mini.cover_request_size()
        if track is not None:
            tray_cover = ""
            try:
                tray_cover = track_cover_url(track, cover_size) or ""
            except Exception:  # noqa: BLE001
                tray_cover = ""
            self._tray_mini.set_track(
                track_title(track),
                track_artists(track),
                tray_cover,
                cover_size,
            )
        else:
            self._tray_mini.set_track(
                "Ничего не играет", "", "", cover_size
            )
        self._tray_mini.set_playing(self.player.is_playing)

    def _show_tray_mini(self) -> None:
        if not self.tray.isVisible():
            return
        self._update_tray_mini()
        self._tray_mini.refresh_theme()
        rect = self.tray.geometry()
        screen = QGuiApplication.screenAt(rect.center())
        if screen is None:
            screen = self.screen()
        area = (
            screen.availableGeometry()
            if screen is not None
            else QApplication.primaryScreen().availableGeometry()
        )
        x = rect.center().x() - self._tray_mini.width() // 2
        y = rect.y() - self._tray_mini.height() - 10
        if y < area.top() + 4:
            y = rect.y() + rect.height() + 10
        x = max(
            area.left() + 4,
            min(area.right() - self._tray_mini.width() - 4, x),
        )
        y = max(
            area.top() + 4,
            min(area.bottom() - self._tray_mini.height() - 4, y),
        )
        self._tray_mini.move(x, y)
        self._tray_mini.show()
        self._tray_mini.raise_()

    def _schedule_tray_mini_hide(self) -> None:
        if self._tray_mini.isVisible():
            self._tray_hide_timer.start()

    def _maybe_hide_tray_mini(self) -> None:
        if self._tray_mini.underMouse():
            return
        self._hide_tray_mini()

    def _hide_tray_mini(self) -> None:
        self._tray_hover_timer.stop()
        self._tray_hide_timer.stop()
        self._tray_mini.hide()

    def _quit_from_tray(self) -> None:
        self._allow_close = True
        self.close()

    def _restore_failed(self, message: str) -> None:
        # Не стираем токен из-за временной сетевой ошибки: иначе приложение
        # молча выкидывает пользователя из аккаунта. Токен сбросится только
        # при явном выходе или новом входе.
        self.auth_page.set_busy(False)
        self.auth_page.set_error(message)
        self.stack.setCurrentWidget(self.auth_page)
        self._reveal_startup()

    def _logout(self) -> None:
        token = self._begin_window_transition()
        self._main_started = False
        self._guest = False
        self._account_available = False
        self._hide_tray()
        self.settings.token = None
        self.settings.wave_seed_id = 0
        self.settings.wave_seed_title = ""
        self.settings.wave_mode = "track"
        self.settings.wave_artist_id = 0
        self.settings.set_pinned_waves([])
        self.player.stop()
        self.service.logout()
        self.main_page.reset()
        self.main_page.prepare_fresh_account()
        self.auth_page.set_busy(False)
        self.auth_page.set_error("")
        self._start_guest()
        self._end_window_transition_when(
            token,
            ready=self._disk_screen_ready,
            min_ms=160,
            timeout_ms=1400,
        )

    # ------------------------------------------------------------------ close

    def closeEvent(self, event) -> None:  # noqa: N802
        if (
            not self._allow_close
            and self.player.is_playing
            and self.tray.isVisible()
        ):
            event.ignore()
            self._hide_tray_mini()
            self.hide()
            return
        self._hide_tray()
        self.main_page.save_playback_state()
        self.main_page.begin_close()
        threading.Thread(target=self._force_exit_later, daemon=True).start()
        self._unregister_media_keys()
        self.settings.volume = self.main_page.volume_slider.value()
        self.player.stop()
        self.loader.cleanup()
        shutdown_tasks()
        super().closeEvent(event)

    @staticmethod
    def _force_exit_later() -> None:
        time.sleep(3.0)
        os._exit(0)
