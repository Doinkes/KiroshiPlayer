"""Экран «Орбита»: конверт, крупный плеер и перемотка."""

from __future__ import annotations

import math
import time
from dataclasses import dataclass

from PySide6.QtCore import (
    QEasingCurve,
    QEvent,
    QPoint,
    QPointF,
    QRect,
    QRectF,
    QSize,
    Qt,
    QTimer,
    Signal,
)
from PySide6.QtGui import (
    QColor,
    QCursor,
    QFont,
    QImage,
    QLinearGradient,
    QPainter,
    QPainterPath,
    QPen,
    QPixmap,
    QRadialGradient,
    QRegion,
)
from PySide6.QtWidgets import (
    QApplication,
    QFrame,
    QGraphicsOpacityEffect,
    QHBoxLayout,
    QLabel,
    QMenu,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
    QWidgetAction,
)

from app.animation_rate import FrameAnimation
from app.covers import CoverLoader, CoverView
from app.service import (
    Track,
    format_duration,
    track_album,
    track_artists,
    track_title,
)
from app.ui.pinned_waves import BEAD_SIZE, PinnedWaves
from app.ui.theme import is_light, restyle
from app.ui.timer_panel import TimerPanel
from app.ui.widgets import (
    AvatarButton,
    ClickableLabel,
    DownloadIndicator,
    FlowLayout,
    LazyTileGrid,
    NavPill,
    PlayingBars,
    RoundButton,
    RoundedScrollBar,
    RowPlayGlyph,
    SearchLineEdit,
    SeekSlider,
    SmoothWheelScroller,
    TitleTooltip,
    TrackList,
    add_tile_size_submenu,
    cover_url,
    format_speed,
    resolved_tile_metrics,
)


@dataclass
class RadioSpacing:
    """Фиксированные отступы экрана «Орбита» (пиксели)."""

    top: int = 52
    cover_title: int = 52
    title_artist: int = 12
    artist_buttons: int = 100
    buttons_speed: int = 18
    speed_seek: int = 28
    seek_bottom: int = 26


def _track_word(count: int) -> str:
    count = int(count)
    if count % 10 == 1 and count % 100 != 11:
        return "трек"
    if 2 <= count % 10 <= 4 and not 12 <= count % 100 <= 14:
        return "трека"
    return "треков"


TILE_MIN = 150
TILE_TARGET = 220
TILE_MAX = 420
TILE_SPACING = 14
TILE_INSET = 74


def wrapped_tile_metrics(
    width: int, target: int = TILE_TARGET
) -> tuple[int, int]:
    """Единая сетка плиток: заполняет ряд при разных пресетах."""
    return resolved_tile_metrics(width, target, gap=TILE_SPACING)


def _playlist_key(playlist: dict) -> str:
    album_id = int(playlist.get("album_id") or 0)
    if album_id > 0:
        return f"album:{album_id}"
    uuid = str(playlist.get("uuid") or playlist.get("id") or "").strip()
    if uuid:
        return f"uuid:{uuid}"
    return f"title:{str(playlist.get('title') or '').strip()}"


def _plural_word(count: int, one: str, few: str, many: str) -> str:
    count = abs(int(count))
    if count % 10 == 1 and count % 100 != 11:
        return one
    if 2 <= count % 10 <= 4 and not 12 <= count % 100 <= 14:
        return few
    return many


class PlaylistTile(QWidget):
    """Квадратная плитка плейлиста жанра — как плитка альбома."""

    clicked = Signal(object)

    MIN_SIDE = 120
    MAX_SIDE = TILE_MAX

    def __init__(
        self,
        loader: CoverLoader,
        playlist: dict,
        parent: QWidget | None = None,
        title_top: int = 10,
    ) -> None:
        super().__init__(parent)
        self._playlist = dict(playlist)
        self.playlist_key = _playlist_key(self._playlist)
        self._width = 170
        self._animated_covers = False
        self._playback_active = False
        self._playback_playing = False
        self.setObjectName("albumCard")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFixedWidth(self._width)
        self.setSizePolicy(
            QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed
        )
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)

        self.holder = QWidget(self)
        self.holder.setAttribute(
            Qt.WidgetAttribute.WA_TransparentForMouseEvents, True
        )
        self.cover = CoverView(loader, self._cover_side(), 14, self.holder)
        self.cover.setAttribute(
            Qt.WidgetAttribute.WA_TransparentForMouseEvents, True
        )
        self.holder.setFixedSize(self._width, self._width)
        self.play_bars = PlayingBars(self.cover)
        self._place_cover(False)
        self.cover.set_url(str(playlist.get("cover") or ""), "400x400")
        layout.addWidget(self.holder, 0, Qt.AlignmentFlag.AlignHCenter)

        text = QWidget(self)
        text.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        text_layout = QVBoxLayout(text)
        text_layout.setContentsMargins(10, max(0, int(title_top)), 10, 6)
        text_layout.setSpacing(6)
        title = QLabel(
            str(playlist.get("title") or "Плейлист"), text
        )
        title.setObjectName("albumCardTitle")
        title.setWordWrap(True)
        title.setAttribute(
            Qt.WidgetAttribute.WA_TransparentForMouseEvents, True
        )
        count = int(playlist.get("tracks") or 0)
        meta = QLabel(
            f"{count} {_track_word(count)}" if count else "", text
        )
        meta.setObjectName("albumCardMeta")
        meta.setAttribute(
            Qt.WidgetAttribute.WA_TransparentForMouseEvents, True
        )
        text_layout.addWidget(title)
        text_layout.addWidget(meta)
        layout.addWidget(text)

    def _cover_side(self, hover: bool = False) -> int:
        # Рамка вокруг обложки постоянная, как в «Проводнике».
        side = self._width - 20
        return max(64, side)

    def set_tile_width(self, width: int) -> None:
        width = max(self.MIN_SIDE, min(self.MAX_SIDE, int(width)))
        if width == self._width:
            return
        self._width = width
        self.setFixedWidth(width)
        self.holder.setFixedSize(width, width)
        self._place_cover(False)

    def _place_cover(self, hover: bool) -> None:
        side = self._cover_side(hover)
        self.cover.setFixedSize(side, side)
        self.cover.move(
            (self._width - side) // 2, (self._width - side) // 2
        )
        self.play_bars.move(
            (side - self.play_bars.width()) // 2,
            (side - self.play_bars.height()) // 2,
        )
        self.play_bars.raise_()

    def set_animated(self, animated: bool) -> None:
        self._animated_covers = bool(animated)
        self.cover.set_animated_mode(
            "case" if self._animated_covers else None
        )
        active_now = self._playback_active and self._playback_playing
        self.cover.set_spinning(active_now)
        self.play_bars.set_active(active_now and not self._animated_covers)

    def set_playback(self, active: bool, playing: bool) -> None:
        self._playback_active = bool(active)
        self._playback_playing = bool(playing)
        active_now = self._playback_active and self._playback_playing
        self.play_bars.set_active(active_now and not self._animated_covers)
        self.cover.set_spinning(active_now)

    def enterEvent(self, event) -> None:  # noqa: N802, ANN001
        self._place_cover(True)
        super().enterEvent(event)

    def leaveEvent(self, event) -> None:  # noqa: N802, ANN001
        self._place_cover(False)
        super().leaveEvent(event)

    def mousePressEvent(self, event) -> None:  # noqa: N802, ANN001
        if event.button() == Qt.MouseButton.LeftButton:
            event.accept()
            self.clicked.emit(dict(self._playlist))
            return
        super().mousePressEvent(event)


class EchoTrackTile(QWidget):
    """Плитка трека внутри плейлиста «Поиска»."""

    clicked = Signal(object)

    def __init__(
        self,
        loader: CoverLoader,
        track: Track,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._track = track
        self._width = 170
        self._current = False
        self._playing = False
        self._animated_covers = False
        self.setObjectName("trackCoverCard")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFixedWidth(self._width)
        self.setFixedHeight(self._width + 74)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        self.cover_holder = QWidget(self)
        self.cover_holder.setAttribute(
            Qt.WidgetAttribute.WA_TransparentForMouseEvents, True
        )
        self.cover = CoverView(loader, 150, 14, self.cover_holder)
        self.cover.setAttribute(
            Qt.WidgetAttribute.WA_TransparentForMouseEvents, True
        )
        self.cover.set_url(cover_url(track, "300x300"), "300x300")
        self.play_glyph = RowPlayGlyph(self.cover)
        self._place_cover(False)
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
        title = QLabel(track_title(track), text)
        title.setObjectName("albumCardTitle")
        self.title_label = title
        meta = QLabel(track_artists(track), text)
        meta.setObjectName("albumCardMeta")
        for label in (title, meta):
            label.setAttribute(
                Qt.WidgetAttribute.WA_TransparentForMouseEvents, True
            )
        text_layout.addWidget(title)
        text_layout.addWidget(meta)
        layout.addWidget(text)
        TitleTooltip(
            self,
            text,
            title,
            track_title(track),
            lambda: self.clicked.emit(self._track),
        )
        self._sync_play_glyph()

    def _cover_side(self, hover: bool = False) -> int:
        # Обложка не меняет размер при наведении.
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

    def set_animated(self, animated: bool) -> None:
        self._animated_covers = bool(animated)
        self.cover.set_animated_mode(
            "disc" if self._animated_covers else None
        )
        self._sync_play_glyph()

    def _sync_play_glyph(self) -> None:
        self.cover.set_spinning(self._current and self._playing)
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
        restyle(self)
        self._sync_play_glyph()

    def set_playing(self, playing: bool) -> None:
        self._playing = bool(playing)
        self._sync_play_glyph()

    def enterEvent(self, event) -> None:  # noqa: N802, ANN001
        self._place_cover(True)
        self._sync_play_glyph()
        super().enterEvent(event)

    def leaveEvent(self, event) -> None:  # noqa: N802, ANN001
        self._place_cover(False)
        self._sync_play_glyph()
        super().leaveEvent(event)

    def mousePressEvent(self, event) -> None:  # noqa: N802, ANN001
        if event.button() == Qt.MouseButton.LeftButton:
            event.accept()
            self.clicked.emit(self._track)
            return
        super().mousePressEvent(event)


class EchoTrackTiles(QWidget):
    """Сетка плиток треков для плейлиста «Поиска»."""

    playRequested = Signal(object)

    def __init__(
        self, loader: CoverLoader, parent: QWidget | None = None
    ) -> None:
        super().__init__(parent)
        self._loader = loader
        self._tracks: list[Track] = []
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
            gap=TILE_SPACING,
            scroll_name="echoTrackTilesScroll",
            content_name="echoTrackTilesContent",
            always_on=True,
        )
        self.scroll = self.grid_view.scroll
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
        return list(self._tracks)

    def set_tracks(self, tracks, liked_callback=None) -> None:
        self._tracks = list(tracks or [])
        self.grid_view.set_items(
            self._tracks, self._make_tile, reset_scroll=True
        )
        self.set_playing(self._current_id)

    def clear_tracks(self) -> None:
        self.set_tracks([], None)

    def _make_tile(self, track, parent: QWidget) -> EchoTrackTile:
        tile = EchoTrackTile(self._loader, track, parent)
        tile.clicked.connect(self.playRequested.emit)
        tile.set_animated(self._animated_covers)
        tile.set_current(
            self._current_id is not None
            and int(track.id) == self._current_id
        )
        tile.set_playing(self._playing)
        return tile

    def set_playing(self, track_id: int | None) -> None:
        self._current_id = None if track_id is None else int(track_id)
        for index, card in self.grid_view.cards.items():
            if 0 <= index < len(self._tracks):
                track = self._tracks[index]
                card.set_current(
                    self._current_id is not None
                    and int(track.id) == self._current_id
                )
                card.set_playing(self._playing)

    def set_play_state(self, playing: bool) -> None:
        self._playing = bool(playing)
        for index, card in self.grid_view.cards.items():
            if 0 <= index < len(self._tracks):
                track = self._tracks[index]
                card.set_current(
                    self._current_id is not None
                    and int(track.id) == self._current_id
                )
                card.set_playing(self._playing)

    def scroll_to_track(
        self, track_id: int, animated: bool = True
    ) -> None:
        ids = [int(track.id) for track in self._tracks]
        try:
            index = ids.index(int(track_id))
        except ValueError:
            return
        self.grid_view.scroll_to_index(index, animated=animated)

    def set_tile_target(self, target: int) -> None:
        self.grid_view.set_tile_target(target)


class PlaylistGrid(QWidget):
    """Сетка квадратных плиток плейлистов с прокруткой."""

    selected = Signal(object)

    def __init__(self, loader: CoverLoader, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._loader = loader
        self._playlists: list[dict] = []
        self._playback_keys: set[str] = set()
        self._playing = False
        self._animated_covers = False

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 2, 0, 0)
        layout.setSpacing(0)
        self.grid_view = LazyTileGrid(
            self,
            left_inset=0,
            right_inset=8,
            gap=TILE_SPACING,
            scroll_name="echoPlaylistsScroll",
            content_name="echoPlaylistsContent",
            always_on=True,
        )
        self.scroll = self.grid_view.scroll
        layout.addWidget(self.grid_view)
        self.scroll.hide()

    @property
    def animated_covers(self) -> bool:
        return self._animated_covers

    def set_animated_covers(self, animated: bool) -> None:
        animated = bool(animated)
        self._animated_covers = animated
        for card in self.grid_view.materialized_cards():
            card.set_animated(animated)

    @property
    def count(self) -> int:
        return len(self._playlists)

    def clear(self) -> None:
        self._playlists = []
        self.grid_view.clear()
        self.scroll.hide()

    def set_playlists(self, playlists: list[dict]) -> None:
        self._playlists = [
            dict(item) for item in playlists or [] if isinstance(item, dict)
        ]
        self.grid_view.set_items(
            self._playlists, self._make_tile, reset_scroll=True
        )
        self.scroll.setVisible(bool(self._playlists))

    def set_tile_target(self, target: int) -> None:
        self.grid_view.set_tile_target(target)

    def _make_tile(
        self, playlist: dict, parent: QWidget
    ) -> PlaylistTile:
        tile = PlaylistTile(
            self._loader,
            playlist,
            parent,
            title_top=7,
        )
        tile.clicked.connect(self.selected.emit)
        tile.set_animated(self._animated_covers)
        tile.set_playback(
            tile.playlist_key in self._playback_keys, self._playing
        )
        return tile

    def set_playback(self, keys: set[str], playing: bool) -> None:
        self._playback_keys = set(keys or ())
        self._playing = bool(playing)
        for index, tile in self.grid_view.cards.items():
            if 0 <= index < len(self._playlists):
                tile.set_playback(
                    tile.playlist_key in self._playback_keys,
                    self._playing,
                )

    def center_playlist(
        self, key: str, animated: bool = False
    ) -> None:
        if not key:
            return
        for index, playlist in enumerate(self._playlists):
            if _playlist_key(playlist) == key:
                self.grid_view.scroll_to_index(index, animated=animated)
                return


class PlaylistRail(QWidget):
    """Сетка крупных плиток подборок: 2 и более ряда по ширине."""

    selected = Signal(object)

    SPACING = TILE_SPACING

    def __init__(self, loader: CoverLoader, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._loader = loader
        self._playlists: list[dict] = []
        self._tiles: list[PlaylistTile] = []
        self._playback_keys: set[str] = set()
        self._playing = False
        self._animated_covers = False
        self._columns = 0
        self._tile_width = 0
        self._tile_target = TILE_TARGET
        self._layout_timer = QTimer(self)
        self._layout_timer.setSingleShot(True)
        self._layout_timer.setInterval(500)
        self._layout_timer.timeout.connect(self._rebuild)
        self.flow = FlowLayout(self, margin=0, spacing=self.SPACING)

    @property
    def animated_covers(self) -> bool:
        return self._animated_covers

    def set_animated_covers(self, animated: bool) -> None:
        animated = bool(animated)
        self._animated_covers = animated
        for tile in self._tiles:
            tile.set_animated(animated)

    @property
    def count(self) -> int:
        return len(self._tiles)

    def _metrics(self) -> tuple[int, int]:
        width = self.width()
        if width < 200:
            window = self.window()
            if window is not None:
                width = max(200, window.width() - TILE_INSET)
        return wrapped_tile_metrics(width, self._tile_target)

    def set_tile_target(self, target: int) -> None:
        target = max(TILE_MIN, min(TILE_MAX, int(target)))
        if target == self._tile_target:
            return
        self._tile_target = target
        self._rebuild(force=True)

    def clear(self) -> None:
        while self.flow.count():
            item = self.flow.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.deleteLater()
        self._tiles = []
        self._columns = 0
        self._tile_width = 0

    def set_playlists(self, playlists: list[dict]) -> None:
        self._playlists = [
            dict(item) for item in playlists or [] if isinstance(item, dict)
        ]
        self._rebuild(force=True)

    def _rebuild(self, force: bool = False) -> None:
        if not self._playlists:
            self.clear()
            self.setFixedHeight(0)
            return
        columns, tile_width = self._metrics()
        if (
            force
            or columns != self._columns
            or tile_width != self._tile_width
            or len(self._tiles) != len(self._playlists)
        ):
            self.clear()
            tile_height = tile_width + 74
            for playlist in self._playlists:
                tile = PlaylistTile(self._loader, playlist, self)
                tile.set_animated(self._animated_covers)
                tile.set_tile_width(tile_width)
                tile.setFixedHeight(tile_height)
                tile.clicked.connect(self.selected.emit)
                tile.set_playback(
                    tile.playlist_key in self._playback_keys,
                    self._playing,
                )
                self.flow.addWidget(tile)
                self._tiles.append(tile)
            self._columns = columns
            self._tile_width = tile_width
            rows = (len(self._tiles) + columns - 1) // columns
            self.setFixedHeight(
                rows * tile_height + max(0, rows - 1) * self.SPACING
            )
        self.flow.activate()

    def set_playback(self, keys: set[str], playing: bool) -> None:
        self._playback_keys = set(keys or ())
        self._playing = bool(playing)
        for tile in self._tiles:
            tile.set_playback(
                tile.playlist_key in self._playback_keys,
                self._playing,
            )

    def tile_for_key(self, key: str) -> PlaylistTile | None:
        for tile in self._tiles:
            if tile.playlist_key == key:
                return tile
        return None

    def resizeEvent(self, event) -> None:  # noqa: N802, ANN001
        super().resizeEvent(event)
        if self._playlists:
            self._layout_timer.start()


class CategoryTile(QPushButton):
    """Цветная карточка категории в духе жанровых подборок Яндекса."""

    PALETTES = (
        ("#4B2ED6", "#7A52FF"),
        ("#B03166", "#EC5F92"),
        ("#0D7C82", "#2FC4B2"),
        ("#A86200", "#F2B93B"),
        ("#2D5FBF", "#5E9CFF"),
        ("#7A2FA8", "#C86BFF"),
    )

    def __init__(
        self,
        title: str,
        subtitle: str,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._title = str(title or "")
        self._subtitle = str(subtitle or "")
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setFixedSize(214, 92)

    def paintEvent(self, event) -> None:  # noqa: N802, ANN001
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        rect = QRectF(1, 1, self.width() - 2, self.height() - 2)
        path = QPainterPath()
        path.addRoundedRect(rect, 16, 16)
        first, second = self.PALETTES[
            sum(ord(char) for char in self._title) % len(self.PALETTES)
        ]
        gradient = QLinearGradient(rect.topLeft(), rect.bottomRight())
        gradient.setColorAt(0.0, QColor(first))
        gradient.setColorAt(1.0, QColor(second))
        painter.fillPath(path, gradient)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(255, 255, 255, 20))
        painter.drawEllipse(
            QRectF(rect.right() - 66, rect.top() - 24, 110, 110)
        )
        painter.drawEllipse(
            QRectF(rect.right() - 10, rect.bottom() - 46, 70, 70)
        )
        title_font = QFont(self.font())
        title_font.setPixelSize(19)
        title_font.setWeight(QFont.Weight.Bold)
        painter.setFont(title_font)
        painter.setPen(QColor("#FFFFFF"))
        painter.drawText(
            QRectF(18, 19, rect.width() - 36, 28),
            Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
            self._title,
        )
        subtitle_font = QFont(self.font())
        subtitle_font.setPixelSize(12)
        subtitle_font.setWeight(QFont.Weight.Medium)
        painter.setFont(subtitle_font)
        painter.setPen(QColor(255, 255, 255, 200))
        painter.drawText(
            QRectF(18, 50, rect.width() - 36, 20),
            Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
            self._subtitle,
        )
        if self.underMouse():
            painter.setPen(QPen(QColor(255, 255, 255, 80), 1.0))
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawPath(path)
        painter.end()


class EchoHero(QWidget):
    """Крупная сезонная карточка «Осенняя» / «Зимняя» и т. д."""

    clicked = Signal(object)

    def __init__(self, loader: CoverLoader, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.playlist_key = ""
        self._playlist: dict | None = None
        self._animated_covers = False
        self._playback_active = False
        self._playback_playing = False
        self.setObjectName("echoHeroCard")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFixedHeight(184)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(18, 18, 22, 18)
        layout.setSpacing(20)
        self.cover = CoverView(loader, 148, 16, self)
        self.cover.setAttribute(
            Qt.WidgetAttribute.WA_TransparentForMouseEvents, True
        )
        self.play_bars = PlayingBars(self.cover)
        self.play_bars.move(57, 57)
        layout.addWidget(self.cover, 0, Qt.AlignmentFlag.AlignVCenter)
        text = QVBoxLayout()
        text.setContentsMargins(0, 0, 0, 0)
        text.setSpacing(4)
        self.eyebrow = QLabel("СЕЗОННАЯ ПОДБОРКА", self)
        self.eyebrow.setObjectName("echoHeroEyebrow")
        self.title = QLabel("", self)
        self.title.setObjectName("echoHeroTitle")
        self.subtitle = QLabel("", self)
        self.subtitle.setObjectName("echoHeroSubtitle")
        self.meta = QLabel("", self)
        self.meta.setObjectName("echoHeroMeta")
        self.action = QLabel("Слушать", self)
        self.action.setObjectName("echoHeroAction")
        self.action.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.action.setFixedHeight(30)
        for label in (
            self.eyebrow,
            self.title,
            self.subtitle,
            self.meta,
            self.action,
        ):
            label.setAttribute(
                Qt.WidgetAttribute.WA_TransparentForMouseEvents, True
            )
        text.addStretch(1)
        text.addWidget(self.eyebrow)
        text.addWidget(self.title)
        text.addWidget(self.subtitle)
        text.addWidget(self.meta)
        text.addSpacing(8)
        text.addWidget(self.action, 0, Qt.AlignmentFlag.AlignLeft)
        text.addStretch(1)
        layout.addLayout(text, 1)

    def set_playlist(self, title: str, playlist: dict) -> None:
        self._playlist = dict(playlist or {})
        self.playlist_key = _playlist_key(self._playlist)
        self.title.setText(str(title or "Подборка"))
        subtitle = str(self._playlist.get("title") or "")
        if subtitle and subtitle.casefold() != self.title.text().casefold():
            self.subtitle.setText(subtitle)
        else:
            self.subtitle.setText("Свежая подборка этого сезона")
        count = int(self._playlist.get("tracks") or 0)
        self.meta.setText(
            f"{count} {_track_word(count)} · Плейлист"
            if count
            else "Плейлист"
        )
        self.cover.set_url(str(self._playlist.get("cover") or ""), "400x400")

    def set_animated(self, animated: bool) -> None:
        self._animated_covers = bool(animated)
        self.cover.set_animated_mode(
            "case" if self._animated_covers else None
        )
        active_now = self._playback_active and self._playback_playing
        self.cover.set_spinning(active_now)
        self.play_bars.set_active(active_now and not self._animated_covers)

    def set_playback(self, active: bool, playing: bool) -> None:
        self._playback_active = bool(active)
        self._playback_playing = bool(playing)
        active_now = self._playback_active and self._playback_playing
        self.play_bars.set_active(active_now and not self._animated_covers)
        self.cover.set_spinning(active_now)

    def mousePressEvent(self, event) -> None:  # noqa: N802, ANN001
        if (
            event.button() == Qt.MouseButton.LeftButton
            and self._playlist is not None
        ):
            event.accept()
            self.clicked.emit(dict(self._playlist))
            return
        super().mousePressEvent(event)


class GapSpacer(QWidget):
    """Вертикальный зазор с плавным изменением высоты."""

    def __init__(
        self,
        minimum: int,
        maximum: int,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._minimum = minimum
        self._maximum = maximum
        self.setFixedHeight(minimum)
        self.setSizePolicy(
            QSizePolicy.Policy.Preferred,
            QSizePolicy.Policy.Fixed,
        )

    def set_ratio(self, ratio: float) -> None:
        height = int(
            round(
                self._minimum
                + (self._maximum - self._minimum) * ratio
            )
        )
        if height != self.height():
            self.setFixedHeight(max(1, height))


# Кнопки качества и эквалайзера временно убраны из интерфейса.
# Функционал оставлен: достаточно включить флаг, чтобы вернуть панель.
SOUND_EXTRA_ENABLED = False

QUALITY_ITEMS: tuple[tuple[str, str], ...] = (
    ("hi-res", "Максимальное"),
    ("mid", "Среднее"),
    ("low", "Низкое"),
)

EQ_PRESETS: tuple[str, ...] = (
    "Плоский",
    "Поп",
    "Рок",
    "Джаз",
    "Классика",
    "Вокал",
    "Басы",
)


class SoundPopup(QFrame):
    """Список пресетов/качества: плавно выкатывается снизу вверх."""

    itemChosen = Signal(str)
    closed = Signal()
    SLIDE = 14

    def __init__(self, parent: QWidget) -> None:
        super().__init__(parent)
        self.setObjectName("soundPopup")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self._layout = QVBoxLayout(self)
        self._layout.setContentsMargins(6, 6, 6, 6)
        self._layout.setSpacing(2)
        self.header = QLabel("", self)
        self.header.setObjectName("soundPopupHeader")
        self._layout.addWidget(self.header)
        self.separator = QFrame(self)
        self.separator.setObjectName("soundPopupSep")
        self.separator.setFixedHeight(1)
        self._layout.addWidget(self.separator)
        self._buttons: list[QPushButton] = []
        self._effect = QGraphicsOpacityEffect(self)
        self._effect.setOpacity(0.0)
        self.setGraphicsEffect(self._effect)
        self._anim = FrameAnimation(self)
        self._anim.setDuration(110)
        self._anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        self._anim.valueChanged.connect(self._apply_progress)
        self._anim.finished.connect(self._on_finished)
        self._progress = 0.0
        self._final_top = 0
        self._closing = False
        self._final_top = 0
        self.setMinimumWidth(120)
        self.hide()

    def set_items(
        self,
        title: str,
        entries: tuple[tuple[str, str], ...],
        current: str,
        enabled: bool = True,
    ) -> None:
        self.header.setText(title)
        for button in self._buttons:
            self._layout.removeWidget(button)
            button.deleteLater()
        self._buttons.clear()
        for key, label in entries:
            button = QPushButton(label, self)
            button.setObjectName("soundPopupItem")
            button.setCursor(
                Qt.CursorShape.PointingHandCursor
                if enabled
                else Qt.CursorShape.ArrowCursor
            )
            button.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            button.setEnabled(enabled)
            if enabled:
                button.setProperty("active", key == current)
                button.clicked.connect(
                    lambda _checked=False, value=key: (
                        self.itemChosen.emit(value)
                    )
                )
            button.ensurePolished()
            self._layout.addWidget(button)
            self._buttons.append(button)
            button.show()
        self._layout.activate()
        self.adjustSize()

    def open_at(self, x: int, y: int) -> None:
        self._anim.stop()
        self._closing = False
        self.adjustSize()
        self._final_top = y
        self._progress = 0.0
        self.setGeometry(x, y + self.SLIDE, self.width(), self.height())
        self._effect.setOpacity(0.0)
        self.show()
        self.raise_()
        self._anim.setStartValue(0.0)
        self._anim.setEndValue(1.0)
        self._anim.start()

    def close_animated(self) -> None:
        if not self.isVisible():
            return
        self._closing = True
        self._anim.stop()
        self._anim.setStartValue(self._progress)
        self._anim.setEndValue(0.0)
        self._anim.start()

    def hide_now(self) -> None:
        """Мгновенно убирает список, если курсор ушёл на динамик."""
        self._anim.stop()
        self._closing = False
        self._progress = 0.0
        self._effect.setOpacity(0.0)
        self.hide()

    def _apply_progress(self, value) -> None:  # noqa: ANN001
        self._progress = float(value)
        self._effect.setOpacity(self._progress)
        self.move(
            self.x(),
            self._final_top
            + int(round((1.0 - self._progress) * self.SLIDE)),
        )

    def _on_finished(self) -> None:
        if self._closing:
            self._closing = False
            self.hide()
            self.closed.emit()

    def is_closing(self) -> bool:
        return self._closing

    def global_contains(self, pos: QPoint) -> bool:
        return self.isVisible() and self.rect().contains(
            self.mapFromGlobal(pos)
        )

    def item_at(self, pos: QPoint) -> bool:
        return isinstance(self.childAt(pos), QPushButton)


class RadioPage(QWidget):
    playPauseRequested = Signal()
    nextRequested = Signal()
    prevRequested = Signal()
    likeRequested = Signal(bool)
    dislikeRequested = Signal()
    seekRequested = Signal(int)
    logoutRequested = Signal()
    downloadsRequested = Signal()
    albumBackRequested = Signal()
    albumsBackRequested = Signal()
    volumeChanged = Signal(int)
    qualityChanged = Signal(str)
    speedChanged = Signal(float)
    downloadRequested = Signal()
    albumRequested = Signal()
    allAlbumsRequested = Signal(int)
    albumDownloadRequested = Signal()
    allAlbumsDownloadRequested = Signal()
    downloadAllRequested = Signal()
    downloadPauseRequested = Signal()
    downloadCancelRequested = Signal()
    searchTilesChanged = Signal(bool)
    searchTileSizeChanged = Signal(int)
    searchAnimatedCoversChanged = Signal(bool)
    orbitAnimatedCoversChanged = Signal(bool)
    localFolderOrbitRequested = Signal(bool)
    localBookmarkRequested = Signal()
    bookmarkRequested = Signal()
    seedWaveRequested = Signal()
    orbitShuffleRequested = Signal()
    pinWaveRequested = Signal()
    artistOnlyRequested = Signal(object, int)
    artistRadioRequested = Signal(object, int)
    pinnedActivateRequested = Signal(int)
    pinnedArtistOnlyRequested = Signal(int)
    pinnedArtistRadioRequested = Signal(int)
    pinnedTrackWaveRequested = Signal(int)
    pinnedAlbumRequested = Signal(int)
    pinnedAlbumsRequested = Signal(int)
    pinnedRemoveRequested = Signal(int)
    pinnedRemoveAllRequested = Signal()
    shareTrackRequested = Signal()
    seedWaveCloseRequested = Signal()
    waveRefreshRequested = Signal()
    settingsRequested = Signal()
    offlineModeToggled = Signal(bool)
    tabRequested = Signal(str)
    searchRequested = Signal(str)
    catalogRequested = Signal()
    genreRequested = Signal(str)
    playlistRequested = Signal(object)
    playlistBackRequested = Signal()
    repeatToggled = Signal(bool)
    repeatModeChanged = Signal(str)
    timerToggleRequested = Signal()
    timerStartRequested = Signal(str, int, str)
    timerCancelRequested = Signal()
    interacted = Signal()

    def __init__(
        self,
        loader: CoverLoader,
        parent: QWidget | None = None,
        spacing: RadioSpacing | None = None,
    ) -> None:
        super().__init__(parent)
        self.spacing = spacing or RadioSpacing()
        self.setObjectName("radioPage")
        # paintEvent всегда закрашивает весь прямоугольник — можно не
        # стирать фон системным цветом при каждом изменении размера.
        self.setAttribute(Qt.WidgetAttribute.WA_OpaquePaintEvent, True)
        self._loader = loader
        self._track: Track | None = None
        self._track_id: int | None = None
        self._track_downloaded = False
        self._liked = False
        self._playing = False
        self._loading = False
        self._seeking = False
        self._profile: dict = {}
        self._avatar_key = ""
        self._cover_url_current = ""
        self._ambient_colors: list[QColor] = []
        self._gaps: list[GapSpacer] = []
        self._seed_title: str | None = None
        self._title_text = "Орбита"
        self._artist_text = "Персональный поток треков"
        self._resize_repaint_pending = False
        self._search_tile_target = TILE_TARGET
        self._search_animated_covers = False
        self._orbit_animated_covers = False
        self._cover_menu_open = False
        self._position = 0
        self._duration = 0
        self._show_remaining = False

        layout = QVBoxLayout(self)
        layout.setContentsMargins(28, 16, 28, 0)
        layout.setSpacing(0)
        self._page_layout = layout

        top = QHBoxLayout()
        top.setSpacing(10)
        self.back_button = RoundButton(
            "back", 44, "Назад", style="bare", parent=self
        )
        self.back_button.clicked.connect(self._on_global_back)
        self.back_button.hide()
        top.addWidget(
            self._lowered(self.back_button, 6), 0, Qt.AlignmentFlag.AlignVCenter
        )
        self.nav_widget = QWidget(self)
        self.nav_widget.setAttribute(
            Qt.WidgetAttribute.WA_TranslucentBackground, True
        )
        self.nav_widget.setFixedHeight(50)
        self.tab_search = NavPill(
            "search",
            "Поиск",
            "left",
            self.nav_widget,
            icon_side="right",
        )
        self.tab_orbit = NavPill(
            "wave", "Орбита", "center", self.nav_widget
        )
        self.tab_stars = NavPill(
            "star", "Звёзды", "right", self.nav_widget
        )
        self.tab_disk = NavPill(
            "disk", "Проводник", "right", self.nav_widget
        )
        self._active_tab = "wave"
        self._offline_mode = False
        self._guest_mode = False
        self._bottom_player_visible = True
        self._global_playback_active = False
        self._likes_tracks_visible = True
        self._likes_playback_active = False
        self._album_playback_active = False
        self._disk_tracks_visible = False
        self._disk_ready = False
        self._current_album_downloaded = False
        self._all_albums_downloaded = False
        self._all_likes_downloaded = False
        self.tab_search.clicked.connect(
            lambda: self._on_tab_clicked("search")
        )
        self.tab_orbit.clicked.connect(
            lambda: self._on_tab_clicked("wave")
        )
        self.tab_stars.clicked.connect(
            lambda: self._on_tab_clicked("likes")
        )
        self.tab_disk.clicked.connect(
            lambda: self._on_tab_clicked("disk")
        )
        for pill in (
            self.tab_search,
            self.tab_orbit,
            self.tab_stars,
            self.tab_disk,
        ):
            pill.widthChanged.connect(self._layout_nav)
        self._nav_hover_timer = QTimer(self)
        self._nav_hover_timer.setInterval(50)
        self._nav_hover_timer.timeout.connect(self._sync_nav_hover)
        self._nav_hover_timer.start()
        self._nav_hover_locked = False
        self._pending_cursor_pill: NavPill | None = None
        self._pending_cursor_geom = None
        self._nav_cursor_timer = QTimer(self)
        self._nav_cursor_timer.setInterval(16)
        self._nav_cursor_timer.timeout.connect(
            self._apply_pending_nav_cursor
        )
        self.tab_orbit.closeClicked.connect(
            self._on_orbit_close_clicked
        )
        # Навигация занимает всё место между иконкой темы и аватаром:
        # раскрытая вкладка больше не упирается в край и не обрезает текст.
        top.addWidget(self.nav_widget, 1, Qt.AlignmentFlag.AlignVCenter)
        self.profile_button = AvatarButton(44, self)
        self.profile_button.clicked.connect(self._show_profile_menu)
        top.addWidget(
            self._lowered(self.profile_button, 6), 0, Qt.AlignmentFlag.AlignVCenter
        )
        layout.addLayout(top)

        self.likes_overlay = QFrame(self)
        self.likes_overlay.setObjectName("likesOverlay")
        self.likes_layout = QVBoxLayout(self.likes_overlay)
        self.likes_layout.setContentsMargins(28, 14, 28, 10)
        self.likes_layout.setSpacing(8)
        self.likes_overlay.hide()

        self.disk_overlay = QFrame(self)
        self.disk_overlay.setObjectName("diskOverlay")
        self.disk_layout = QVBoxLayout(self.disk_overlay)
        self.disk_layout.setContentsMargins(28, 14, 28, 10)
        self.disk_layout.setSpacing(8)
        self.disk_overlay.hide()

        self.album_overlay = QFrame(self)
        self.album_overlay.setObjectName("albumOverlay")
        self.album_layout = QVBoxLayout(self.album_overlay)
        self.album_layout.setContentsMargins(28, 10, 28, 8)
        self.album_layout.setSpacing(8)
        self.album_overlay.hide()
        self.album_page_widget: QWidget | None = None
        self._album_visible = False

        self.albums_overlay = QFrame(self)
        self.albums_overlay.setObjectName("albumsOverlay")
        self.albums_layout = QVBoxLayout(self.albums_overlay)
        self.albums_layout.setContentsMargins(28, 10, 28, 8)
        self.albums_layout.setSpacing(8)
        self.albums_overlay.hide()
        self.albums_page_widget: QWidget | None = None
        self._albums_visible = False

        # Вкладка «Поиск»: каталог подборок Яндекса — сезон, страна,
        # настроения, жанры, эпохи и редакционные хиты.
        self.search_overlay = QFrame(self)
        self.search_overlay.setObjectName("searchOverlay")
        search_root = QVBoxLayout(self.search_overlay)
        self._search_root = search_root
        search_root.setContentsMargins(28, 26, 28, 14)
        search_root.setSpacing(14)
        self.search_view_button = RoundButton(
            "more", 42, "Вид «Поиска»", style="bare",
            parent=self.search_overlay,
        )
        self.search_view_button.clicked.connect(
            self._open_search_view_menu
        )

        search_row = QHBoxLayout()
        search_row.setSpacing(0)
        search_row.addStretch(1)
        self.search_input = SearchLineEdit(
            self.search_overlay, clear_size=22
        )
        self.search_input.setObjectName("echoSearch")
        self.search_input.setPlaceholderText("Поиск треков, исполнителей…")
        self.search_input.setFixedWidth(520)
        self.search_input.setFixedHeight(44)
        search_row.addWidget(self.search_input)
        search_row.addStretch(1)
        self.search_row_widget = QWidget(self.search_overlay)
        self.search_row_widget.setLayout(search_row)
        search_root.addWidget(self.search_row_widget)

        # Главная «Эха» — вертикальная прокрутка с лентами подборок.
        self.echo_home_view = QScrollArea(self.search_overlay)
        self.echo_home_view.setObjectName("echoHomeScroll")
        self.echo_home_view.setWidgetResizable(True)
        self.echo_home_view.setFrameShape(QFrame.Shape.NoFrame)
        self.echo_home_view.setHorizontalScrollBarPolicy(
            Qt.ScrollBarPolicy.ScrollBarAlwaysOff
        )
        self.echo_home_view.setVerticalScrollBarPolicy(
            Qt.ScrollBarPolicy.ScrollBarAlwaysOn
        )
        self.echo_home_view.setVerticalScrollBar(
            RoundedScrollBar(self.echo_home_view)
        )
        self.echo_home_view.setAttribute(
            Qt.WidgetAttribute.WA_TranslucentBackground, True
        )
        self.echo_home_view.viewport().setAutoFillBackground(False)
        self.echo_home_content = QWidget(self.echo_home_view)
        self.echo_home_content.setObjectName("echoHomeContent")
        self.echo_home_layout = QVBoxLayout(self.echo_home_content)
        self.echo_home_layout.setContentsMargins(0, 0, 8, 20)
        self.echo_home_layout.setSpacing(18)
        self.echo_home_status = QLabel(
            "Собираем…", self.echo_home_content
        )
        self.echo_home_status.setObjectName("echoHomeStatus")
        self.echo_home_status.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.echo_home_status.setWordWrap(True)
        self.echo_home_layout.addStretch(1)
        self.echo_home_layout.addWidget(
            self.echo_home_status, 0, Qt.AlignmentFlag.AlignHCenter
        )
        self.echo_home_layout.addStretch(1)
        self.echo_home_view.setWidget(self.echo_home_content)
        self._echo_home_scroller = SmoothWheelScroller(
            self.echo_home_view, 96
        )
        search_root.addWidget(self.echo_home_view, 1)

        # Результаты поиска — две колонки, как в «Звёздах».
        self.echo_search_view = QWidget(self.search_overlay)
        self.echo_search_view.setObjectName("echoSearchView")
        search_view_layout = QVBoxLayout(self.echo_search_view)
        search_view_layout.setContentsMargins(0, 0, 0, 0)
        search_view_layout.setSpacing(8)
        self.echo_results_header = QLabel(
            "Результаты поиска", self.echo_search_view
        )
        self.echo_results_header.setObjectName("echoSectionTitle")
        self.echo_results_header.setAlignment(
            Qt.AlignmentFlag.AlignCenter
        )
        self.echo_status = QLabel("", self.echo_search_view)
        self.echo_status.setObjectName("muted")
        self.echo_status.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.echo_tracks = TrackList(
            self._loader,
            self.echo_search_view,
            large=True,
            columns=2,
        )
        self.echo_tracks.setObjectName("echoTracks")
        search_view_layout.addWidget(self.echo_results_header)
        search_view_layout.addWidget(self.echo_status)
        search_view_layout.addSpacing(14)
        search_view_layout.addWidget(self.echo_tracks, 1)
        search_root.addWidget(self.echo_search_view, 1)

        # Категория: чипы подкатегорий и сетка плейлистов.
        self.echo_category_view = QWidget(self.search_overlay)
        self.echo_category_view.setObjectName("echoCategoryView")
        category_layout = QVBoxLayout(self.echo_category_view)
        category_layout.setContentsMargins(0, 0, 0, 0)
        category_layout.setSpacing(10)
        self.echo_category_title = QLabel("", self.echo_category_view)
        self.echo_category_title.setObjectName("echoSectionTitle")
        self.echo_category_status = QLabel("", self.echo_category_view)
        self.echo_category_status.setObjectName("muted")
        self.echo_category_status.setIndent(1)
        category_title_box = QVBoxLayout()
        category_title_box.setContentsMargins(0, 0, 0, 0)
        category_title_box.setSpacing(2)
        category_title_box.addWidget(self.echo_category_title)
        category_title_box.addWidget(self.echo_category_status)
        category_layout.addLayout(category_title_box)
        self.echo_category_chips = QWidget(self.echo_category_view)
        self.echo_category_chips.setObjectName("echoCategoryChips")
        chips_policy = self.echo_category_chips.sizePolicy()
        chips_policy.setHeightForWidth(True)
        self.echo_category_chips.setSizePolicy(chips_policy)
        self.echo_category_chips_layout = FlowLayout(
            self.echo_category_chips, margin=0, spacing=8
        )
        self.echo_category_chips_layout.setContentsMargins(10, 7, 0, 0)
        category_layout.addWidget(self.echo_category_chips, 0)
        self.echo_category_grid = PlaylistGrid(
            self._loader, self.echo_category_view
        )
        self.echo_category_grid.selected.connect(self._on_playlist_clicked)
        category_layout.addWidget(self.echo_category_grid, 1)
        search_root.addWidget(self.echo_category_view, 1)

        # Детальный экран плейлиста: кнопка «назад» сверху, треки ниже,
        # плеер «Орбиты» остаётся снизу.
        self.echo_playlist_view = QWidget(self.search_overlay)
        self.echo_playlist_view.setObjectName("echoPlaylistView")
        playlist_view_layout = QVBoxLayout(self.echo_playlist_view)
        playlist_view_layout.setContentsMargins(0, 1, 0, 0)
        playlist_view_layout.setSpacing(10)
        self.echo_playlist_title = QLabel("", self.echo_playlist_view)
        self.echo_playlist_title.setObjectName("echoSectionTitle")
        self.echo_playlist_status = QLabel("", self.echo_playlist_view)
        self.echo_playlist_status.setObjectName("muted")
        self.echo_playlist_status.setIndent(1)
        title_box = QVBoxLayout()
        title_box.setContentsMargins(0, 0, 0, 0)
        title_box.setSpacing(2)
        title_box.addWidget(self.echo_playlist_title)
        title_box.addWidget(self.echo_playlist_status)
        title_box.addSpacing(6)
        playlist_view_layout.addLayout(title_box)
        playlist_view_layout.addSpacing(9)
        self.echo_playlist_tracks = TrackList(
            self._loader,
            self.echo_playlist_view,
            large=True,
            columns=2,
        )
        self.echo_playlist_tracks.setObjectName("echoPlaylistTracks")
        self.echo_playlist_tiles = EchoTrackTiles(
            self._loader, self.echo_playlist_view
        )
        self.echo_playlist_tiles.playRequested.connect(
            self.echo_playlist_tracks.playRequested.emit
        )
        self.echo_playlist_stack = QStackedWidget(self.echo_playlist_view)
        self.echo_playlist_stack.addWidget(self.echo_playlist_tracks)
        self.echo_playlist_stack.addWidget(self.echo_playlist_tiles)
        playlist_view_layout.addWidget(self.echo_playlist_stack, 1)
        search_root.addWidget(self.echo_playlist_view, 1)

        self._echo_catalog: dict | None = None
        self._echo_catalog_loading = False
        self._echo_home_render_token = 0
        self._echo_view = "home"
        self._echo_rails: list[PlaylistRail] = []
        self._echo_hero: EchoHero | None = None
        self._playlist_tracks: dict[str, set[int]] = {}
        self._playlist_pending_key = ""
        self._echo_active_playlist_key = ""
        self._playlist_request = 0
        self._echo_playback_id: int | None = None
        self._echo_playing = False
        self._echo_playlist_return = "home"
        self._echo_category: dict | None = None
        self._echo_chip_buttons: list[QPushButton] = []
        self._echo_playlist_visible = False
        self._echo_playlist_loaded = False
        self._search_tiles_in_groups = False
        self._echo_search_timer = QTimer(self.search_overlay)
        self._echo_search_timer.setSingleShot(True)
        self._echo_search_timer.setInterval(350)
        self._echo_search_timer.timeout.connect(self._emit_echo_search)
        self.search_input.textChanged.connect(
            lambda _text: self._echo_search_timer.start()
        )
        self.search_input.returnPressed.connect(self._emit_echo_search)
        self._show_echo_view("home")
        self.search_overlay.hide()

        self.pinned_waves = PinnedWaves(self._loader, self)
        self.pinned_waves.activateRequested.connect(
            self.pinnedActivateRequested.emit
        )
        self.pinned_waves.removeRequested.connect(self._open_bead_menu)
        self.pinned_waves.hovered.connect(self._show_wave_hover)
        self.pinned_waves.hoverLeft.connect(self._schedule_wave_hover_hide)
        self.wave_tip = QLabel(self)
        self.wave_tip.setObjectName("waveTip")
        self.wave_tip.setAttribute(
            Qt.WidgetAttribute.WA_TransparentForMouseEvents, True
        )
        self.wave_tip.hide()
        self._wave_hover_timer = QTimer(self)
        self._wave_hover_timer.setSingleShot(True)
        self._wave_hover_timer.setInterval(220)
        self._wave_hover_timer.timeout.connect(self._hide_wave_hover)
        self.download_indicator = DownloadIndicator(self)
        self._download_indicator_shift = 0
        self._download_indicator_y: int | None = None
        self._download_indicator_anim = FrameAnimation(self)
        self._download_indicator_anim.setDuration(180)
        self._download_indicator_anim.setEasingCurve(
            QEasingCurve.Type.OutCubic
        )
        self.download_indicator.pauseToggled.connect(
            self.downloadPauseRequested.emit
        )
        self.download_indicator.cancelRequested.connect(
            self.downloadCancelRequested.emit
        )
        self.tab_orbit.set_active(True)
        self._layout_nav()
        app = QApplication.instance()
        if app is not None:
            app.applicationStateChanged.connect(
                self._on_app_state_changed
            )

        self._add_gap(layout, 36, max(36, self.spacing.top - 6))

        cover_row = QHBoxLayout()
        cover_row.addStretch(1)
        self.cover = CoverView(self._loader, 380, 20, self)
        self.cover.pixmapChanged.connect(self._update_ambient)
        self._cover_shadow_pix: QPixmap | None = None
        self._cover_shadow_side = 0
        self._cover_shadow_pad = 50

        self.cover_holder = QWidget(self)
        self.cover_holder.setAttribute(
            Qt.WidgetAttribute.WA_TranslucentBackground, True
        )
        holder_layout = QHBoxLayout(self.cover_holder)
        holder_layout.setContentsMargins(0, 0, 0, 0)
        holder_layout.setSpacing(0)
        holder_layout.addStretch(1)
        holder_layout.addWidget(self.cover)
        holder_layout.addStretch(1)
        self.cover_holder.setFixedSize(380, 380)
        self.cover_menu_button = RoundButton(
            "more",
            36,
            "Ещё",
            style="cover_menu",
            parent=self.cover_holder,
        )
        self.cover_menu_button.clicked.connect(self._show_cover_menu)
        self.cover_menu_button.hide()
        self._cover_menu_timer = QTimer(self)
        self._cover_menu_timer.setInterval(50)
        self._cover_menu_timer.timeout.connect(
            self._sync_cover_menu_button
        )
        self._cover_menu_timer.start()
        cover_row.addWidget(self.cover_holder)
        cover_row.addStretch(1)
        layout.addLayout(cover_row)
        self._add_gap(layout, 18, self.spacing.cover_title)

        self.title_label = QLabel(self._title_text, self)
        self.title_label.setObjectName("radioTitle")
        self.title_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.title_label.setMinimumHeight(32)
        layout.addWidget(self.title_label)

        self._add_gap(layout, 4, 10)

        self.artist_label = QLabel(self._artist_text, self)
        self.artist_label.setObjectName("radioArtist")
        self.artist_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.artist_label.setMinimumHeight(20)
        layout.addWidget(self.artist_label)

        self._bitrate_text = ""
        self.bitrate_label = QLabel("", self)
        self.bitrate_label.setObjectName("radioBitrate")
        self.bitrate_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.bitrate_label.hide()

        self._add_gap(layout, 14, 44)
        layout.addStretch(1)

        controls = QHBoxLayout()
        controls.setSpacing(12)
        self.controls_layout = controls
        controls.addStretch(1)
        self.dislike_button = RoundButton(
            "dislike", 54, "", style="bare", parent=self
        )
        self.prev_button = RoundButton(
            "prev", 64, "", style="bare", parent=self
        )
        self.play_button = RoundButton(
            "play", 88, "", style="outline", parent=self
        )
        self.next_button = RoundButton(
            "next", 64, "", style="bare", parent=self
        )
        self.like_button = RoundButton(
            "like", 54, "", style="bare", active_color="#FF4D6D", parent=self
        )
        self.speaker_button = RoundButton(
            "speaker", 54, "", style="bare", parent=self
        )
        self.more_button = RoundButton(
            "more",
            54,
            "",
            style="bare",
            active_color="#FFDB4D",
            parent=self,
        )
        controls.addWidget(self.speaker_button, 0, Qt.AlignmentFlag.AlignVCenter)
        controls.addWidget(self.dislike_button)
        controls.addWidget(self.prev_button)
        controls.addWidget(self.play_button)
        controls.addWidget(self.next_button)
        controls.addWidget(self.like_button)
        controls.addWidget(self.more_button, 0, Qt.AlignmentFlag.AlignVCenter)
        controls.addStretch(1)
        layout.addLayout(controls)

        self._format_text = ""
        self._add_gap(layout, 6, 14)

        self._speed = 1.0
        self._speed_locked = False
        self.speed_down_button = RoundButton(
            "speed_down", 34, "", style="bare", parent=self
        )
        self.speed_up_button = RoundButton(
            "speed_up", 34, "", style="bare", parent=self
        )
        self.speed_down_button.setToolTip("Скорость: замедлить")
        self.speed_up_button.setToolTip("Скорость: ускорить")
        self.speed_down_button.clicked.connect(lambda: self._step_speed(-0.05))
        self.speed_up_button.clicked.connect(lambda: self._step_speed(0.05))
        self._repeat = False
        self._repeat_mode = "off"
        self._local_repeat = False
        self._orbit_shuffle_cycle = False
        self.timer_button = RoundButton(
            "timer", 34, "", style="bare", parent=self
        )
        self.timer_button.setToolTip("Таймер")
        self.timer_button.clicked.connect(
            self.timerToggleRequested.emit
        )
        self.repeat_button = RoundButton(
            "repeat", 34, "", style="bare", parent=self
        )
        self.repeat_button.setToolTip("Луп трека")
        self.repeat_button.clicked.connect(self._toggle_repeat)
        speed_row = QHBoxLayout()
        speed_row.setSpacing(12)
        speed_row.addStretch(1)
        self.speed_reset_button = RoundButton(
            "speed_reset", 34, "", style="bare", parent=self
        )
        self.speed_reset_button.setToolTip("Текущая скорость")
        self.speed_reset_button.clicked.connect(lambda: self._set_speed(1.0))
        self.speed_reset_cell = self._speed_cell(self.speed_reset_button, 88)
        speed_row.addWidget(self.speed_reset_cell)
        speed_row.addStretch(1)
        self.speed_layout = speed_row
        layout.addLayout(speed_row)
        self._add_gap(layout, 10, 22)

        progress_row = QHBoxLayout()
        progress_row.setSpacing(12)
        self.time_current = QLabel("0:00", self)
        self.time_current.setObjectName("radioTime")
        self.time_current.setFixedWidth(48)
        self.time_current.setAlignment(
            Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter
        )
        self.seek = SeekSlider(self)
        self.seek.setObjectName("radioSeek")
        self.seek.setRange(0, 0)
        self.seek.setFixedHeight(28)
        self.seek.setMinimumWidth(160)
        self.seek.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.seek.setEnabled(False)
        self.time_total = ClickableLabel("0:00", self)
        self.time_total.setObjectName("radioTime")
        self.time_total.setFixedWidth(48)
        self.time_total.setAlignment(
            Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter
        )
        self.time_total.setCursor(Qt.CursorShape.PointingHandCursor)
        self.time_total.setToolTip("Показать, сколько осталось")
        self.time_total.clicked.connect(self._toggle_remaining)
        progress_row.addWidget(self.time_current)
        progress_row.addWidget(self.seek, 1)
        progress_row.addWidget(self.time_total)
        layout.addLayout(progress_row)
        self._add_gap(layout, 8, 20)

        self.seek_hover = QLabel(self)
        self.seek_hover.setObjectName("seekHover")
        self.seek_hover.setAttribute(
            Qt.WidgetAttribute.WA_TransparentForMouseEvents, True
        )
        self.seek_hover.hide()

        self._buffering = False
        self._ambient_enabled = True
        self._ambient_animated = True
        self._ambient_phase = 0.0
        self._ambient_last_tick = 0.0
        self._ambient_bg_pixmap: QPixmap | None = None
        self._ambient_bg_key: tuple | None = None
        self._ambient_timer = QTimer(self)
        self._ambient_timer.setInterval(40)
        self._ambient_timer.setTimerType(Qt.TimerType.PreciseTimer)
        self._ambient_timer.timeout.connect(self._advance_ambient)
        self._busy_delay = QTimer(self)
        self._busy_delay.setSingleShot(True)
        self._busy_delay.timeout.connect(self._activate_busy)
        self._slow_timer = QTimer(self)
        self._slow_timer.setSingleShot(True)
        self._slow_timer.timeout.connect(self._show_slow_hint)

        self.slow_hint = QWidget(self)
        hint_layout = QVBoxLayout(self.slow_hint)
        hint_layout.setContentsMargins(0, 0, 0, 0)
        hint_layout.setSpacing(4)
        self.refresh_wave_button = QPushButton(
            "Обновить орбиту", self.slow_hint
        )
        self.refresh_wave_button.setObjectName("refreshWaveButton")
        self.refresh_wave_button.setCursor(
            Qt.CursorShape.PointingHandCursor
        )
        self.refresh_wave_button.clicked.connect(
            self.waveRefreshRequested.emit
        )
        hint_layout.addWidget(
            self.refresh_wave_button, 0, Qt.AlignmentFlag.AlignHCenter
        )
        self.slow_hint.hide()

        self._slow_hint_ready = False
        self._sound_progress = 0.0
        self._sound_open = False
        self._volume_progress = 0.0
        self._volume_dragging = False
        self._volume_fading = False
        self._quality = "hi-res"
        self._eq_preset = "Плоский"
        self._disk_mode = False
        self._local_orbit = False
        self._local_bookmarked = False
        self._player_bookmarked = False
        self._disk_track_active = False
        self._quality_hidden = False

        self.sound_extra = QWidget(self)
        self.sound_extra.setAttribute(
            Qt.WidgetAttribute.WA_TranslucentBackground, True
        )
        self.sound_extra.hide()
        self.eq_button = RoundButton(
            "eq", 54, "", style="bare", parent=self.sound_extra
        )
        self.quality_button = RoundButton(
            "quality", 54, "", style="bare", parent=self.sound_extra
        )
        self.volume_slider = SeekSlider(self)
        self.volume_slider.setOrientation(Qt.Orientation.Vertical)
        self.volume_slider.setObjectName("volumeSeek")
        self.volume_slider.setRange(0, 100)
        self.volume_slider.setValue(70)
        self.volume_slider.setFixedWidth(28)
        self.volume_slider.hide()

        self._eq_effect = QGraphicsOpacityEffect(self.eq_button)
        self._eq_effect.setOpacity(0.0)
        self.eq_button.setGraphicsEffect(self._eq_effect)
        self._quality_effect = QGraphicsOpacityEffect(self.quality_button)
        self._quality_effect.setOpacity(0.0)
        self.quality_button.setGraphicsEffect(self._quality_effect)
        self._volume_effect = QGraphicsOpacityEffect(self.volume_slider)
        self._volume_effect.setOpacity(0.0)
        self.volume_slider.setGraphicsEffect(self._volume_effect)
        self.eq_button.hide()
        self.quality_button.hide()

        self._sound_anim = FrameAnimation(self)
        self._sound_anim.setDuration(170)
        self._sound_anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        self._sound_anim.valueChanged.connect(self._apply_sound_progress)

        self._volume_anim = FrameAnimation(self)
        self._volume_anim.setDuration(190)
        self._volume_anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        self._volume_anim.valueChanged.connect(self._apply_volume_progress)

        self._volume_fade = FrameAnimation(self)
        self._volume_fade.setDuration(90)
        self._volume_fade.setEasingCurve(QEasingCurve.Type.OutCubic)
        self._volume_fade.valueChanged.connect(self._apply_volume_fade)
        self._volume_fade.finished.connect(self._on_volume_fade_finished)

        self._hover_timer = QTimer(self)
        self._hover_timer.setSingleShot(True)
        self._hover_timer.timeout.connect(self._maybe_collapse_sound)
        self._hover_watch = QTimer(self)
        self._hover_watch.setInterval(120)
        self._hover_watch.timeout.connect(self._maybe_collapse_sound)
        for widget in (
            self.speaker_button,
            self.eq_button,
            self.quality_button,
            self.volume_slider,
            self.sound_extra,
        ):
            widget.installEventFilter(self)

        self.speaker_button.clicked.connect(self._toggle_sound_expanded)
        self.eq_button.clicked.connect(
            lambda: self._open_sound_popup("eq", self.eq_button)
        )
        self.quality_button.clicked.connect(
            lambda: self._open_sound_popup("quality", self.quality_button)
        )
        self.more_button.clicked.connect(self._on_more_button_clicked)
        self.volume_slider.valueChanged.connect(self.volumeChanged.emit)
        self.volume_slider.sliderPressed.connect(self._on_volume_pressed)
        self.volume_slider.sliderReleased.connect(self._on_volume_released)

        self._sound_popup = SoundPopup(self)
        self._sound_popup.itemChosen.connect(self._popup_chosen)
        self._sound_popup.closed.connect(self._on_popup_closed)
        self._pending_popup: tuple[str, QWidget] | None = None
        self._popup_anchor: QWidget | None = None
        self._popup_kind = ""
        self._popup_watch = QTimer(self)
        self._popup_watch.setInterval(100)
        self._popup_watch.timeout.connect(self._check_popup_hover)
        app = QApplication.instance()
        if app is not None:
            app.installEventFilter(self)

        self.timer_panel = TimerPanel(self)
        self.timer_panel.closeRequested.connect(self.close_timer_panel)
        self.timer_panel.startRequested.connect(
            self.timerStartRequested.emit
        )
        self.timer_panel.cancelRequested.connect(
            self.timerCancelRequested.emit
        )
        self.timer_panel.hide()

        self.play_button.clicked.connect(self.playPauseRequested.emit)
        self.next_button.clicked.connect(self.nextRequested.emit)
        self.prev_button.clicked.connect(self.prevRequested.emit)
        self.dislike_button.clicked.connect(self.dislikeRequested.emit)
        self.like_button.clicked.connect(self._on_like_clicked)
        self.seek.sliderPressed.connect(self._on_seek_pressed)
        self.seek.sliderMoved.connect(self._on_seek_moved)
        self.seek.sliderReleased.connect(self._on_seek_released)
        self.seek.hoverValue.connect(self._show_seek_hover)
        self.seek.hoverLeft.connect(self.seek_hover.hide)
        self._loader.ready.connect(self._on_avatar_ready)

        self.set_track(None, False)
        self.set_loading(True)

    # ------------------------------------------------------------------ state

    def set_profile(self, profile: dict) -> None:
        self._profile = profile or {}
        name = self._profile.get("name") or "Слушатель"
        self.profile_button.set_letter((name.strip()[:1] or "♪").upper())
        self.profile_button.set_pixmap(None)
        self._avatar_key = ""

    def set_avatar_url(self, url: str) -> None:
        if not url:
            self._avatar_key = ""
            self.profile_button.set_pixmap(None)
            return
        self._avatar_key = CoverLoader.key_for(url, "avatar")
        self._loader.request(url, "avatar")

    def set_avatar_pixmap(self, pixmap) -> None:  # noqa: ANN001
        """Показывает сохранённую аватарку без обращения к сети."""
        self._avatar_key = ""
        self.profile_button.set_pixmap(pixmap)

    def _on_avatar_ready(self, key: str, pixmap) -> None:  # noqa: ANN001
        if key == self._avatar_key:
            self.profile_button.set_pixmap(pixmap)

    def set_offline_mode(self, offline: bool) -> None:
        self._offline_mode = bool(offline)
        self.profile_button.set_offline(self._offline_mode)
        tooltip = (
            "Недоступно в офлайн-режиме" if self._offline_mode else ""
        )
        self.tab_search.set_available(not self._offline_mode)
        self.tab_search.setToolTip(tooltip)
        self.like_button.setEnabled(not self._offline_mode)
        self.dislike_button.setEnabled(not self._offline_mode)
        self.quality_button.setEnabled(not self._offline_mode)
        self.quality_button.setToolTip(tooltip)
        if self._offline_mode:
            self._close_sound_popup()
            self._collapse_sound_panel()
            self.tab_orbit.set_framed(False)
            self.tab_orbit.set_custom_text(
                "Орбита - Проводник"
                if self._local_orbit
                else "Орбита - Звёзды"
            )
            self.tab_orbit.set_closable(
                bool(self._local_orbit and not self._guest_mode)
            )
            self._layout_nav()
            # В офлайне «Звёзды» — это локальная фонотека: плеер, как и в
            # «Проводнике», показываем только после запуска трека.
            if (
                hasattr(self, "likes_overlay")
                and self.likes_overlay.isVisible()
            ):
                self._set_player_visible(self._likes_player_visible())
                self._layout_likes_overlay()
        else:
            self.tab_orbit.set_framed(False)
            if self._local_orbit:
                self.set_orbit_caption(
                    "Орбита - Проводник",
                    closable=not self._guest_mode,
                )
            else:
                self.set_seed_wave_title(self._seed_title)
        if self._offline_mode and self._active_tab == "search":
            self.set_active_tab("wave")
        self._sync_orbit_icon()
        if hasattr(self, "more_button"):
            self._apply_local_player_buttons()

    def _sync_orbit_icon(self) -> None:
        """На активной орбите с собственной подписью иконка не нужна."""
        custom = self.tab_orbit._custom_text is not None
        hide = bool(
            self._active_tab == "wave"
            and (self._offline_mode or custom)
        )
        self.tab_orbit.set_icon_visible(not hide)

    def set_theme(self, theme: str) -> None:
        self._apply_cover_shadow()
        self.update()

    def set_volume(self, value: int) -> None:
        value = max(0, min(100, int(value)))
        self.volume_slider.blockSignals(True)
        self.volume_slider.setValue(value)
        self.volume_slider.blockSignals(False)

    def set_quality(self, quality: str) -> None:
        if quality in {"low", "mid", "hi-res"}:
            self._quality = quality

    def set_disk_mode(self, active: bool) -> None:
        """В «Проводнике» качество потока не нужно."""
        active = bool(active)
        if active == self._disk_mode:
            return
        self._disk_mode = active
        if active:
            self._close_sound_popup()
            self._collapse_sound_panel()
        else:
            # Информация о локальном файле не должна оставаться
            # в «Звёздах», «Орбите» и «Поиске».
            self.set_format_info("")
        self._apply_local_player_buttons()
        self._layout_sound_extra()
        self.title_label.setVisible(not active)
        self.artist_label.setVisible(not active)
        self._layout_bitrate()
        if hasattr(self, "controls_layout"):
            self._fit_controls()

    def set_quality_hidden(self, hidden: bool) -> None:
        hidden = bool(hidden)
        if hidden == self._quality_hidden:
            return
        self._quality_hidden = hidden
        self._layout_sound_extra()

    def _hides_like_buttons(self) -> bool:
        return bool(
            self._disk_mode
            or self._local_orbit
            or (
                self._offline_mode
                and self._active_tab in {"likes", "wave"}
            )
        )

    def _uses_bookmark_action(self) -> bool:
        return self._hides_like_buttons()

    def _apply_player_action_button(self) -> None:
        bookmark_mode = self._uses_bookmark_action()
        if bookmark_mode:
            self.more_button.set_mode("bookmark")
            self.more_button.set_active(self._player_bookmarked)
            self.more_button.setToolTip(
                "Убрать из закладок"
                if self._player_bookmarked
                else "В закладки"
            )
        else:
            self.more_button.set_mode("more")
            self.more_button.set_active(False)
            self.more_button.setToolTip("")
        self.more_button.setEnabled(
            not (self._disk_mode or self._local_orbit) or self._disk_ready
        )

    def _apply_local_player_buttons(self) -> None:
        hide_likes = self._hides_like_buttons()
        self.dislike_button.setVisible(
            not hide_likes and self._bottom_player_visible
        )
        self.like_button.setVisible(
            not hide_likes and self._bottom_player_visible
        )
        self.more_button.setVisible(self._bottom_player_visible)
        self._apply_player_action_button()
        if hasattr(self, "controls_layout"):
            self._fit_controls()

    def _on_more_button_clicked(self) -> None:
        if self._uses_bookmark_action():
            self.bookmarkRequested.emit()
            return
        self._show_more_menu()

    def set_orbit_caption(
        self, text: str | None, closable: bool = False
    ) -> None:
        self.tab_orbit.set_custom_text(text)
        self.tab_orbit.set_closable(bool(closable))
        self._sync_orbit_icon()
        self._fit_cover()
        self._layout_nav()

    def set_local_bookmarked(self, bookmarked: bool) -> None:
        self._local_bookmarked = bool(bookmarked)
        self.set_player_bookmarked(bool(bookmarked))

    def set_player_bookmarked(self, bookmarked: bool) -> None:
        self._player_bookmarked = bool(bookmarked)
        if hasattr(self, "more_button"):
            self._apply_player_action_button()

    def set_local_orbit(
        self, active: bool, keep_caption: bool = False
    ) -> None:
        """Нижний плеер локальной орбиты: как в «Проводнике»."""
        active = bool(active)
        if active == self._local_orbit:
            if not active and not keep_caption:
                # Сессия уже запаркована, а крестик/подпись могли
                # остаться — сбрасываем их при окончательном закрытии.
                self._local_bookmarked = False
                self.set_format_info("")
                self.set_seed_wave_title(self._seed_title)
                self._layout_sound_extra()
                self._layout_bitrate()
            self._apply_local_player_buttons()
            return
        self._local_orbit = active
        if active:
            # Локальная орбита закрепляется как трек-затравка: с крестиком,
            # который закрывает её и возвращает обычную орбиту. Без входа
            # в аккаунт «Проводник» от орбиты не открепляется.
            self.set_orbit_caption(
                "Орбита - Проводник", closable=not self._guest_mode
            )
        else:
            self._local_bookmarked = False
            self.set_format_info("")
            if not keep_caption:
                self.set_seed_wave_title(self._seed_title)
        self._apply_local_player_buttons()
        self._layout_sound_extra()
        self._layout_bitrate()

    def set_seed_wave(self, track: Track | None) -> None:
        self.set_seed_wave_title(
            track_title(track) if track is not None else None
        )

    def set_seed_wave_title(self, title: str | None) -> None:
        self._seed_title = (title or "").strip() or None
        self.tab_orbit.set_framed(False)
        if self._offline_mode:
            self.tab_orbit.set_custom_text("Орбита - Звёзды")
            self.tab_orbit.set_closable(False)
        else:
            if self._seed_title is None:
                self.tab_orbit.set_custom_text(None)
                self.tab_orbit.set_closable(False)
            else:
                shown = self.tab_orbit.fontMetrics().elidedText(
                    self._seed_title,
                    Qt.TextElideMode.ElideRight,
                    self.tab_orbit.MAX_CUSTOM_TEXT,
                )
                self.tab_orbit.set_custom_text(shown)
                self.tab_orbit.set_closable(not self._guest_mode)
        self._sync_orbit_icon()
        self._fit_cover()
        self._layout_nav()
        self._schedule_resize_repaint()

    @property
    def has_track_info(self) -> bool:
        """Есть ли текст для строки информации текущего трека."""
        if self._disk_mode or self._local_orbit:
            return bool(self._format_text or self._bitrate_text)
        return bool(self._bitrate_text)

    def set_bitrate(self, text: str) -> None:
        self._bitrate_text = text or ""
        self._layout_bitrate()

    def set_format_info(self, text: str) -> None:
        """Кодек, частота и битрейт локального файла под названием."""
        self._format_text = (text or "").strip()
        self._layout_bitrate()
        QTimer.singleShot(0, self._layout_bitrate)

    def _layout_bitrate(self) -> None:
        margins = self._page_layout.contentsMargins()
        left = margins.left()
        width = max(0, self.width() - left - margins.right())
        play_top = self.play_button.mapTo(self, QPoint(0, 0)).y()
        if self._disk_mode:
            if not self._bottom_player_visible:
                self.bitrate_label.hide()
                return
            # В «Проводнике» формат показываем справа от «⋯», в свободной
            # полосе до правого края окна.
            text = self._format_text or self._bitrate_text
            more_pos = self.more_button.mapTo(self, QPoint(0, 0))
            left = more_pos.x() + self.more_button.width() + 12
            width = max(0, self.width() - left - margins.right())
            label_height = 20
            center_y = more_pos.y() + self.more_button.height() // 2
            color = "#5A5A64" if is_light() else "#B9B9C3"
            self.bitrate_label.setStyleSheet(
                f"color: {color}; font-size: 13px;"
            )
            # Выравниваем именно середину нарисованного текста, а не
            # прямоугольника QLabel, по середине «⋯».
            self.bitrate_label.ensurePolished()
            metrics = self.bitrate_label.fontMetrics()
            ink = metrics.tightBoundingRect(text) if text else QRect()
            if ink.height() > 0:
                text_top = (label_height - metrics.height()) // 2
                ink_center = (
                    text_top + metrics.ascent() + ink.center().y()
                )
                top = center_y - ink_center
            else:
                top = center_y - label_height // 2
            self.bitrate_label.setText(text)
            self.bitrate_label.setGeometry(
                left, top, width, label_height
            )
            self.bitrate_label.setVisible(bool(text) and width > 40)
            if self.bitrate_label.isVisible():
                self.bitrate_label.raise_()
            return
        self.bitrate_label.setStyleSheet("")
        local = self._local_orbit
        text = (
            self._format_text
            if local and self._format_text
            else self._bitrate_text
        )
        geometry = self.artist_label.geometry()
        top = geometry.bottom() + 2
        self.bitrate_label.setText(text)
        self.bitrate_label.setGeometry(left, top, width, 20)
        fits = top + 20 <= play_top - 4
        self.bitrate_label.setVisible(bool(text) and fits)

    def _apply_cover_shadow(self) -> None:
        self._cover_shadow_pix = None
        self.update()

    def _show_seek_hover(self, value: int) -> None:
        if self.seek.maximum() <= 0 or not self.seek.isEnabled():
            return
        self.seek_hover.setText(format_duration(max(0, int(value))))
        self.seek_hover.adjustSize()
        cursor_x = self.seek.mapFromGlobal(QCursor.pos()).x()
        origin = self.seek.mapTo(self, QPoint(cursor_x, 0))
        x = origin.x() - self.seek_hover.width() // 2
        x = max(8, min(self.width() - self.seek_hover.width() - 8, x))
        y = origin.y() - self.seek_hover.height() - 8
        self.seek_hover.move(x, max(4, y))
        self.seek_hover.show()
        self.seek_hover.raise_()

    # ------------------------------------------------------------ sound panel

    def eventFilter(self, obj, event) -> bool:  # noqa: N802, ANN001
        popup = getattr(self, "_sound_popup", None)
        if event.type() == QEvent.Type.MouseButtonPress:
            self.interacted.emit()
            self._clear_search_focus_outside(obj)
        if (
            popup is not None
            and popup.isVisible()
            and event.type() == QEvent.Type.MouseButtonPress
        ):
            self._handle_outside_click(event)
        if obj == self.speaker_button and event.type() == QEvent.Type.Wheel:
            delta = event.angleDelta().y()
            if delta:
                step = (
                    2
                    if event.modifiers() & Qt.KeyboardModifier.ShiftModifier
                    else 5
                )
                value = self.volume_slider.value() + (
                    step if delta > 0 else -step
                )
                self.volume_slider.setValue(max(0, min(100, value)))
                # Колесо меняет только громкость и показывает слайдер.
                # Кнопки качества/эквалайзера остаются скрытыми.
                if not self._sound_popup.isVisible():
                    self._set_volume_expanded(True)
                event.accept()
                return True
        if obj in (
            self.speaker_button,
            self.eq_button,
            self.quality_button,
            self.volume_slider,
        ):
            if event.type() == QEvent.Type.Enter:
                self._hover_timer.stop()
                if obj in (self.speaker_button, self.volume_slider):
                    if self._sound_popup.isVisible():
                        self._close_sound_popup_now()
                    self._set_volume_expanded(True)
                # Кнопки качества и эквалайзера больше не выезжают сами
                # при наведении: панель открывается только кликом.
                if obj is self.eq_button:
                    self._open_sound_popup("eq", self.eq_button)
                elif (
                    obj is self.quality_button
                    and not self._offline_mode
                    and not self._disk_mode
                ):
                    self._open_sound_popup(
                        "quality", self.quality_button
                    )
            elif event.type() == QEvent.Type.Leave:
                self._hover_timer.start(220)
        return super().eventFilter(obj, event)

    def _clear_search_focus_outside(self, obj) -> None:  # noqa: ANN001
        """Клик мимо строки поиска снимает с неё фокус."""
        field = getattr(self, "search_input", None)
        if field is None or not field.hasFocus():
            return
        if isinstance(obj, QWidget) and (
            obj is field or field.isAncestorOf(obj)
        ):
            return
        field.clearFocus()

    def _toggle_sound_expanded(self) -> None:
        if not SOUND_EXTRA_ENABLED:
            # Дополнительных кнопок нет: динамик управляет только
            # ползунком громкости.
            self._sound_open = False
            self._set_sound_expanded(False)
            self._set_volume_expanded(self._volume_progress < 0.5)
            return
        expanded = not self._sound_open
        self._sound_open = expanded
        if not expanded:
            self._hover_watch.stop()
        self._set_sound_expanded(expanded)
        self._set_volume_expanded(expanded)

    def _set_sound_expanded(self, expanded: bool) -> None:
        if not SOUND_EXTRA_ENABLED:
            expanded = False
            self._sound_open = False
        target = 1.0 if expanded else 0.0
        if expanded:
            self._layout_sound_extra()
            self._hover_watch.start()
        if abs(self._sound_progress - target) < 0.01:
            return
        self._sound_anim.stop()
        self._sound_anim.setStartValue(self._sound_progress)
        self._sound_anim.setEndValue(target)
        self._sound_anim.start()

    def _apply_sound_progress(self, value) -> None:  # noqa: ANN001
        self._sound_progress = float(value)
        self._layout_sound_extra()

    def _set_volume_expanded(self, expanded: bool) -> None:
        target = 1.0 if expanded else 0.0
        if self._volume_fading:
            self._volume_fade.stop()
            self._volume_fading = False
            self._volume_effect.setOpacity(self._volume_progress)
            if self._volume_progress > 0.02:
                self.volume_slider.show()
        if abs(self._volume_progress - target) < 0.01:
            return
        self._volume_anim.stop()
        self._volume_anim.setStartValue(self._volume_progress)
        self._volume_anim.setEndValue(target)
        self._volume_anim.start()

    def _apply_volume_progress(self, value) -> None:  # noqa: ANN001
        self._volume_progress = float(value)
        self._layout_sound_extra()

    def _collapse_volume_now(self) -> None:
        """Быстро гасит слайдер по прозрачности (под списком пресетов)."""
        if self._volume_fading:
            return
        if not self.volume_slider.isVisible() and self._volume_progress <= 0.01:
            return
        self._volume_anim.stop()
        self._volume_fading = True
        self._volume_fade.stop()
        self._volume_fade.setStartValue(self._volume_effect.opacity())
        self._volume_fade.setEndValue(0.0)
        self._volume_fade.start()

    def _apply_volume_fade(self, value) -> None:  # noqa: ANN001
        self._volume_effect.setOpacity(float(value))

    def _on_volume_fade_finished(self) -> None:
        self._volume_fading = False
        self._volume_progress = 0.0
        self.volume_slider.hide()

    def _on_volume_pressed(self) -> None:
        self._volume_dragging = True
        self._hover_timer.stop()
        self._hover_watch.stop()

    def _on_volume_released(self) -> None:
        self._volume_dragging = False
        self._hover_watch.start()
        self._maybe_collapse_sound()

    def _widget_rect(self, widget: QWidget) -> QRect:
        spot = widget.mapTo(self, QPoint(0, 0))
        return QRect(spot, widget.size())

    def _sound_zone(self) -> QRect:
        """Невидимый прямоугольник: динамик + панель кнопок + зазор."""
        zone = self._widget_rect(self.speaker_button)
        if self.sound_extra.isVisible():
            zone = zone.united(self._widget_rect(self.sound_extra))
        return zone.adjusted(-8, -8, 8, 0)

    def _volume_zone(self) -> QRect:
        """Слайдер громкости вместе с зазором до динамика."""
        return self._widget_rect(self.volume_slider).adjusted(-6, -12, 6, 14)

    def _in_rect(self, rect: QRect) -> bool:
        return rect.contains(self.mapFromGlobal(QCursor.pos()))

    @staticmethod
    def _is_under_cursor(widget: QWidget | None) -> bool:
        if widget is None:
            return False
        current = QApplication.widgetAt(QCursor.pos())
        if current is None:
            return False
        return current is widget or widget.isAncestorOf(current)

    def _maybe_collapse_sound(self) -> None:
        if self._volume_dragging:
            return
        on_speaker = self._is_under_cursor(self.speaker_button)
        on_slider = self._is_under_cursor(self.volume_slider)
        if (
            not on_slider
            and self.volume_slider.isVisible()
            and self._in_rect(self._volume_zone())
        ):
            # Невидимый мостик между динамиком и слайдером громкости.
            on_slider = True
        on_sound = (
            on_speaker
            or self._is_under_cursor(self.sound_extra)
            or self._in_rect(self._sound_zone())
        )

        if self._sound_popup.isVisible():
            if on_speaker or on_slider:
                # Курсор ушёл на динамик/громкость: список сразу убираем,
                # чтобы освободить место ползунку.
                self._close_sound_popup_now()
            else:
                # Пока открыт список пресетов/качества, панель не прячем,
                # а слайдер громкости мгновенно убираем, чтобы он не
                # наслаивался на список.
                self._sound_open = True
                self._collapse_volume_now()
                self._set_sound_expanded(True)
                return

        # Слайдер громкости живёт только у динамика и самого слайдера.
        self._set_volume_expanded(on_speaker or on_slider)
        if self._sound_open:
            if not on_sound and not on_speaker:
                self._sound_open = False
            self._set_sound_expanded(self._sound_open)
        else:
            self._set_sound_expanded(False)
        if not (on_sound or on_slider or on_speaker):
            self._sound_open = False
            self._hover_watch.stop()

    def _collapse_sound_panel(self) -> None:
        self._hover_timer.stop()
        self._hover_watch.stop()
        self._close_sound_popup()
        self._sound_open = False
        self._set_sound_expanded(False)
        self._set_volume_expanded(False)

    def _layout_sound_extra(self) -> None:
        geometry = self.speaker_button.geometry()
        if geometry.width() <= 0:
            return
        progress = self._sound_progress if SOUND_EXTRA_ENABLED else 0.0
        size = 54
        gap = 8
        hide_quality = (
            self._disk_mode or self._local_orbit or self._quality_hidden
        )
        full = size if hide_quality else 2 * size + gap
        self.sound_extra.setGeometry(
            geometry.left() - gap - full, geometry.top(), full, size
        )
        self.quality_button.setGeometry(0, 0, size, size)
        self.eq_button.setGeometry(
            0 if hide_quality else size + gap, 0, size, size
        )
        self._quality_effect.setOpacity(
            0.0 if hide_quality else progress
        )
        self._eq_effect.setOpacity(progress)
        visible = int(round(full * progress))
        if SOUND_EXTRA_ENABLED and visible > 0:
            self.sound_extra.setMask(QRegion(full - visible, 0, visible, size))
            self.sound_extra.show()
            self.sound_extra.raise_()
            self.eq_button.show()
            self.quality_button.setVisible(not hide_quality)
        else:
            self.sound_extra.hide()
            self.sound_extra.clearMask()
            self.eq_button.hide()
            self.quality_button.hide()
        self.eq_button.set_hover_suppressed(progress < 0.999)
        self.quality_button.set_hover_suppressed(
            progress < 0.999 or hide_quality
        )

        volume_progress = self._volume_progress
        self.volume_slider.setFixedWidth(28)
        height = int(round(56 + 64 * volume_progress))
        x = geometry.center().x() - 14
        y = geometry.top() - 10 - height
        self.volume_slider.setGeometry(x, y, 28, height)
        if not self._volume_fading:
            self._volume_effect.setOpacity(volume_progress)
        if volume_progress > 0.02:
            self.volume_slider.show()
            self.volume_slider.raise_()
        elif not self._volume_dragging:
            self.volume_slider.hide()

    def _menu_position(self, widget: QWidget, menu: QMenu) -> QPoint:
        size = menu.sizeHint()
        return widget.mapToGlobal(
            QPoint(
                widget.width() // 2 - size.width() // 2,
                -size.height() - 8,
            )
        )

    def _make_menu(self) -> QMenu:
        menu = QMenu(self)
        menu.setWindowFlags(
            menu.windowFlags()
            | Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.NoDropShadowWindowHint
        )
        menu.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        return menu

    def _select_quality(self, quality: str) -> None:
        if self._offline_mode:
            return
        if quality != self._quality:
            self._quality = quality
            self.qualityChanged.emit(quality)

    def _open_sound_popup(self, kind: str, anchor: QWidget) -> None:
        if kind == "quality" and (self._offline_mode or self._disk_mode):
            return
        popup = self._sound_popup
        self.interacted.emit()
        self._collapse_volume_now()
        if popup.is_closing():
            if kind != self._popup_kind:
                self._pending_popup = (kind, anchor)
                self._popup_kind = kind
                self._popup_anchor = anchor
            self._popup_watch.start()
            return
        if kind == self._popup_kind and popup.isVisible():
            return
        if popup.isVisible():
            # Переключение между списками: сначала плавно закрываем
            # текущий, затем открываем новый — видно оба движения.
            self._pending_popup = (kind, anchor)
            self._popup_kind = kind
            self._popup_anchor = anchor
            self._popup_watch.start()
            popup.close_animated()
            return
        self._pending_popup = None
        if kind == "quality":
            title = "Качество"
            entries = QUALITY_ITEMS
            current = self._quality
            enabled = True
        else:
            title = "Эквалайзер"
            entries = tuple((preset, preset) for preset in EQ_PRESETS)
            current = self._eq_preset
            enabled = False
        self._popup_kind = kind
        self._popup_anchor = anchor
        self._sound_popup.set_items(
            title, entries, current, enabled=enabled
        )
        width = self._sound_popup.width()
        height = self._sound_popup.height()
        corner = self.mapFromGlobal(
            anchor.mapToGlobal(QPoint(anchor.width() // 2, 0))
        )
        x = corner.x() - width // 2
        y = corner.y() - height - 8
        x = max(8, min(self.width() - width - 8, x))
        y = max(8, y)
        self._sound_popup.open_at(x, y)
        self._popup_watch.start()
        self._hover_watch.start()

    def _check_popup_hover(self) -> None:
        if not self._sound_popup.isVisible():
            self._popup_watch.stop()
            return
        # Невидимый запас вокруг списка и его кнопки: в зазоре между
        # ними меню не закрывается.
        pad = 12
        inside = False
        anchor = self._popup_anchor
        for widget in (self._sound_popup, anchor):
            if widget is None or not widget.isVisible():
                continue
            rect = self._widget_rect(widget).adjusted(
                -pad, -pad, pad, pad
            )
            if self._in_rect(rect):
                inside = True
                break
        if not inside:
            inside = self._in_rect(
                self._sound_zone().adjusted(-pad, -pad, pad, pad)
            )
        if not inside:
            self._close_sound_popup()

    def _close_sound_popup(self) -> None:
        if not self._sound_popup.isVisible():
            return
        self._pending_popup = None
        self._popup_watch.stop()
        self._popup_kind = ""
        self._popup_anchor = None
        self._sound_popup.close_animated()
        self._hover_watch.start()

    def _close_sound_popup_now(self) -> None:
        """Мгновенное закрытие списка без анимации."""
        if not self._sound_popup.isVisible():
            return
        self._pending_popup = None
        self._popup_watch.stop()
        self._popup_kind = ""
        self._popup_anchor = None
        self._sound_popup.hide_now()
        self._hover_watch.start()

    def _on_popup_closed(self) -> None:
        pending = self._pending_popup
        if pending is None:
            return
        self._pending_popup = None
        kind, anchor = pending
        if self._is_under_cursor(anchor):
            self._open_sound_popup(kind, anchor)

    def _popup_chosen(self, key: str) -> None:
        if self._popup_kind == "quality":
            self._select_quality(key)
        else:
            self._eq_preset = key
        self._close_sound_popup()

    def _handle_outside_click(self, event) -> None:  # noqa: ANN001
        if not self._sound_popup.isVisible():
            return
        position = event.globalPosition().toPoint()
        if self._sound_popup.global_contains(position):
            local = self._sound_popup.mapFromGlobal(position)
            if not self._sound_popup.item_at(local):
                self._close_sound_popup()
            return
        anchor = self._popup_anchor
        if anchor is not None and anchor.isVisible():
            zone = QRect(anchor.mapToGlobal(QPoint(0, 0)), anchor.size())
            if zone.contains(position):
                return
        self._close_sound_popup()

    def _build_more_menu(self) -> QMenu:
        menu = self._make_menu()
        offline = self._offline_mode
        if self._disk_mode:
            folder = menu.addAction("Играть папку в орбите")
            folder.triggered.connect(
                lambda _checked=False: (
                    self.localFolderOrbitRequested.emit(False)
                )
            )
            deep = menu.addAction("Играть всё из папки в орбите")
            deep.triggered.connect(
                lambda _checked=False: (
                    self.localFolderOrbitRequested.emit(True)
                )
            )
            return menu
        if self._local_orbit:
            bookmark = menu.addAction(
                "Удалить закладку"
                if self._local_bookmarked
                else "В закладки"
            )
            bookmark.triggered.connect(
                self.localBookmarkRequested.emit
            )
            return menu
        if self._albums_visible:
            action = menu.addAction("Скачать все альбомы")
            action.setEnabled(not self._all_albums_downloaded and not offline)
            action.triggered.connect(
                self.allAlbumsDownloadRequested.emit
            )
            return menu
        if self._album_visible:
            seed = menu.addAction("Орбита по треку")
            seed.setEnabled(self._track is not None and not offline)
            seed.triggered.connect(self.seedWaveRequested.emit)
            pin = menu.addAction("Закрепить орбиту")
            pin.setEnabled(self._track is not None and not offline)
            pin.triggered.connect(self.pinWaveRequested.emit)
            if self._track is not None:
                share = menu.addAction("Поделиться")
                share.triggered.connect(self.shareTrackRequested.emit)
            menu.addSeparator()
            action = menu.addAction("Скачать альбом")
            action.setEnabled(
                not self._current_album_downloaded and not offline
            )
            action.triggered.connect(self.albumDownloadRequested.emit)
            return menu
        overlay = getattr(self, "likes_overlay", None)
        tab = getattr(self, "_active_tab", "")
        stars_online = tab == "likes" and not offline
        album = menu.addAction("К альбому")
        album.setEnabled(
            self._track is not None
            and bool(getattr(self._track, "albums", None))
            and not offline
        )
        album.triggered.connect(self.albumRequested.emit)
        artist_id = 0
        if self._track is not None:
            for artist in getattr(self._track, "artists", None) or []:
                try:
                    artist_id = int(getattr(artist, "id", 0) or 0)
                except (TypeError, ValueError):
                    artist_id = 0
                if artist_id > 0:
                    break
        all_albums = menu.addAction("К альбомам")
        all_albums.setEnabled(artist_id > 0 and not offline)
        all_albums.triggered.connect(
            lambda _checked=False, aid=artist_id: (
                self.allAlbumsRequested.emit(aid)
            )
        )
        menu.addSeparator()
        show_refresh = tab == "wave" or (
            tab not in {"wave", "search"}
            and not stars_online
            and (overlay is None or not overlay.isVisible())
            and not self._album_visible
            and not self._albums_visible
        )
        if show_refresh:
            refresh = menu.addAction("Обновить орбиту")
            refresh.triggered.connect(self.waveRefreshRequested.emit)
        artist_only = menu.addAction("Только этот исполнитель")
        artist_only.setEnabled(artist_id > 0 and not offline)
        artist_only.triggered.connect(
            lambda _checked=False, aid=artist_id: (
                self.artistOnlyRequested.emit(self._track, aid)
            )
        )
        artist_radio = menu.addAction("Радио исполнителя")
        artist_radio.setEnabled(artist_id > 0 and not offline)
        artist_radio.triggered.connect(
            lambda _checked=False, aid=artist_id: (
                self.artistRadioRequested.emit(self._track, aid)
            )
        )
        seed = menu.addAction("Орбита по треку")
        seed.setEnabled(self._track is not None and not offline)
        seed.triggered.connect(self.seedWaveRequested.emit)
        if stars_online or tab in {"search", "wave"}:
            menu.addSeparator()
        pin = menu.addAction("Закрепить орбиту")
        pin.setEnabled(self._track is not None and not offline)
        pin.triggered.connect(self.pinWaveRequested.emit)
        share = menu.addAction("Поделиться")
        share.setEnabled(self._track is not None)
        share.triggered.connect(self.shareTrackRequested.emit)
        menu.addSeparator()
        download = menu.addAction("Скачать трек")
        download.setEnabled(
            self._track is not None
            and not self._loading
            and not self._track_downloaded
            and not offline
        )
        download.triggered.connect(self.downloadRequested.emit)
        if stars_online or (
            tab == "likes" and overlay is not None and overlay.isVisible()
        ):
            download_all = menu.addAction(
                "Скачать все треки" if stars_online else "Скачать всё"
            )
            download_all.setEnabled(
                not self._all_likes_downloaded and not offline
            )
            download_all.triggered.connect(
                self.downloadAllRequested.emit
            )
        return menu

    def _show_more_menu(self) -> None:
        menu = self._build_more_menu()
        menu.exec(self._menu_position(self.more_button, menu))

    def set_track(
        self,
        track: Track | None,
        liked: bool,
        cover: QPixmap | None = None,
        *,
        duration: int | None = None,
        position: int | None = None,
        markers: list[int] | None = None,
    ) -> None:
        if track is None:
            self.clear()
            return
        track_id = int(track.id)
        if self._track_id == track_id:
            self.set_liked(liked)
            if cover is not None and not cover.isNull():
                self.cover.set_pixmap(cover)
            if not self._loading:
                self._enable_controls(True)
            self._sync_orbit_cover_spin()
            return
        self._track = track
        self._track_id = track_id
        self._loading = False
        self.cover.reset_spin_angle()
        self._title_text = track_title(track)
        self._artist_text = track_artists(track)
        album = track_album(track)
        if album:
            self._artist_text = f"{self._artist_text} · {album}"
        cover_url = self._cover_url(track)
        if cover is not None and not cover.isNull():
            self._cover_url_current = cover_url
            self.cover.set_pixmap(cover)
        elif cover_url != self._cover_url_current:
            self._cover_url_current = cover_url
            if not cover_url:
                # Новой обложки нет — сразу возвращаем нейтральные цвета.
                self._ambient_colors = []
            self.cover.set_url(cover_url, "600x600")
        self._reset_progress()
        self.seek.set_markers(markers or [])
        if duration is not None:
            self._duration = max(0, int(duration))
            self.seek.setRange(0, self._duration)
        if position is not None:
            self._position = max(
                0, min(int(position), self.seek.maximum())
            )
            self.seek.setValue(self._position)
            self.time_current.setText(format_duration(self._position))
        self._update_time_total()
        self._update_elide()
        self.set_liked(liked)
        self._enable_controls(True)
        self._sync_orbit_cover_spin()
        self.play_button.set_mode("pause" if self._playing else "play")
        # Заголовок, обложка и фон меняются одним кадром, без полос
        # старого эмбиента вокруг текста и кнопок.
        self.refresh_visuals()

    def replace_track_metadata(
        self, track: Track | None, liked: bool
    ) -> None:
        """Обновляет данные текущего трека без сброса позиции/обложки."""
        if track is None or self._track is None or self._track_id is None:
            # Плеер уже очищен — не «воскрешаем» его одним лишь id трека,
            # иначе следующие set_track/restore примут трек за уже показанный.
            return
        self._track = track
        self._track_id = int(track.id)
        self._title_text = track_title(track)
        artist_text = track_artists(track)
        album = track_album(track)
        if album:
            artist_text = f"{artist_text} · {album}"
        self._artist_text = artist_text
        self.set_liked(liked)
        self._update_elide()
        self.refresh_visuals()

    def clear(self) -> None:
        self._track = None
        self._track_id = None
        self._loading = False
        self._buffering = False
        self._busy_delay.stop()
        self._slow_timer.stop()
        self._slow_hint_ready = False
        self.slow_hint.hide()
        self.play_button.set_busy(False)
        self._title_text = "Орбита"
        self._artist_text = "Персональный поток треков"
        self._ambient_colors = []
        self._cover_url_current = ""
        self.cover.set_url("")
        self.set_bitrate("")
        self._reset_progress()
        self._update_elide()
        self.set_liked(False)
        self._enable_controls(False)
        self.play_button.set_mode("play")
        self.set_playing(False)
        self.refresh_visuals()

    def show_message(self, title: str, subtitle: str = "") -> None:
        self._track = None
        self._track_id = None
        self._loading = False
        self._buffering = False
        self._busy_delay.stop()
        self._slow_timer.stop()
        self._slow_hint_ready = False
        self.slow_hint.hide()
        self.play_button.set_busy(False)
        self._title_text = title
        self._artist_text = subtitle
        self._ambient_colors = []
        self._cover_url_current = ""
        self.cover.set_url("")
        self._reset_progress()
        self._update_elide()
        self.set_liked(False)
        self._enable_controls(False)
        self.play_button.set_mode("play")
        self.set_playing(False)
        self.refresh_visuals()

    @property
    def is_loading(self) -> bool:
        return self._loading

    def set_loading(self, loading: bool, orbit: bool = False) -> None:
        self._loading = loading
        if loading:
            self._buffering = True
            self._slow_hint_ready = False
            self.slow_hint.hide()
            self._slow_timer.stop()
            if orbit:
                self._slow_timer.start(3000)
            self.play_button.set_busy_progress(0)
            self.play_button.set_busy(False)
            self._busy_delay.start(2000)
            self.play_button.set_mode("pause" if self._playing else "play")
            self.seek.setEnabled(False)
            self.seek_hover.hide()
            self._enable_controls(False)
            if self._track is None:
                self._title_text = "Собираем вашу орбиту…"
                self._artist_text = "Подбираем треки под вас"
                self._update_elide()
        else:
            self._buffering = False
            self._slow_timer.stop()
            self._slow_hint_ready = False
            self.slow_hint.hide()
            self._busy_delay.stop()
            self.play_button.set_busy(False)
            self.play_button.set_mode("pause" if self._playing else "play")
            self.seek.setEnabled(self._track is not None and self.seek.maximum() > 0)
            self._enable_controls(self._track is not None)

    def _activate_busy(self) -> None:
        if not self._buffering:
            return
        self.play_button.set_busy(True)
        # Долгую загрузку можно прервать переключением трека.
        self.prev_button.setEnabled(True)
        self.next_button.setEnabled(True)

    def _show_slow_hint(self) -> None:
        if not self._buffering:
            return
        self._slow_hint_ready = True
        if self._active_tab != "wave":
            self.slow_hint.hide()
            return
        self._layout_slow_hint()
        self.slow_hint.show()
        self.slow_hint.raise_()

    def _layout_slow_hint(self) -> None:
        geometry = self.play_button.geometry()
        if geometry.width() <= 0:
            return
        self.slow_hint.adjustSize()
        width = max(170, self.slow_hint.width())
        height = self.slow_hint.height()
        x = geometry.center().x() - width // 2
        y = geometry.top() - height - 8
        self.slow_hint.setGeometry(x, max(8, y), width, height)

    def release_loading(self) -> None:
        """Кнопки снова доступны, но индикаторы загрузки остаются."""
        self._loading = False
        self.play_button.set_mode("pause" if self._playing else "play")
        self.seek.setEnabled(self._track is not None and self.seek.maximum() > 0)
        self._enable_controls(self._track is not None)

    def set_load_progress(self, value: int) -> None:
        if not self._buffering:
            return
        value = max(0, min(100, int(value)))
        self.play_button.set_busy_progress(value)

    def set_playing(self, playing: bool) -> None:
        self._playing = playing
        if not self._loading:
            self.play_button.set_mode("pause" if playing else "play")
        self._sync_orbit_cover_spin()
        if self.disk_overlay.isVisible():
            self._set_player_visible(self._disk_player_visible())
            self._layout_disk_overlay()
            self._raise_download_indicator()

    def set_liked(self, liked: bool) -> None:
        self._liked = liked
        self.like_button.set_active(liked)

    def set_seek_markers(self, markers) -> None:  # noqa: ANN001
        self.seek.set_markers(markers)

    def set_position(self, position: int) -> None:
        if self._seeking:
            if QApplication.mouseButtons() & Qt.MouseButton.LeftButton:
                return
            # Отпускание могло потеряться при смене трека или скрытии окна.
            self._seeking = False
            self.seek.cancel_drag()
        position = max(0, min(int(position), self.seek.maximum()))
        self._position = position
        self.seek.setValue(position)
        self.time_current.setText(format_duration(position))
        self._update_time_total()

    def set_duration(self, duration: int) -> None:
        self._duration = max(0, int(duration))
        self.seek.setRange(0, self._duration)
        self._update_time_total()
        self.seek.setEnabled(
            self._track is not None and duration > 0 and not self._loading
        )

    def _toggle_remaining(self) -> None:
        self._show_remaining = not self._show_remaining
        self._update_time_total()

    def _update_time_total(self) -> None:
        if self._show_remaining:
            left = max(0, self._duration - self._position)
            self.time_total.setText(f"−\u2009{format_duration(left)}")
            self.time_total.setToolTip("Показать длительность трека")
        else:
            self.time_total.setText(format_duration(self._duration))
            self.time_total.setToolTip("Показать, сколько осталось")

    def _reset_progress(self) -> None:
        self._seeking = False
        self.seek.cancel_drag()
        self.seek.clear_markers()
        self._position = 0
        self._duration = 0
        self.seek.setRange(0, 0)
        self.seek.setValue(0)
        self.seek.setEnabled(False)
        self.time_current.setText("0:00")
        self._update_time_total()
        self.seek_hover.hide()

    def _on_seek_pressed(self) -> None:
        self._seeking = True

    def _on_seek_moved(self, value: int) -> None:
        self._position = max(0, int(value))
        self.time_current.setText(format_duration(value))
        self._update_time_total()

    def _on_seek_released(self) -> None:
        self._seeking = False
        self.seekRequested.emit(self.seek.value())

    def _on_like_clicked(self) -> None:
        if self._track is not None:
            self.likeRequested.emit(not self._liked)

    def _enable_controls(self, enabled: bool) -> None:
        for button in (
            self.dislike_button,
            self.prev_button,
            self.play_button,
            self.next_button,
            self.like_button,
        ):
            button.setEnabled(enabled)
        if self._offline_mode:
            self.like_button.setEnabled(False)
            self.dislike_button.setEnabled(False)

    # ------------------------------------------------------------------ menu

    def _build_profile_menu(self) -> QMenu:
        menu = self._make_menu()
        # В офлайне аккаунт недоступен: не показываем ни ник, ни почту,
        # ни выход — только локальные пункты меню.
        if not self._offline_mode:
            self._add_profile_header(menu)
            logout = menu.addAction("Выйти")
            logout.triggered.connect(self.logoutRequested.emit)
            menu.addSeparator()
        settings = menu.addAction("Настройки")
        settings.triggered.connect(self.settingsRequested.emit)
        if not self._guest_mode:
            downloads = menu.addAction("Загрузки")
            downloads.triggered.connect(self.downloadsRequested.emit)
        if not self._guest_mode:
            offline = menu.addAction("Офлайн-режим")
            offline.setCheckable(True)
            offline.setChecked(self._offline_mode)
            offline.toggled.connect(self.offlineModeToggled.emit)
        return menu

    def _add_profile_header(self, menu: QMenu) -> None:
        """Ник и почта отдельными строками — без обрезки в пунктах меню."""
        name = str(self._profile.get("name") or "Слушатель")
        email = str(
            self._profile.get("email") or self._profile.get("login") or ""
        )
        plus_text = (
            "Подписка: активна"
            if self._profile.get("has_plus")
            else "Подписка: не активна"
        )
        header = QWidget(menu)
        header.setObjectName("profileMenuHeader")
        header.setAttribute(
            Qt.WidgetAttribute.WA_TransparentForMouseEvents, True
        )
        layout = QVBoxLayout(header)
        layout.setContentsMargins(14, 6, 18, 6)
        layout.setSpacing(2)
        name_label = QLabel(name, header)
        name_label.setObjectName("profileMenuName")
        layout.addWidget(name_label)
        if email:
            email_label = QLabel(email, header)
            email_label.setObjectName("profileMenuEmail")
            layout.addWidget(email_label)
        plus_label = QLabel(plus_text, header)
        plus_label.setObjectName("profileMenuPlus")
        layout.addWidget(plus_label)
        action = QWidgetAction(menu)
        action.setDefaultWidget(header)
        menu.addAction(action)

    def _show_profile_menu(self) -> None:
        menu = self._build_profile_menu()
        size = menu.sizeHint()
        position = self.profile_button.mapToGlobal(
            QPoint(
                self.profile_button.width() - size.width(),
                self.profile_button.height() + 8,
            )
        )
        menu.exec(position)

    # ------------------------------------------------------------------ paint

    @staticmethod
    def _cover_url(track: Track) -> str:
        return cover_url(track, "600x600")

    def _update_ambient(self, pixmap) -> None:  # noqa: ANN001
        self._ambient_colors = self._palette_from_pixmap(pixmap)
        QTimer.singleShot(0, self.refresh_visuals)

    @staticmethod
    def _vivid(color: QColor) -> QColor:
        """Для светлой темы усиливает насыщенность, иначе цвет «выцветает»."""
        hue, saturation, value, _ = color.getHsv()
        if hue < 0:
            hue = 45
        return QColor.fromHsv(
            hue,
            min(255, int(saturation * 1.22) + 28),
            min(255, max(value, 205)),
        )

    def refresh_visuals(self) -> None:
        """Перерисовывает страницу целиком, чтобы не оставалось старых кусков."""
        self.update()
        for child in self.findChildren(QWidget):
            child.update()
        if self.isVisible():
            self.window().repaint()

    @staticmethod
    def _palette_from_pixmap(pixmap) -> list[QColor]:  # noqa: ANN001
        """Берёт только те оттенки, которые реально есть на обложке."""
        image = pixmap.scaled(
            40,
            40,
            Qt.AspectRatioMode.IgnoreAspectRatio,
            Qt.TransformationMode.SmoothTransformation,
        ).toImage()

        buckets: dict[int, list[tuple[int, int, int, int]]] = {}
        total_r = total_g = total_b = 0
        count = 0
        for y in range(image.height()):
            for x in range(image.width()):
                color = image.pixelColor(x, y)
                if color.alpha() < 128:
                    continue
                total_r += color.red()
                total_g += color.green()
                total_b += color.blue()
                count += 1
                hue, saturation, value, _ = color.getHsv()
                if hue < 0 or saturation < 22 or value < 16:
                    continue
                key = (hue * 18) // 360
                weight = saturation * max(value, 24)
                buckets.setdefault(key, []).append(
                    (color.red(), color.green(), color.blue(), weight)
                )

        ranked = sorted(
            buckets.values(),
            key=lambda items: sum(item[3] for item in items),
            reverse=True,
        )
        picked: list[QColor] = []
        for items in ranked:
            weight = sum(item[3] for item in items)
            if not weight:
                continue
            red = sum(item[0] * item[3] for item in items) // weight
            green = sum(item[1] * item[3] for item in items) // weight
            blue = sum(item[2] * item[3] for item in items) // weight
            color = QColor(red, green, blue)
            hue, saturation, value, _ = color.getHsv()
            if hue < 0:
                continue
            if any(
                min(abs(hue - other.hue()), 360 - abs(hue - other.hue())) < 22
                for other in picked
            ):
                continue
            picked.append(
                QColor.fromHsv(
                    hue,
                    min(255, max(115, saturation + 25)),
                    min(242, max(150, value + 40)),
                )
            )
            if len(picked) >= 3:
                break

        if not picked:
            if count:
                average = QColor(
                    total_r // count, total_g // count, total_b // count
                )
                hue, saturation, value, _ = average.getHsv()
                if hue < 0:
                    hue = 45
                return [
                    QColor.fromHsv(hue % 360, 45, 215),
                    QColor.fromHsv(hue % 360, 28, 235),
                    QColor.fromHsv((hue + 24) % 360, 36, 200),
                ]
            return [QColor.fromHsv(45, 200, 225)]

        base = picked[0]
        base_hue, base_sat, base_val, _ = base.getHsv()
        while len(picked) < 3:
            shift = (20, -20, 40)[len(picked) - 1]
            picked.append(
                QColor.fromHsv(
                    (base_hue + shift) % 360,
                    base_sat,
                    max(120, base_val - 12),
                )
            )
        return picked[:3]

    def _update_elide(self) -> None:
        width = max(220, min(680, self.width() - 160))
        self.title_label.setText(
            self.title_label.fontMetrics().elidedText(
                self._title_text, Qt.TextElideMode.ElideRight, width
            )
        )
        self.artist_label.setText(
            self.artist_label.fontMetrics().elidedText(
                self._artist_text, Qt.TextElideMode.ElideRight, width
            )
        )

    def minimumSizeHint(self) -> QSize:  # noqa: N802
        return QSize(0, 0)

    def _update_page_margins(self) -> None:
        width_ratio = max(
            0.0, min(1.0, (self.width() - 620) / 280.0)
        )
        height_ratio = max(
            0.0, min(1.0, (self.height() - 520) / 430.0)
        )
        horizontal = int(round(10 + 18 * width_ratio))
        top = int(round(8 + 8 * height_ratio))
        margins = (horizontal, top, horizontal, 0)
        current = self._page_layout.contentsMargins()
        if (
            current.left(),
            current.top(),
            current.right(),
            current.bottom(),
        ) != margins:
            self._page_layout.setContentsMargins(*margins)
            self._page_layout.activate()

    def resizeEvent(self, event) -> None:  # noqa: N802
        super().resizeEvent(event)
        self._update_page_margins()
        self._fit_cover()
        if hasattr(self, "seek_hover"):
            self.seek_hover.hide()
        self._update_elide()
        self._layout_nav()
        self._layout_bitrate()
        self._layout_sound_extra()
        self._layout_likes_overlay()
        self._layout_disk_overlay()
        self._layout_pinned_waves()
        self._layout_album_overlay()
        self._layout_albums_overlay()
        self._layout_search_overlay()
        self._layout_download_indicator()
        self._reposition_timer_panel()
        if self.timer_panel.isVisible():
            self.timer_panel.raise_()
            QTimer.singleShot(0, self._reposition_timer_panel)
        if self.slow_hint.isVisible():
            self._layout_slow_hint()
        self._schedule_resize_repaint()
        QTimer.singleShot(0, self._layout_nav)

    def showEvent(self, event) -> None:  # noqa: N802
        super().showEvent(event)
        self._nav_hover_timer.start()
        if hasattr(self, "_cover_menu_timer"):
            self._cover_menu_timer.start()
        self._schedule_resize_repaint()
        self._sync_ambient_timer()
        QTimer.singleShot(0, self._layout_nav)

    def _schedule_resize_repaint(self) -> None:
        """После изменения размера перерисовываем экран целиком.

        Иначе эмбиент остаётся посчитанным от старой геометрии обложки и
        рядом с конвертом и названием остаются визуальные артефакты.
        """
        if self._resize_repaint_pending:
            return
        self._resize_repaint_pending = True
        QTimer.singleShot(0, self._repaint_after_resize)

    def _repaint_after_resize(self) -> None:
        self._resize_repaint_pending = False
        self._fit_cover()
        self._layout_speed_buttons()
        self._update_elide()
        self._layout_nav()
        self._layout_bitrate()
        self._layout_sound_extra()
        self._layout_likes_overlay()
        self._layout_disk_overlay()
        self._layout_search_overlay()
        if self.slow_hint.isVisible():
            self._layout_slow_hint()
        self.update()
        for widget in (
            self.cover_holder,
            self.title_label,
            self.artist_label,
            self.bitrate_label,
        ):
            widget.update()
        for overlay in (
            self.likes_overlay,
            self.album_overlay,
            self.albums_overlay,
            self.search_overlay,
        ):
            if overlay.isVisible():
                overlay.update()

    def attach_likes(self, widget: QWidget) -> None:
        self.likes_layout.addWidget(widget)

    def attach_disk(self, widget: QWidget) -> None:
        self.disk_layout.addWidget(widget)

    def attach_album(self, page: QWidget) -> None:
        self.album_page_widget = page
        self.album_layout.addWidget(page)

    def attach_albums(self, page: QWidget) -> None:
        self.albums_page_widget = page
        self.albums_layout.addWidget(page)

    def _on_global_back(self) -> None:
        if self._album_visible:
            self.albumBackRequested.emit()
            return
        if self._albums_visible:
            self.albumsBackRequested.emit()
            return
        if not self.search_overlay.isVisible():
            return
        if self._echo_view == "playlist":
            self.show_playlist_view(False)
        elif self._echo_view == "category":
            self._close_category()

    def _update_global_back(self) -> None:
        if not hasattr(self, "back_button"):
            return
        show = self._album_visible or self._albums_visible
        if not show and self.search_overlay.isVisible():
            show = self._echo_view in {"category", "playlist"}
        self.back_button.setVisible(bool(show))
        # Появление/скрытие кнопки «назад» меняет ширину nav_widget;
        # пересчитываем позиции вкладок относительно центра окна.
        self._sync_nav_after_back()
        QTimer.singleShot(0, self._sync_nav_after_back)

    def _sync_nav_after_back(self) -> None:
        self._page_layout.activate()
        self._layout_nav()

    def show_albums(self, show: bool) -> None:
        self._set_ambient_enabled(not show)
        self._albums_visible = bool(show)
        if show:
            self._collapse_sound_panel()
            self.close_timer_panel()
            self.search_overlay.hide()
            self.likes_overlay.hide()
            self.album_overlay.hide()
            self._album_visible = False
            self.pinned_waves.hide()
            self._set_player_visible(self._album_playback_active)
            self._layout_albums_overlay()
            self.albums_overlay.show()
            self.albums_overlay.raise_()
            self._hide_wave_hover()
            self._raise_download_indicator()
        else:
            self.albums_overlay.hide()
            self._hide_wave_hover()
            if not self._album_visible:
                desired = self._surface_player_visible()
                self._set_player_visible(True if desired is None else desired)
            self._layout_pinned_waves()
            self._raise_pinned_waves()
            self._raise_download_indicator()
        self._update_global_back()
        self.update()

    def set_album_playback_active(self, active: bool) -> None:
        """Не скрывать плеер на «Всех альбомах», если играет трек альбома."""
        active = bool(active)
        if active == self._album_playback_active:
            return
        self._album_playback_active = active
        if not self._albums_visible:
            return
        self._set_player_visible(active)
        self._layout_albums_overlay()
        self._raise_download_indicator()

    def _layout_albums_overlay(self) -> None:
        if not hasattr(self, "albums_overlay") or not self._albums_visible:
            return
        anchor = self.profile_button.mapTo(
            self, QPoint(0, self.profile_button.height())
        )
        y = anchor.y() + 10
        if self._bottom_player_visible:
            player_top = self._player_buttons_top()
            bottom = player_top - 12
        else:
            bottom = self.height() - 12
        height = max(0, bottom - y)
        self.albums_overlay.setGeometry(0, y, self.width(), height)
        self.albums_overlay.raise_()
        self._raise_download_indicator()
        self._raise_timer_panel()

    def show_album(self, show: bool) -> None:
        self._set_ambient_enabled(not show)
        self._album_visible = bool(show)
        if show:
            self._collapse_sound_panel()
            self.close_timer_panel()
            self.search_overlay.hide()
            self.likes_overlay.hide()
            self.albums_overlay.hide()
            self._albums_visible = False
            self.pinned_waves.hide()
            self._set_player_visible(True)
            self._layout_album_overlay()
            self.album_overlay.show()
            self.album_overlay.raise_()
            self._hide_wave_hover()
            self._raise_download_indicator()
        else:
            self.album_overlay.hide()
            self._hide_wave_hover()
            if not self._albums_visible:
                desired = self._surface_player_visible()
                self._set_player_visible(True if desired is None else desired)
            self._layout_pinned_waves()
            self._raise_pinned_waves()
            self._raise_download_indicator()
        self._update_global_back()
        self.update()

    def _layout_album_overlay(self) -> None:
        if not hasattr(self, "album_overlay") or not self._album_visible:
            return
        anchor = self.profile_button.mapTo(
            self, QPoint(0, self.profile_button.height())
        )
        y = anchor.y() + 10
        if self._bottom_player_visible:
            player_top = self._player_buttons_top()
            bottom = player_top - 12
        else:
            bottom = self.height() - 12
        height = max(0, bottom - y)
        self.album_overlay.setGeometry(0, y, self.width(), height)
        if self.album_page_widget is not None:
            self.album_page_widget.set_available_height(height)
        self.album_overlay.raise_()
        self._raise_download_indicator()
        self._raise_timer_panel()

    def set_account_available(self, available: bool) -> None:
        """Без аккаунта блокирует Поиск и Звёзды, оставляя плеер."""
        locked = not bool(available)
        self.tab_search.set_locked(locked)
        self.tab_orbit.set_locked(locked, show_icon=False)
        self.tab_stars.set_locked(locked)
        if locked:
            hint = "Войдите в аккаунт"
            self.tab_search.setToolTip(hint)
            self.tab_orbit.setToolTip("")
            self.tab_stars.setToolTip(hint)
        else:
            self.tab_search.setToolTip("")
            self.tab_orbit.setToolTip("")
            self.tab_stars.setToolTip("")

    def set_orbit_available(self, available: bool) -> None:
        self.tab_orbit.set_locked(
            not bool(available), show_icon=False
        )
        self.tab_orbit.setToolTip("")

    def set_disk_ready(self, ready: bool) -> None:
        """Разрешает меню «⋯» в «Проводнике» после сканирования."""
        ready = bool(ready)
        if ready == self._disk_ready:
            return
        self._disk_ready = ready
        self._apply_local_player_buttons()

    def set_guest_mode(self, guest: bool) -> None:
        self._guest_mode = bool(guest)
        self.set_tab_visible("search", not self._guest_mode)
        self.set_tab_visible("likes", not self._guest_mode)
        if self._local_orbit:
            # После входа крестик появляется, после выхода — снова нет.
            self.set_orbit_caption(
                "Орбита - Проводник", closable=not self._guest_mode
            )

    def set_tab_visible(self, mode: str, visible: bool) -> None:
        pill = {
            "search": self.tab_search,
            "wave": self.tab_orbit,
            "likes": self.tab_stars,
            "disk": self.tab_disk,
        }.get(mode)
        if pill is None:
            return
        pill.setVisible(bool(visible))
        self._layout_nav()

    def show_disk(self, show: bool) -> None:
        show = bool(show)
        self._set_ambient_enabled(not show)
        if show:
            self.search_overlay.hide()
            self.likes_overlay.hide()
            self.album_overlay.hide()
            self._album_visible = False
            self.albums_overlay.hide()
            self._albums_visible = False
            self.pinned_waves.hide()
            # Плеер занимает место, только если что-то играет или открыт
            # список треков, из которого можно запустить воспроизведение.
            self._set_player_visible(self._disk_player_visible())
            if not self._disk_player_visible():
                # В «Проводнике» без трека не должно оставаться ни плеера,
                # ни формата/битрейта от предыдущего раздела.
                self._bitrate_text = ""
                self._format_text = ""
                self.bitrate_label.setText("")
                self.bitrate_label.hide()
            self._collapse_sound_panel()
            self.close_timer_panel()
            self._hide_wave_hover()
            self._layout_disk_overlay()
            self.disk_overlay.show()
            self.disk_overlay.raise_()
            self._raise_download_indicator()
        else:
            self.disk_overlay.hide()
            self._hide_wave_hover()
            self._raise_download_indicator()
        self._update_global_back()
        self.update()

    def _player_buttons_top(self) -> int:
        """Верх видимых кнопок плеера; скрытые не тянут раскладку вверх."""
        buttons = (
            self.speaker_button,
            self.dislike_button,
            self.prev_button,
            self.play_button,
            self.next_button,
            self.like_button,
            self.more_button,
        )
        visible = [button for button in buttons if button.isVisible()]
        if not visible:
            return self.height()
        return min(
            button.mapTo(self, QPoint(0, 0)).y() for button in visible
        )

    def _layout_disk_overlay(self) -> None:
        if not hasattr(self, "disk_overlay"):
            return
        anchor = self.profile_button.mapTo(
            self, QPoint(0, self.profile_button.height())
        )
        y = anchor.y() + 10
        if self._bottom_player_visible:
            player_top = self._player_buttons_top()
            bottom = max(y, player_top - 12)
        else:
            bottom = self.height() - 12
        self.disk_overlay.setGeometry(
            0, y, self.width(), max(0, bottom - y)
        )
        if self.disk_overlay.isVisible():
            self.disk_overlay.raise_()
        self._raise_timer_panel()

    def _raise_timer_panel(self) -> None:
        if (
            hasattr(self, "timer_panel")
            and self.timer_panel.isVisible()
        ):
            self.timer_panel.raise_()

    def show_likes(self, show: bool) -> None:
        self._set_ambient_enabled(not show)
        if show:
            self.search_overlay.hide()
            self.disk_overlay.hide()
            self.album_overlay.hide()
            self._album_visible = False
            self.albums_overlay.hide()
            self._albums_visible = False
            self._set_player_visible(self._likes_player_visible())
            self._collapse_sound_panel()
            self.close_timer_panel()
            self._layout_likes_overlay()
            self.likes_overlay.show()
            self.likes_overlay.raise_()
            self.pinned_waves.hide()
            self._hide_wave_hover()
            self._raise_download_indicator()
        else:
            self.likes_overlay.hide()
            if (
                not self.search_overlay.isVisible()
                and not self._album_visible
                and not self._albums_visible
            ):
                desired = self._surface_player_visible()
                self._set_player_visible(True if desired is None else desired)
            self._hide_wave_hover()
            self._raise_download_indicator()
        self.update()

    def _set_ambient_enabled(self, enabled: bool) -> None:
        enabled = bool(enabled)
        if self._ambient_enabled == enabled:
            return
        self._ambient_enabled = enabled
        self._sync_ambient_timer()

    def set_ambient_enabled(self, enabled: bool) -> None:
        enabled = bool(enabled)
        if self._ambient_enabled == enabled:
            self._sync_ambient_timer()
            return
        self._set_ambient_enabled(enabled)
        self.update()

    def set_animated_ambient(self, enabled: bool) -> None:
        enabled = bool(enabled)
        if enabled == getattr(self, "_ambient_animated", True):
            self._sync_ambient_timer()
            return
        self._ambient_animated = enabled
        self._ambient_phase = 0.0
        self._ambient_last_tick = 0.0
        self._sync_ambient_timer()
        self.update()

    def _ambient_should_run(self) -> bool:
        if not getattr(self, "_ambient_animated", False):
            return False
        if not getattr(self, "_ambient_enabled", False):
            return False
        if getattr(self, "_active_tab", None) != "wave":
            return False
        if not self.isVisible():
            return False
        try:
            window = self.window()
            if window is not None and window.isMinimized():
                return False
        except RuntimeError:
            return False
        return True

    def _sync_ambient_timer(self) -> None:
        timer = getattr(self, "_ambient_timer", None)
        if timer is None:
            return
        if self._ambient_should_run():
            if not timer.isActive():
                self._ambient_last_tick = time.perf_counter()
                timer.start()
        elif timer.isActive():
            timer.stop()

    def _advance_ambient(self) -> None:
        now = time.perf_counter()
        last = self._ambient_last_tick or now
        self._ambient_last_tick = now
        if not self._ambient_should_run():
            self._sync_ambient_timer()
            return
        dt = max(0.0, min(0.25, now - last))
        self._ambient_phase = (self._ambient_phase + dt) % 86400.0
        self.update()

    def ensure_player_visible(self) -> None:
        """Показывает нижний плеер для трека текущей вкладки."""
        self._set_player_visible(True)

    def set_global_playback_active(self, active: bool) -> None:
        """Держит нижний плеер видимым, пока играет общий трек.

        При переключении вкладок у новой вкладки может не быть своего
        выбранного трека, но музыка продолжает звучать с прежней.
        """
        active = bool(active)
        if active == self._global_playback_active:
            return
        self._global_playback_active = active
        if active:
            self._set_player_visible(True)
            return
        desired = self._surface_player_visible()
        self._set_player_visible(True if desired is None else desired)

    def _set_player_visible(self, visible: bool) -> None:
        """Скрывает нижний плеер на главном экране «Поиска»."""
        if not hasattr(self, "play_button"):
            return
        visible = bool(visible) or self._global_playback_active
        self._bottom_player_visible = visible
        for widget in (
            self.speaker_button,
            self.dislike_button,
            self.prev_button,
            self.play_button,
            self.next_button,
            self.like_button,
            self.more_button,
            self.speed_reset_cell,
            self.speed_down_button,
            self.speed_up_button,
            self.timer_button,
            self.repeat_button,
            self.time_current,
            self.seek,
            self.time_total,
        ):
            local_hidden = self._hides_like_buttons() and widget in {
                self.dislike_button,
                self.like_button,
            }
            widget.setVisible(visible and not local_hidden)
        self._apply_player_action_button()
        if visible:
            self._layout_bitrate()
        else:
            self.bitrate_label.hide()
        if not visible:
            self.seek_hover.hide()
            self.volume_slider.hide()
            self.eq_button.hide()
            self.quality_button.hide()
            self.sound_extra.hide()
            self.slow_hint.hide()
            self.download_indicator.hide()
            self._collapse_sound_panel()
            self.close_timer_panel()
        else:
            QTimer.singleShot(0, self._relayout_player_controls)
        self._layout_search_overlay()
        self._layout_nav()
        # Кнопка Play могла только что появиться: раскладка ещё не
        # пересчитала её геометрию, поэтому центрируем вкладку повторно.
        QTimer.singleShot(0, self._layout_nav)
        self.update()

    def _relayout_player_controls(self) -> None:
        """Пересчитывает ручной ряд таймера/скорости после показа плеера."""
        if not self._bottom_player_visible:
            return
        self._fit_controls()
        self._layout_speed_buttons()
        self._layout_download_indicator()
        self._layout_search_overlay()
        self.update()

    def _likes_player_visible(self) -> bool:
        # Плеер «Звёзд» виден только при выбранном/запущенном треке.
        return bool(self._likes_playback_active)

    def set_likes_playback_active(self, active: bool) -> None:
        """Показывает плеер на плитках «Звёзд», если оттуда играет трек."""
        active = bool(active)
        if active == self._likes_playback_active:
            return
        self._likes_playback_active = active
        if not self.likes_overlay.isVisible():
            return
        self._set_player_visible(self._likes_player_visible())
        self._layout_likes_overlay()
        self._raise_download_indicator()

    def set_likes_tracks_visible(self, visible: bool) -> None:
        """Плеер в «Звёздах» не зависит от показа списка, только от трека."""
        self._likes_tracks_visible = bool(visible)
        if not self.likes_overlay.isVisible():
            return
        self._set_player_visible(self._likes_player_visible())
        self._layout_likes_overlay()
        self._raise_download_indicator()

    def set_disk_tracks_visible(self, visible: bool) -> None:
        """Плеер в «Проводнике» нужен для списка треков или звучащего трека."""
        self._disk_tracks_visible = bool(visible)
        # Фоновое сканирование каталога может прийти уже после ухода из
        # «Проводника» и не должно прятать плеер другой вкладки.
        if self._disk_mode or self.disk_overlay.isVisible():
            self._set_player_visible(self._disk_player_visible())
            self._layout_disk_overlay()
        self._raise_download_indicator()

    def set_disk_track_active(self, active: bool) -> None:
        """Есть ли выбранный локальный трек (играет или на паузе)."""
        self._disk_track_active = bool(active)
        if self._disk_mode or self.disk_overlay.isVisible():
            self._set_player_visible(self._disk_player_visible())
            self._layout_disk_overlay()
        self._raise_download_indicator()

    def _disk_player_visible(self) -> bool:
        """Плеер «Проводника» показывается только при выбранном треке."""
        return bool(self._disk_track_active)

    def _surface_player_visible(self) -> bool | None:
        """Нужен ли плеер на поверхности, которая сейчас видна.

        ``None`` означает, что поверхность не задаёт своё правило
        (например, «Орбита») — тогда плеер показывается как раньше.
        """
        if self._disk_mode:
            return self._disk_player_visible()
        if self.search_overlay.isVisible():
            return self._echo_player_visible()
        if self.likes_overlay.isVisible():
            return self._likes_player_visible()
        if self._albums_visible:
            return bool(self._album_playback_active)
        if self._album_visible:
            return True
        return None

    def _echo_player_visible(self) -> bool:
        """Плеер в «Поиске» виден только при выбранном/запущенном треке."""
        return self._echo_playback_id is not None

    def _sync_echo_player_visibility(self) -> None:
        if not hasattr(self, "play_button"):
            return
        if not self.search_overlay.isVisible():
            desired = self._surface_player_visible()
            self._set_player_visible(True if desired is None else desired)
            return
        # Нижний плеер нужен только там, где реально есть список треков.
        self._set_player_visible(self._echo_player_visible())

    def show_search(self, show: bool) -> None:
        """Показывает вкладку «Поиск» или возвращает экран орбиты."""
        show = bool(show)
        self._set_ambient_enabled(not show)
        if show:
            self.album_overlay.hide()
            self._album_visible = False
            self.albums_overlay.hide()
            self._albums_visible = False
            self.likes_overlay.hide()
            self.disk_overlay.hide()
            self.pinned_waves.hide()
            self._collapse_sound_panel()
            self.close_timer_panel()
            self._hide_wave_hover()
            self.search_overlay.show()
            self.search_overlay.raise_()
            self._sync_echo_player_visibility()
            self._layout_search_overlay()
            self._raise_download_indicator()
            if self._echo_catalog is None and not self._echo_catalog_loading:
                self._echo_catalog_loading = True
                self.catalogRequested.emit()
        else:
            self.search_overlay.hide()
            self._sync_echo_player_visibility()
            self._hide_wave_hover()
            self._layout_pinned_waves()
            self._raise_pinned_waves()
            self._raise_download_indicator()
        self._update_global_back()
        self.update()

    def _layout_search_overlay(self) -> None:
        if not hasattr(self, "search_overlay") or not self.search_overlay.isVisible():
            return
        nav_bottom = self.nav_widget.mapTo(
            self, QPoint(0, self.nav_widget.height())
        ).y()
        y = nav_bottom + 10
        if self._bottom_player_visible:
            player_top = self._player_buttons_top()
            bottom = player_top - 12
        else:
            bottom = self.height() - 12
        height = max(0, bottom - y)
        self.search_overlay.setGeometry(0, y, self.width(), height)
        self.search_overlay.raise_()
        if hasattr(self, "search_view_button"):
            self.search_view_button.move(
                max(8, self.search_overlay.width() - 28 - 42), 36
            )
            self.search_view_button.raise_()
        self._raise_download_indicator()
        if self.timer_panel.isVisible():
            self.timer_panel.raise_()

    # -------------------------------------------------------------- «Поиск»

    def has_echo_catalog(self) -> bool:
        return self._echo_catalog is not None

    def playlist_request_token(self) -> int:
        """Номер открытия плейлиста: старые ответы больше не применяются."""
        return self._playlist_request

    def _show_echo_view(self, view: str) -> None:
        view = view if view in {"home", "search", "category", "playlist"} else "home"
        self._echo_view = view
        self._echo_playlist_visible = view == "playlist"
        self.search_row_widget.setVisible(view in {"home", "search"})
        self.echo_home_view.setVisible(view == "home")
        self.echo_search_view.setVisible(view == "search")
        self.echo_category_view.setVisible(view == "category")
        self.echo_playlist_view.setVisible(view == "playlist")
        if hasattr(self, "_search_root"):
            self._search_root.setContentsMargins(
                28, 19 if view == "category" else 26, 28, 14
            )
        self._update_global_back()
        self._sync_echo_player_visibility()
        self._schedule_missing_cover_checks()
        self.search_overlay.update()
        self.update()

    def retry_missing_covers(self) -> int:
        """Перезапускает загрузку видимых обложек, которые не появились."""
        retried = 0
        for view in self.findChildren(CoverView):
            if not view.isVisible():
                continue
            if view.retry_missing_cover():
                retried += 1
        return retried

    def _schedule_missing_cover_checks(self) -> None:
        """Проверяет обложки после открытия экрана и раскладки плиток."""
        for delay in (0, 250, 900):
            QTimer.singleShot(delay, self.retry_missing_covers)

    def center_echo_track(
        self, track_id: int, animated: bool = True
    ) -> None:
        track_id = int(track_id)
        if self._echo_view == "playlist":
            if self._search_tiles_in_groups:
                self.echo_playlist_tiles.scroll_to_track(
                    track_id, animated=animated
                )
            else:
                self.echo_playlist_tracks.scroll_to_track(
                    track_id, animated=animated
                )
        elif self._echo_view == "search":
            self.echo_tracks.scroll_to_track(
                track_id, animated=animated
            )

    def set_search_tiles_in_groups(
        self, active: bool, notify: bool = False
    ) -> None:
        active = bool(active)
        changed = active != self._search_tiles_in_groups
        self._search_tiles_in_groups = active
        self.echo_playlist_stack.setCurrentWidget(
            self.echo_playlist_tiles
            if active
            else self.echo_playlist_tracks
        )
        self.echo_playlist_tiles.update()
        self.echo_playlist_tiles.scroll.viewport().update()
        self.echo_playlist_stack.update()
        if changed:
            # После смены списка на обложки (и обратно) остаёмся
            # на играющем треке, как и при смене размера плиток.
            self._center_echo_after_resize()
            QTimer.singleShot(0, self._center_echo_after_resize)
            QTimer.singleShot(60, self._center_echo_after_resize)
        if notify and changed:
            self.searchTilesChanged.emit(active)

    def _toggle_search_tiles(self, checked: bool) -> None:
        self.set_search_tiles_in_groups(checked, notify=True)

    @property
    def search_animated_covers(self) -> bool:
        return self._search_animated_covers

    def set_search_animated_covers(
        self, active: bool, notify: bool = False
    ) -> None:
        active = bool(active)
        changed = active != self._search_animated_covers
        self._search_animated_covers = active
        self.echo_playlist_tiles.set_animated_covers(active)
        self.echo_category_grid.set_animated_covers(active)
        for rail in self._echo_rails:
            rail.set_animated_covers(active)
        if self._echo_hero is not None:
            self._echo_hero.set_animated(active)
        if notify and changed:
            self.searchAnimatedCoversChanged.emit(active)

    def _toggle_search_animated_covers(self, checked: bool) -> None:
        self.set_search_animated_covers(checked, notify=True)

    @property
    def orbit_animated_covers(self) -> bool:
        return self._orbit_animated_covers

    def set_orbit_animated_covers(
        self, active: bool, notify: bool = False
    ) -> None:
        active = bool(active)
        changed = active != self._orbit_animated_covers
        self._orbit_animated_covers = active
        self.cover.set_animated_mode("disc" if active else None)
        self._sync_orbit_cover_spin()
        if changed:
            self._cover_shadow_pix = None
            self.cover.update()
            self.update()
            if notify:
                self.orbitAnimatedCoversChanged.emit(active)

    def _toggle_orbit_animated_covers(self, checked: bool) -> None:
        self.set_orbit_animated_covers(checked, notify=True)

    def _sync_orbit_cover_spin(self) -> None:
        self.cover.set_spinning(
            bool(
                self._orbit_animated_covers
                and self._playing
                and self._track is not None
            )
        )

    def set_search_tile_target(self, value: int) -> None:
        value = max(TILE_MIN, min(TILE_MAX, int(value)))
        if value == self._search_tile_target:
            return
        self._search_tile_target = value
        self.echo_playlist_tiles.set_tile_target(value)
        self.echo_category_grid.set_tile_target(value)
        for rail in self._echo_rails:
            rail.set_tile_target(value)
        self._center_echo_after_resize()
        QTimer.singleShot(0, self._center_echo_after_resize)
        QTimer.singleShot(60, self._center_echo_after_resize)

    def _center_echo_after_resize(self) -> None:
        """После смены размера плиток остаёмся на играющем треке."""
        track_id = self._echo_playback_id
        if track_id is None:
            return
        if self._echo_view in {"playlist", "search"}:
            self.center_echo_track(track_id, animated=False)
        elif self._echo_view in {"home", "category"}:
            self._center_echo_parent_playlist(
                self._echo_current_playlist_key(), self._echo_view
            )

    def _select_search_tile_target(self, value: int) -> None:
        self.set_search_tile_target(value)
        self.searchTileSizeChanged.emit(self._search_tile_target)

    def _window_global_bounds(self) -> QRect:
        """Границы окна приложения в глобальных координатах."""
        window = self.window()
        if window is not None:
            return QRect(
                window.mapToGlobal(QPoint(0, 0)), window.size()
            ).adjusted(8, 8, -8, -8)
        screen = QApplication.primaryScreen()
        if screen is not None:
            return screen.availableGeometry()
        return QRect(self.mapToGlobal(QPoint(0, 0)), self.size())

    def _build_search_view_menu(self) -> QMenu:
        menu = self._make_menu()
        action = menu.addAction("Обложки в категориях")
        action.setCheckable(True)
        action.setChecked(self._search_tiles_in_groups)
        action.triggered.connect(self._toggle_search_tiles)
        animated = menu.addAction("Анимированная обложка")
        animated.setCheckable(True)
        animated.setChecked(self._search_animated_covers)
        animated.triggered.connect(self._toggle_search_animated_covers)
        menu.addSeparator()
        add_tile_size_submenu(
            menu,
            self._search_tile_target,
            self._select_search_tile_target,
            open_left=True,
        )
        return menu

    def _open_search_view_menu(self) -> None:
        menu = self._build_search_view_menu()
        hint = menu.sizeHint()
        button = self.search_view_button
        point = button.mapToGlobal(
            QPoint(button.width(), button.height() + 4)
        )
        bounds = self._window_global_bounds()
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

    def show_playlist_view(self, show: bool, title: str = "") -> None:
        """Переключает «Поиск» между каталогом и треками плейлиста."""
        show = bool(show)
        if show:
            self._playlist_request += 1
            self.search_input.clearFocus()
            self._echo_playlist_return = (
                self._echo_view
                if self._echo_view in {"home", "category", "search"}
                else "home"
            )
            self._echo_playlist_loaded = False
            self.echo_playlist_title.setText(title)
            self.echo_playlist_status.setText("Собираем…")
            self.echo_playlist_tracks.clear_tracks()
            self.echo_playlist_tiles.clear_tracks()
            self.echo_playlist_tracks.setFocusPolicy(
                Qt.FocusPolicy.NoFocus
            )
            self._show_echo_view("playlist")
            return
        target = self._echo_playlist_return
        if target == "search" and not self.search_input.text().strip():
            target = "home"
        key = self._echo_current_playlist_key()
        self._show_echo_view(target)
        # Возврат из подборки не должен оставлять фокус в строке поиска.
        self.search_input.clearFocus()
        QTimer.singleShot(0, self.search_input.clearFocus)
        if target == "search":
            if self._echo_playback_id is not None:
                self.center_echo_track(
                    self._echo_playback_id, animated=False
                )
        else:
            self._center_echo_parent_playlist(key, target)
            if key:
                # После показа вьюпорт сетки/ленты может ещё не иметь
                # финального размера — повторяем центровку без анимации.
                for delay in (0, 60):
                    QTimer.singleShot(
                        delay,
                        lambda value=key, view=target: (
                            self._center_echo_parent_playlist(
                                value, view
                            )
                        ),
                    )

    def opened_playlist_key(self) -> str:
        """Ключ подборки, открытой сейчас в «Поиске»."""
        return self._playlist_pending_key

    def set_echo_active_playlist(self, key: str) -> None:
        """Запоминает подборку, из которой запущен текущий трек."""
        key = str(key or "")
        if key == self._echo_active_playlist_key:
            return
        self._echo_active_playlist_key = key
        self._apply_echo_playback()

    def _echo_current_playlist_key(self) -> str:
        """Ключ подборки, из которой играет текущий трек."""
        if self._echo_active_playlist_key:
            return self._echo_active_playlist_key
        if self._echo_view == "playlist":
            return self._playlist_pending_key
        return ""

    def _center_echo_parent_playlist(
        self, key: str, view: str
    ) -> None:
        if not key:
            return
        if view == "category":
            self.echo_category_grid.center_playlist(key)
        elif view == "home":
            self._center_echo_home_playlist(key)

    def _center_echo_home_playlist(self, key: str) -> None:
        if not key:
            return
        tile: QWidget | None = None
        if (
            self._echo_hero is not None
            and self._echo_hero.playlist_key == key
        ):
            target = 0
        else:
            target = None
            for rail in self._echo_rails:
                found = rail.tile_for_key(key)
                if found is not None:
                    tile = found
                    break
            if tile is None:
                return
            position = tile.mapTo(
                self.echo_home_content, QPoint(0, 0)
            )
            viewport = self.echo_home_view.viewport().height()
            target = (
                position.y()
                + tile.height() // 2
                - viewport // 2
            )
        bar = self.echo_home_view.verticalScrollBar()
        target = max(bar.minimum(), min(bar.maximum(), target))
        bar.setValue(target)

    def _emit_echo_search(self) -> None:
        self._echo_search_timer.stop()
        text = self.search_input.text().strip()
        if not text:
            self.echo_tracks.clear_tracks()
            self.set_echo_status("")
            self._show_echo_view("home")
            return
        self.echo_tracks.clear_tracks()
        self._show_echo_view("search")
        self.set_echo_status("Собираем…")
        self.searchRequested.emit(text)

    def _on_playlist_clicked(self, playlist: dict) -> None:
        if not isinstance(playlist, dict):
            return
        self._playlist_pending_key = _playlist_key(playlist)
        title = str(playlist.get("title") or "Плейлист")
        self.show_playlist_view(True, title)
        self._sync_echo_player_visibility()
        self.playlistRequested.emit(playlist)

    def _clear_flow(self) -> None:
        while self.echo_category_chips_layout.count():
            item = self.echo_category_chips_layout.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.deleteLater()
        self._echo_chip_buttons = []

    def _open_category(self, category: dict) -> None:
        if not isinstance(category, dict):
            return
        self._echo_category = dict(category)
        self.echo_category_title.setText(
            str(category.get("title") or "Подборки")
        )
        self._clear_flow()
        items = category.get("items") or []
        for item in items:
            if not isinstance(item, dict):
                continue
            tag = str(item.get("tag") or "").strip()
            title = str(item.get("title") or tag).strip()
            if not tag:
                continue
            button = QPushButton(title, self.echo_category_chips)
            button.setObjectName("echoChip")
            button.setCheckable(True)
            button.setCursor(Qt.CursorShape.PointingHandCursor)
            button.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            button.setFixedHeight(32)
            button.setProperty("tag", tag)
            button.clicked.connect(
                lambda _checked=False, value=tag, text=title: (
                    self._select_category_tag(value, text)
                )
            )
            self.echo_category_chips_layout.addWidget(button)
            self._echo_chip_buttons.append(button)
        self.echo_category_grid.clear()
        self.echo_category_status.setText("")
        self._show_echo_view("category")
        if items:
            first = items[0]
            self._select_category_tag(
                str(first.get("tag") or ""),
                str(first.get("title") or ""),
            )

    def _select_category_tag(self, tag: str, _title: str = "") -> None:
        tag = str(tag or "").strip()
        if not tag:
            return
        for button in self._echo_chip_buttons:
            button.setChecked(str(button.property("tag") or "") == tag)
        self.echo_category_status.setText("Собираем…")
        self.echo_category_grid.clear()
        self.genreRequested.emit(tag)

    def _close_category(self) -> None:
        self._echo_category = None
        self._show_echo_view("home")

    def set_echo_status(self, text: str) -> None:
        message = str(text or "")
        self.echo_status.setText(message)
        if self._echo_view == "category":
            self.echo_category_status.setText(message)
        elif self._echo_view == "playlist":
            self.echo_playlist_status.setText(message)

    def set_echo_catalog_error(self, message: str) -> None:
        self._echo_catalog_loading = False
        self._show_home_status(
            str(message or "").strip()
            or "Не удалось загрузить подборки"
        )

    def set_echo_catalog(self, catalog: dict | None) -> None:
        self._echo_catalog_loading = False
        self._echo_catalog = dict(catalog or {})
        self._render_echo_home()

    def _clear_layout(self, layout) -> None:  # noqa: ANN001
        while layout.count():
            item = layout.takeAt(0)
            widget = item.widget()
            if widget is not None:
                if widget is self.echo_home_status:
                    widget.hide()
                    continue
                widget.deleteLater()

    def _show_home_status(self, text: str) -> None:
        self._clear_layout(self.echo_home_layout)
        self.echo_home_status.setText(text)
        self.echo_home_status.show()
        self.echo_home_layout.addStretch(1)
        self.echo_home_layout.addWidget(
            self.echo_home_status, 0, Qt.AlignmentFlag.AlignHCenter
        )
        self.echo_home_layout.addStretch(1)

    def _add_echo_header(self, title: str) -> QLabel:
        label = QLabel(title, self.echo_home_content)
        label.setObjectName("echoSectionTitle")
        return label

    def _add_echo_rail(self, title: str, playlists: list[dict]) -> None:
        playlists = [item for item in playlists or [] if isinstance(item, dict)]
        if not playlists:
            return
        self.echo_home_layout.addWidget(self._add_echo_header(title))
        rail = PlaylistRail(self._loader, self.echo_home_content)
        rail.set_tile_target(self._search_tile_target)
        rail.set_animated_covers(self._search_animated_covers)
        rail.set_playlists(playlists)
        rail.set_playback(
            self._echo_playback_keys(), self._echo_playing
        )
        rail.selected.connect(self._on_playlist_clicked)
        self._echo_rails.append(rail)
        self.echo_home_layout.addWidget(rail)

    def _render_echo_home(self) -> None:
        view = self.echo_home_view
        bar = view.verticalScrollBar()
        old_value = bar.value()
        scroller = getattr(self, "_echo_home_scroller", None)
        if scroller is not None:
            scroller.stop()
        self._echo_home_render_token += 1
        token = self._echo_home_render_token
        view.setUpdatesEnabled(False)
        try:
            self._build_echo_home()
        finally:
            QTimer.singleShot(
                0,
                lambda: self._finish_echo_home_render(token, old_value),
            )

    def _finish_echo_home_render(
        self, token: int, old_value: int
    ) -> None:
        if token != self._echo_home_render_token:
            return
        view = self.echo_home_view
        self.echo_home_layout.activate()
        for layout in self.echo_home_content.findChildren(FlowLayout):
            layout.activate()
        self.echo_home_layout.activate()
        bar = view.verticalScrollBar()
        if old_value > 0:
            bar.setValue(min(old_value, bar.maximum()))
        else:
            bar.setValue(0)
        view.setUpdatesEnabled(True)
        view.viewport().update()

    def _build_echo_home(self) -> None:
        self._clear_layout(self.echo_home_layout)
        self._echo_rails = []
        self._echo_hero = None
        self.echo_home_status.hide()
        catalog = self._echo_catalog or {}
        season = catalog.get("season") or {}
        season_playlists = [
            item for item in season.get("playlists") or []
            if isinstance(item, dict)
        ]
        if season_playlists:
            hero = EchoHero(self._loader, self.echo_home_content)
            hero.set_animated(self._search_animated_covers)
            hero.set_playlist(
                str(season.get("title") or "Подборка"),
                season_playlists[0],
            )
            hero.set_playback(
                hero.playlist_key in self._echo_playback_keys(),
                self._echo_playing,
            )
            hero.clicked.connect(self._on_playlist_clicked)
            self._echo_hero = hero
            self.echo_home_layout.addWidget(hero)

        categories = catalog.get("categories") or []
        if categories:
            self.echo_home_layout.addWidget(
                self._add_echo_header("Категории")
            )
            holder = QWidget(self.echo_home_content)
            holder.setObjectName("echoCategoryStrip")
            holder_policy = holder.sizePolicy()
            holder_policy.setHeightForWidth(True)
            holder.setSizePolicy(holder_policy)
            flow = FlowLayout(holder, margin=0, spacing=12)
            for category in categories:
                if not isinstance(category, dict):
                    continue
                items = category.get("items") or []
                tile = CategoryTile(
                    str(category.get("title") or "Подборки"),
                    f"{len(items)} "
                    f"{_plural_word(len(items), 'подборка', 'подборки', 'подборок')}",
                    holder,
                )
                tile.clicked.connect(
                    lambda _checked=False, value=category: (
                        self._open_category(value)
                    )
                )
                flow.addWidget(tile)
            self.echo_home_layout.addWidget(holder)

        if len(season_playlists) > 1:
            self._add_echo_rail(
                "Сезонные подборки", season_playlists[1:]
            )

        country = catalog.get("country") or {}
        self._add_echo_rail(
            str(country.get("title") or "Популярное"),
            country.get("playlists") or [],
        )

        for section in catalog.get("sections") or []:
            if not isinstance(section, dict):
                continue
            self._add_echo_rail(
                str(section.get("title") or "Подборки"),
                section.get("items") or [],
            )

        if not self.echo_home_layout.count():
            self._show_home_status("Подборки пока не загрузились")
            return
        self.echo_home_layout.addStretch(1)

    def set_genre_playlists(self, playlists: list[dict]) -> None:
        """Показывает плейлисты выбранной подкатегории плитками."""
        if self._echo_view == "category":
            self.echo_category_grid.set_playlists(playlists)
            self.echo_category_grid.set_playback(
                self._echo_playback_keys(), self._echo_playing
            )
            self.echo_category_status.setText(
                f"Плейлистов: {len(playlists)}"
                if playlists
                else "Плейлистов нет"
            )
            self._schedule_missing_cover_checks()

    def set_genre_playlists_error(self, message: str) -> None:
        text = str(message or "").strip() or "Не удалось загрузить плейлисты"
        if self._echo_view == "category":
            self.echo_category_status.setText(text)
        else:
            self.set_echo_status(text)

    def set_echo_tracks(
        self, tracks: list[Track], liked_callback
    ) -> None:
        """Показывает результаты поиска треков."""
        self._show_echo_view("search")
        self.echo_tracks.set_tracks(tracks, liked_callback)
        self.set_echo_status(
            f"Треков: {len(tracks)}" if tracks else "Ничего не найдено"
        )
        self._sync_echo_player_visibility()
        self._schedule_missing_cover_checks()

    def set_echo_playlist_tracks(
        self, tracks: list[Track], liked_callback
    ) -> None:
        """Заполняет список треков открытого плейлиста."""
        self.echo_playlist_tracks.set_tracks(tracks, liked_callback)
        self.echo_playlist_tiles.set_tracks(tracks, liked_callback)
        self.echo_playlist_tracks.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self._echo_playlist_loaded = True
        self.echo_playlist_status.setText(
            f"Треков: {len(tracks)}" if tracks else "Треков нет"
        )
        key = self._playlist_pending_key
        if key:
            self._playlist_tracks[key] = {
                int(track.id) for track in tracks
            }
            while len(self._playlist_tracks) > 64:
                self._playlist_tracks.pop(
                    next(iter(self._playlist_tracks))
                )
        self._apply_echo_playback()
        self._sync_echo_player_visibility()
        self._schedule_missing_cover_checks()

    def set_echo_playback(
        self, track_id: int | None, playing: bool
    ) -> None:
        self._echo_playback_id = (
            None if track_id is None else int(track_id)
        )
        self._echo_playing = bool(playing)
        self._apply_echo_playback()
        self._sync_echo_player_visibility()

    def _echo_playback_keys(self) -> set[str]:
        if self._echo_playback_id is None or not self._echo_playing:
            return set()
        # Индикатор только на подборке, из которой запущен трек. Один
        # и тот же трек может быть в нескольких подборках, но играет
        # он из конкретной.
        key = self._echo_active_playlist_key
        return {key} if key else set()

    def _apply_echo_playback(self) -> None:
        keys = self._echo_playback_keys()
        playing = self._echo_playing
        for rail in self._echo_rails:
            rail.set_playback(keys, playing)
        self.echo_category_grid.set_playback(keys, playing)
        if self._echo_hero is not None:
            self._echo_hero.set_playback(
                self._echo_hero.playlist_key in keys, playing
            )

    def set_pinned_waves(
        self,
        pins: list[dict],
        active_id: int = 0,
    ) -> None:
        self.pinned_waves.set_pins(pins)
        self._hide_wave_hover()
        self._layout_pinned_waves()
        self.pinned_waves.after_layout()
        self._raise_pinned_waves()
        if self.pinned_waves.count and active_id:
            self.pinned_waves.set_state(active_id, False)

    def set_pinned_state(self, active_id: int, playing: bool) -> None:
        self.pinned_waves.set_state(active_id, playing)
        if self._active_tab == "wave":
            self._raise_pinned_waves()

    def set_track_downloaded(self, downloaded: bool) -> None:
        self._track_downloaded = bool(downloaded)

    def show_download_progress(
        self,
        current: int,
        total: int,
        paused: bool = False,
        *,
        top_y: int | None = None,
    ) -> None:
        self.download_indicator.set_progress(current, total, paused)
        if top_y is not None:
            self._download_indicator_y = int(top_y)
        self.download_indicator.show()
        self._layout_download_indicator()
        self.download_indicator.raise_()

    def hide_download_progress(self) -> None:
        self._download_indicator_anim.stop()
        self.download_indicator.hide()

    def shift_download_indicator(
        self,
        shift: int,
        animate: bool = True,
        *,
        top_y: int | None = None,
        reset_y: bool = False,
    ) -> None:
        """Сдвигает прогресс скачивания влево под верхним уведомлением."""
        shift = max(0, int(shift))
        changed = shift != self._download_indicator_shift
        self._download_indicator_shift = shift
        if top_y is not None:
            self._download_indicator_y = int(top_y)
        elif reset_y:
            self._download_indicator_y = None
        if changed or top_y is not None or reset_y:
            if self.download_indicator.isVisible():
                self._layout_download_indicator(animated=animate)

    def _layout_download_indicator(self, animated: bool = False) -> None:
        if not hasattr(self, "download_indicator"):
            return
        if not self.download_indicator.isVisible():
            return
        self.download_indicator.adjustSize()
        width = self.download_indicator.width()
        height = self.download_indicator.height()
        if self._download_indicator_y is not None:
            y = self._download_indicator_y
        else:
            nav = getattr(self, "nav_widget", None)
            if nav is not None:
                y = nav.mapTo(self, QPoint(0, nav.height())).y() + 4
            else:
                y = 8
        x = (self.width() - width) // 2 - self._download_indicator_shift
        x = max(8, min(self.width() - width - 8, x))
        y = max(8, min(self.height() - height - 8, y))
        target = QPoint(x, y)
        if not animated or not self.download_indicator.isVisible():
            self._download_indicator_anim.stop()
            self.download_indicator.move(target)
        elif self.download_indicator.pos() != target:
            self._download_indicator_anim.stop()
            self._download_indicator_anim.setStartValue(
                self.download_indicator.pos()
            )
            self._download_indicator_anim.setEndValue(target)
            self._download_indicator_anim.start()
        self.download_indicator.raise_()

    def _raise_download_indicator(self) -> None:
        if (
            hasattr(self, "download_indicator")
            and self.download_indicator.isVisible()
        ):
            self.download_indicator.raise_()

    def _layout_pinned_waves(self) -> None:
        if not hasattr(self, "pinned_waves"):
            return
        if (
            self._active_tab != "wave"
            or self._album_visible
            or self._albums_visible
            or self.pinned_waves.count == 0
        ):
            self.pinned_waves.hide()
            self._hide_wave_hover()
            return
        anchor_pos = self.back_button.mapTo(self, QPoint(0, 0))
        seek_pos = self.seek.mapTo(self, QPoint(0, 0))
        top = anchor_pos.y() + self.back_button.height() + 8
        bottom = seek_pos.y() - 10
        x = anchor_pos.x() - (self.pinned_waves.width() - BEAD_SIZE)
        height = max(BEAD_SIZE, bottom - top)
        self.pinned_waves.setGeometry(
            x, top, self.pinned_waves.width(), height
        )
        self.pinned_waves.show()
        self._raise_pinned_waves()

    def _raise_pinned_waves(self) -> None:
        if not hasattr(self, "pinned_waves"):
            return
        if (
            self._active_tab != "wave"
            or self._album_visible
            or self._albums_visible
            or self.pinned_waves.count == 0
        ):
            return
        self.pinned_waves.raise_()
        self.pinned_waves.show()

    def _show_wave_hover(
        self, _seed_id: int, text: str, pos: QPoint
    ) -> None:
        if not text:
            return
        self._wave_hover_timer.stop()
        local = self.mapFromGlobal(pos)
        self.wave_tip.setText(text)
        self.wave_tip.adjustSize()
        tip_x = local.x() + 8
        tip_y = local.y() - self.wave_tip.height() // 2
        tip_x = max(2, min(self.width() - self.wave_tip.width() - 12, tip_x))
        tip_y = max(12, min(self.height() - self.wave_tip.height() - 12, tip_y))
        self.wave_tip.move(tip_x, tip_y)
        self.wave_tip.show()
        self.wave_tip.raise_()

    def _schedule_wave_hover_hide(self) -> None:
        if hasattr(self, "_wave_hover_timer"):
            self._wave_hover_timer.start()

    def _hide_wave_hover(self) -> None:
        if hasattr(self, "_wave_hover_timer"):
            self._wave_hover_timer.stop()
        if hasattr(self, "wave_tip"):
            self.wave_tip.hide()

    def _open_bead_menu(self, seed_id: int, global_pos: QPoint) -> None:
        menu = self._make_menu()
        artist_only = menu.addAction("Только этот исполнитель")
        artist_only.triggered.connect(
            lambda: self.pinnedArtistOnlyRequested.emit(int(seed_id))
        )
        artist_radio = menu.addAction("Радио исполнителя")
        artist_radio.triggered.connect(
            lambda: self.pinnedArtistRadioRequested.emit(int(seed_id))
        )
        track_wave = menu.addAction("Орбита по треку")
        track_wave.triggered.connect(
            lambda: self.pinnedTrackWaveRequested.emit(int(seed_id))
        )
        menu.addSeparator()
        album = menu.addAction("К альбому")
        album.triggered.connect(
            lambda: self.pinnedAlbumRequested.emit(int(seed_id))
        )
        albums = menu.addAction("К альбомам")
        albums.triggered.connect(
            lambda: self.pinnedAlbumsRequested.emit(int(seed_id))
        )
        menu.addSeparator()
        unpin = menu.addAction("Открепить орбиту")
        unpin.triggered.connect(
            lambda: self.pinnedRemoveRequested.emit(int(seed_id))
        )
        unpin_all = menu.addAction("Открепить все орбиты")
        unpin_all.triggered.connect(
            self.pinnedRemoveAllRequested.emit
        )
        menu.exec(global_pos)

    def _on_app_state_changed(self, state) -> None:  # noqa: ANN001
        if state != Qt.ApplicationState.ApplicationActive:
            self._reset_nav_hover()
            self._hide_wave_hover()

    def _reset_nav_hover(self) -> None:
        for pill in (
            self.tab_search,
            self.tab_orbit,
            self.tab_stars,
            self.tab_disk,
        ):
            pill.clear_hover()
        self._layout_nav()

    def _sync_nav_hover(self) -> None:
        """Убирает зависшее наведение после сдвига вкладок под курсором."""
        if self._nav_hover_locked:
            return
        pills = (
            self.tab_search,
            self.tab_orbit,
            self.tab_stars,
            self.tab_disk,
        )
        hovered = None
        if (
            self.isVisible()
            and QApplication.applicationState()
            == Qt.ApplicationState.ApplicationActive
        ):
            pos = QCursor.pos()
            widget = QApplication.widgetAt(pos)
            if widget in pills:
                hovered = widget
            elif widget is None or widget is self.nav_widget:
                # Во время анимации widgetAt иногда возвращает прозрачный
                # контейнер. Проверяем фактическую геометрию пилюли, чтобы
                # наведение не сбрасывалось и не давало рывков.
                for pill in pills:
                    if pill.isVisible() and pill.rect().contains(
                        pill.mapFromGlobal(pos)
                    ):
                        hovered = pill
                        break
        for pill in pills:
            pill.set_hovered(pill is hovered)

    def changeEvent(self, event) -> None:  # noqa: N802, ANN001
        super().changeEvent(event)
        if event.type() == QEvent.Type.WindowStateChange:
            self._sync_ambient_timer()
            if self.window().isMinimized():
                self._reset_nav_hover()

    def hideEvent(self, event) -> None:  # noqa: N802, ANN001
        self._ambient_timer.stop()
        self._nav_hover_timer.stop()
        self._nav_cursor_timer.stop()
        if hasattr(self, "_cover_menu_timer"):
            self._cover_menu_timer.stop()
        if hasattr(self, "cover_menu_button"):
            self.cover_menu_button.hide()
        self._pending_cursor_pill = None
        self._pending_cursor_geom = None
        self._set_nav_hover_locked(False)
        self._reset_nav_hover()
        self._close_sound_popup()
        self.close_timer_panel()
        self._hide_wave_hover()
        super().hideEvent(event)

    def _on_orbit_close_clicked(self) -> None:
        self.seedWaveCloseRequested.emit()
        QTimer.singleShot(
            0,
            lambda: self._center_cursor_on(self.tab_orbit),
        )

    def _nav_pills(self) -> tuple[NavPill, ...]:
        return (
            self.tab_search,
            self.tab_orbit,
            self.tab_stars,
            self.tab_disk,
        )

    def _set_nav_hover_locked(self, locked: bool) -> None:
        """Блокирует реакцию вкладок на курсор во время переключения."""
        locked = bool(locked)
        if locked == self._nav_hover_locked:
            return
        self._nav_hover_locked = locked
        for pill in self._nav_pills():
            pill.set_hover_suppressed(locked)

    def _on_tab_clicked(self, mode: str) -> None:
        self._set_nav_hover_locked(True)
        self.tabRequested.emit(mode)
        if self._active_tab != mode:
            if self._pending_cursor_pill is None:
                self._set_nav_hover_locked(False)
                self._sync_nav_hover()
            return
        pill = {
            "search": self.tab_search,
            "wave": self.tab_orbit,
            "likes": self.tab_stars,
            "disk": self.tab_disk,
        }[mode]
        self._schedule_cursor_after_tab_settle(pill)

    def _schedule_cursor_after_tab_settle(self, pill: NavPill) -> None:
        """Переносит курсор только после остановки кнопки на месте."""
        self._pending_cursor_pill = pill
        self._pending_cursor_geom = None
        self._nav_cursor_timer.start()

    def _apply_pending_nav_cursor(self) -> None:
        pill = self._pending_cursor_pill
        if pill is None:
            self._nav_cursor_timer.stop()
            self._set_nav_hover_locked(False)
            return
        if not self.isVisible() or not pill.isVisible():
            self._pending_cursor_pill = None
            self._pending_cursor_geom = None
            self._nav_cursor_timer.stop()
            self._set_nav_hover_locked(False)
            return
        if any(item.is_animating() for item in self._nav_pills()):
            self._pending_cursor_geom = None
            return
        geometry = pill.geometry()
        if geometry != self._pending_cursor_geom:
            self._pending_cursor_geom = geometry
            return
        self._pending_cursor_pill = None
        self._pending_cursor_geom = None
        self._nav_cursor_timer.stop()
        self._center_cursor_on(pill)
        self._set_nav_hover_locked(False)
        self._sync_nav_hover()

    @staticmethod
    def _center_cursor_on(pill: QWidget) -> None:
        if not pill.isVisible():
            return
        QCursor.setPos(
            pill.mapToGlobal(
                QPoint(pill.width() // 2, pill.height() + 10)
            )
        )

    def set_active_tab(self, mode: str) -> None:
        self._active_tab = mode
        self._sync_orbit_icon()
        self.tab_search.set_active(mode == "search")
        self.tab_orbit.set_active(mode == "wave")
        self.tab_stars.set_active(mode == "likes")
        self.tab_disk.set_active(mode == "disk")
        if mode != "wave":
            self.slow_hint.hide()
            if hasattr(self, "cover_menu_button"):
                self.cover_menu_button.hide()
        elif self._buffering and self._slow_hint_ready:
            self._show_slow_hint()
        self._layout_nav()
        self._layout_pinned_waves()
        if hasattr(self, "more_button"):
            self._apply_local_player_buttons()
        self._sync_ambient_timer()
        self.update()

    def set_current_album_downloaded(self, downloaded: bool) -> None:
        self._current_album_downloaded = bool(downloaded)

    def set_all_albums_downloaded(self, downloaded: bool) -> None:
        self._all_albums_downloaded = bool(downloaded)

    def set_all_likes_downloaded(self, downloaded: bool) -> None:
        self._all_likes_downloaded = bool(downloaded)

    def _layout_nav(self) -> None:
        if not hasattr(self, "nav_widget"):
            return
        pills = [
            pill
            for pill in (
                self.tab_search,
                self.tab_orbit,
                self.tab_stars,
                self.tab_disk,
            )
            if not pill.isHidden()
        ]
        if not pills:
            return
        active = {
            "search": self.tab_search,
            "wave": self.tab_orbit,
            "likes": self.tab_stars,
            "disk": self.tab_disk,
        }.get(self._active_tab, self.tab_orbit)
        if active not in pills:
            active = pills[0]
        # Активная вкладка центрируется по кнопке Play, а не по остатку
        # ширины после аватарки/шестерёнки. Неактивные сдвигаются от неё.
        # Если плеер скрыт (пустой «Проводник», плитки и т.п.), кнопка Play
        # ещё не разложена — центрируемся по самой странице.
        play_button = getattr(self, "play_button", None)
        play_center = self.width() // 2
        if play_button is not None and play_button.isVisible():
            point = play_button.mapTo(
                self, QPoint(play_button.width() // 2, 0)
            ).x()
            if 0 <= point <= self.width():
                play_center = point
        center = self.nav_widget.mapFrom(
            self, QPoint(play_center, 0)
        ).x()
        x = center - active.width() // 2
        active.setGeometry(x, 6, active.width(), 44)
        gap = 6
        right = x + active.width() + gap
        index = pills.index(active)
        for pill in pills[index + 1:]:
            pill.setGeometry(right, 6, pill.width(), 44)
            right += pill.width() + gap
        left_edge = x - gap
        for pill in reversed(pills[:index]):
            left_edge -= pill.width()
            pill.setGeometry(left_edge, 6, pill.width(), 44)
            left_edge -= gap
        # При дробном масштабе сдвиг раскрывающихся вкладок оставлял
        # старые пиксели на прозрачной шапке — перерисовываем её целиком.
        self.nav_widget.update()
        for pill in pills:
            pill.update()

    def _layout_likes_overlay(self) -> None:
        if not hasattr(self, "likes_overlay"):
            return
        anchor = self.profile_button.mapTo(
            self, QPoint(0, self.profile_button.height())
        )
        y = anchor.y() + 10
        if self._bottom_player_visible:
            player_top = self._player_buttons_top()
            bottom = max(y, player_top - 12)
        else:
            bottom = self.height() - 12
        self.likes_overlay.setGeometry(
            0, y, self.width(), max(0, bottom - y)
        )
        if self.likes_overlay.isVisible():
            self.likes_overlay.raise_()
        self._raise_pinned_waves()
        if self.wave_tip.isVisible():
            self.wave_tip.raise_()
        self._raise_download_indicator()
        self._raise_timer_panel()

    def _lowered(self, widget: QWidget, offset: int) -> QWidget:
        holder = QWidget(self)
        holder.setFixedHeight(widget.height() + offset)
        holder.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        inner = QVBoxLayout(holder)
        inner.setContentsMargins(0, 0, 0, 0)
        inner.setSpacing(0)
        inner.addStretch(1)
        inner.addWidget(widget)
        return holder

    def _add_gap(
        self, layout: QVBoxLayout, minimum: int, maximum: int
    ) -> None:
        gap = GapSpacer(minimum, maximum, self)
        self._gaps.append(gap)
        layout.addWidget(gap)

    def _speed_cell(self, widget: QWidget, width: int) -> QWidget:
        holder = QWidget(self)
        holder.setAttribute(
            Qt.WidgetAttribute.WA_TranslucentBackground, True
        )
        box = QHBoxLayout(holder)
        box.setContentsMargins(0, 0, 0, 0)
        box.setSpacing(0)
        box.addStretch(1)
        box.addWidget(widget)
        box.addStretch(1)
        holder.setFixedWidth(width)
        holder.setFixedHeight(widget.height())
        return holder

    def _step_speed(self, delta: float) -> None:
        if self._speed_locked:
            return
        self._set_speed(round(self._speed + delta, 2))

    def _set_speed(self, value: float) -> None:
        if self._speed_locked:
            return
        rate = max(0.5, min(1.5, round(float(value), 2)))
        self.set_speed(rate)
        self.speedChanged.emit(rate)

    def set_speed_locked(self, locked: bool) -> None:
        """Блокирует изменение скорости, например для интернет-потоков."""
        self._speed_locked = bool(locked)
        self.set_speed(self._speed)

    def set_speed(self, value: float) -> None:
        """Обновляет состояние кнопок без сигнала (при старте/из настроек)."""
        self._speed = max(0.5, min(1.5, round(float(value), 2)))
        enabled = not self._speed_locked
        self.speed_down_button.setEnabled(enabled and self._speed > 0.501)
        self.speed_up_button.setEnabled(enabled and self._speed < 1.499)
        self.speed_reset_button.setEnabled(enabled)
        self.speed_reset_button.set_caption(format_speed(self._speed))
        self._layout_speed_buttons()

    def _fit_cover(self) -> None:
        self._fit_controls()
        margins = self._page_layout.contentsMargins()
        ratio = max(
            0.0, min(1.0, (self.height() - 520) / 430.0)
        )
        for gap in self._gaps:
            gap.set_ratio(ratio)
        gaps_total = sum(gap.height() for gap in self._gaps)
        reserved = (
            margins.top()
            + 50
            + gaps_total
            + 32
            + 20
            + self.play_button.height()
            + self.speed_reset_button.height()
            + 28
            + 30
        )
        side = max(
            130,
            min(
                600,
                self.height() - reserved,
                self.width() - 2 * margins.left(),
            ),
        )
        if self.cover.width() != side:
            self.cover.setFixedSize(side, side)
        if self.cover_holder.width() != side:
            self.cover_holder.setFixedSize(side, side)
        if self._cover_shadow_side != side:
            self._cover_shadow_side = side
            self._cover_shadow_pix = None
        self._place_cover_menu_button()

    def _place_cover_menu_button(self) -> None:
        button = getattr(self, "cover_menu_button", None)
        if button is not None:
            button.move(8, 8)

    def _orbit_cover_menu_allowed(self) -> bool:
        if (
            self._active_tab != "wave"
            or self._track is None
            or not self.isVisible()
            or not self.cover.isVisible()
        ):
            return False
        for overlay in (
            self.search_overlay,
            self.likes_overlay,
            self.disk_overlay,
            self.album_overlay,
            self.albums_overlay,
        ):
            if overlay.isVisible():
                return False
        return True

    def _should_show_cover_menu_button(self) -> bool:
        if not self._orbit_cover_menu_allowed():
            return False
        if (
            QApplication.applicationState()
            != Qt.ApplicationState.ApplicationActive
        ):
            return False
        pos = QCursor.pos()
        if self.cover.rect().contains(self.cover.mapFromGlobal(pos)):
            return True
        button = self.cover_menu_button
        return bool(
            button.isVisible()
            and button.rect().contains(button.mapFromGlobal(pos))
        )

    def _sync_cover_menu_button(self) -> None:
        button = getattr(self, "cover_menu_button", None)
        if button is None:
            return
        if self._cover_menu_open:
            if not button.isVisible():
                self._place_cover_menu_button()
                button.show()
                button.raise_()
            return
        if self._should_show_cover_menu_button():
            if not button.isVisible():
                self._place_cover_menu_button()
                button.show()
            button.raise_()
        elif button.isVisible():
            button.hide()

    def _build_cover_menu(self) -> QMenu:
        menu = self._make_menu()
        animated = menu.addAction("Анимированная обложка")
        animated.setCheckable(True)
        animated.setChecked(self._orbit_animated_covers)
        animated.triggered.connect(self._toggle_orbit_animated_covers)
        return menu

    def _show_cover_menu(self) -> None:
        if self._track is None:
            return
        self._cover_menu_open = True
        try:
            menu = self._build_cover_menu()
            hint = menu.sizeHint()
            button = self.cover_menu_button
            anchor = button.mapToGlobal(QPoint(0, button.height() + 4))
            bounds = self._window_global_bounds()
            x = max(
                bounds.left(),
                min(
                    bounds.left() + bounds.width() - hint.width(),
                    anchor.x(),
                ),
            )
            y = max(
                bounds.top(),
                min(
                    bounds.top() + bounds.height() - hint.height(),
                    anchor.y(),
                ),
            )
            menu.exec(QPoint(x, y))
        finally:
            self._cover_menu_open = False
            self._sync_cover_menu_button()

    def _build_cover_shadow(self, side: int) -> QPixmap:
        pad = self._cover_shadow_pad
        size = side + pad * 2
        mask = QImage(
            size, size, QImage.Format.Format_ARGB32_Premultiplied
        )
        mask.fill(QColor(0, 0, 0, 0))
        painter = QPainter(mask)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(255, 255, 255, 255))
        painter.drawRoundedRect(
            QRectF(pad, pad + 14, side, side), 20, 20
        )
        painter.end()

        step = Qt.TransformationMode.SmoothTransformation
        aspect = Qt.AspectRatioMode.IgnoreAspectRatio
        small = mask.scaled(
            max(1, size // 10), max(1, size // 10), aspect, step
        )
        middle = small.scaled(
            max(1, size // 4), max(1, size // 4), aspect, step
        )
        blurred = middle.scaled(size, size, aspect, step)

        tinted = QImage(
            size, size, QImage.Format.Format_ARGB32_Premultiplied
        )
        tinted.fill(QColor(0, 0, 0, 0))
        painter = QPainter(tinted)
        painter.drawImage(0, 0, blurred)
        painter.setCompositionMode(
            QPainter.CompositionMode.CompositionMode_SourceIn
        )
        painter.fillRect(
            tinted.rect(), QColor(0, 0, 0, 110 if is_light() else 160)
        )
        painter.end()
        return QPixmap.fromImage(tinted)

    def _fit_controls(self) -> None:
        all_sizes = (
            (self.speaker_button, 54),
            (self.dislike_button, 54),
            (self.prev_button, 64),
            (self.play_button, 88),
            (self.next_button, 64),
            (self.like_button, 54),
            (self.more_button, 54),
        )
        sizes = tuple(
            (button, size)
            for button, size in all_sizes
            if button.isVisible()
        )
        gap_count = max(0, len(sizes) - 1)
        base_total = (
            sum(size for _button, size in sizes) + gap_count * 12
        )
        available = max(200, self.width() - 56)
        scale = 1.0 if available >= base_total else available / base_total
        scale = max(0.55, scale)
        spacing = max(4, int(round(12 * scale)))
        if self.controls_layout.spacing() != spacing:
            self.controls_layout.setSpacing(spacing)
        for button, size in sizes:
            value = max(28, int(round(size * scale)))
            if button.width() != value:
                button.setFixedSize(value, value)
        if hasattr(self, "speed_layout"):
            self.speed_layout.setSpacing(spacing)
            self.speed_reset_cell.setFixedWidth(self.play_button.width())
            small = max(22, int(round(34 * scale)))
            wide = max(small, int(round(50 * scale)))
            if (
                self.speed_reset_button.width() != wide
                or self.speed_reset_button.height() != small
            ):
                self.speed_reset_button.setFixedSize(wide, small)
            self.speed_reset_cell.setFixedHeight(small)
            for button in (
                self.speed_down_button,
                self.speed_up_button,
                self.timer_button,
                self.repeat_button,
            ):
                if button.width() != small:
                    button.setFixedSize(small, small)
            self._layout_speed_buttons(small)
            self._reposition_timer_panel()
        if self._disk_mode:
            # Кнопка «⋯» могла изменить размер — пересчитываем
            # выравнивание формата после раскладки.
            QTimer.singleShot(0, self._layout_bitrate)

    def _layout_speed_buttons(self, size: int | None = None) -> None:
        """Ряд вокруг кнопки скорости: таймер, «−», «+», повтор."""
        if size is None:
            size = self.speed_down_button.width()
        cell = self.speed_reset_cell.geometry()
        if cell.width() <= 0 or size <= 0:
            return
        top = cell.center().y() - size // 2
        center = cell.center().x()
        gap = max(8, int(round(size * 0.65)))
        for button, offset in (
            (self.timer_button, -2),
            (self.speed_down_button, -1),
            (self.speed_up_button, 1),
            (self.repeat_button, 2),
        ):
            x = center + offset * (size + gap) - size // 2
            button.setGeometry(x, top, size, size)
            button.raise_()
        overlay = getattr(self, "likes_overlay", None)
        if overlay is not None and overlay.isVisible():
            overlay.raise_()
        self._raise_pinned_waves()
        self._layout_download_indicator()
        self._raise_download_indicator()

    def set_local_repeat_enabled(self, enabled: bool) -> None:
        self._local_repeat = bool(enabled)

    def set_orbit_shuffle_enabled(self, enabled: bool) -> None:
        self._orbit_shuffle_cycle = bool(enabled)

    def set_repeat_mode(self, mode: str) -> None:
        if mode not in {"off", "track", "folder", "shuffle"}:
            mode = "off"
        self._repeat_mode = mode
        self._repeat = mode != "off"
        self.repeat_button.set_mode(
            {
                "off": "repeat",
                "track": "repeat_track",
                "folder": "repeat_folder",
                "shuffle": "shuffle",
            }[mode]
        )
        self.repeat_button.set_active(self._repeat)
        self.repeat_button.setToolTip(
            {
                "off": "Повтор выключен",
                "track": "Повтор трека",
                "folder": "Повтор папки",
                "shuffle": (
                    "Перемешать папку"
                    if (self._local_repeat or self._active_tab == "disk")
                    else (
                        "Перемешать орбиту"
                        if (
                            self._active_tab == "wave"
                            or self._orbit_shuffle_cycle
                        )
                        else "Перемешать треки"
                    )
                ),
            }[mode]
        )

    def _toggle_repeat(self) -> None:
        if self._local_repeat:
            order = ("off", "track", "folder", "shuffle")
            try:
                index = order.index(self._repeat_mode)
            except ValueError:
                index = 0
            mode = order[(index + 1) % len(order)]
        elif self._active_tab == "likes" or (
            self._active_tab == "wave"
            and (self._offline_mode or self._orbit_shuffle_cycle)
        ):
            order = ("off", "track", "shuffle")
            try:
                index = order.index(self._repeat_mode)
            except ValueError:
                index = 0
            mode = order[(index + 1) % len(order)]
        else:
            mode = "track" if self._repeat_mode == "off" else "off"
        self.set_repeat_mode(mode)
        self.repeatToggled.emit(self._repeat)
        self.repeatModeChanged.emit(mode)

    def set_timer_active(self, active: bool) -> None:
        self.timer_button.set_active(active)

    def open_timer_panel(self, running_text: str | None = None) -> None:
        panel = self.timer_panel
        running = running_text is not None
        if running:
            panel.set_running(running_text or "")
        else:
            panel.show_idle()
        self._place_timer_panel()
        self.cover.hide()
        if hasattr(self, "cover_menu_button"):
            self.cover_menu_button.hide()
        panel.show()
        self._place_timer_panel()
        panel.raise_()
        self._scroll_timer_panel_to_end(running)
        self.update()

    def _scroll_timer_panel_to_end(self, bottom: bool) -> None:
        bar = self.timer_panel.scroll.verticalScrollBar()

        def apply() -> None:
            bar.setValue(bar.maximum() if bottom else 0)

        apply()
        QTimer.singleShot(0, apply)

    def close_timer_panel(self) -> None:
        if self.timer_panel.isVisible():
            self.timer_panel.hide()
            self.cover.show()
            self.update()

    def show_timer_idle(self) -> None:
        self.timer_panel.show_idle()

    def update_timer_status(self, text: str) -> None:
        self.timer_panel.update_status(text)

    def _timer_content_top(self) -> int:
        """Верх контента: ниже полосы уведомлений."""
        if self.search_overlay.isVisible():
            if self.search_input.isVisible():
                return self.search_input.mapTo(self, QPoint(0, 0)).y()
            return self.search_overlay.mapTo(self, QPoint(0, 0)).y() + 26
        if self.likes_overlay.isVisible():
            return self.likes_overlay.mapTo(self, QPoint(0, 0)).y() + 26
        if self.disk_overlay.isVisible():
            return self.disk_overlay.mapTo(self, QPoint(0, 0)).y() + 26
        if self._album_visible:
            return self.album_overlay.mapTo(self, QPoint(0, 0)).y() + 26
        if self._albums_visible:
            return self.albums_overlay.mapTo(self, QPoint(0, 0)).y() + 26
        return self._cover_rect().top()

    def _place_timer_panel(self) -> None:
        panel = self.timer_panel
        play_top = self.play_button.mapTo(self, QPoint(0, 0)).y()
        top_limit = self._timer_content_top()
        available = max(240, play_top - 6 - top_limit)
        height = min(640, available)
        if panel.height() != height:
            panel.setFixedHeight(height)
        y = top_limit
        panel.move(
            max(8, (self.width() - panel.width()) // 2),
            y,
        )
        panel.raise_()

    def _reposition_timer_panel(self) -> None:
        if self.timer_panel.isVisible():
            self._place_timer_panel()

    def _cover_rect(self) -> QRect:
        return QRect(
            self.cover.mapTo(self, QPoint(0, 0)), self.cover.size()
        )

    def _paint_ambient_layers(
        self,
        painter: QPainter,
        rect: QRect,
        cx: float,
        cy: float,
        side: float,
        colors: list[QColor],
        light: bool,
        t: float,
    ) -> None:
        alpha_values = (200, 145, 145, 80) if light else (145, 105, 105, 60)
        middle_factor = 0.38 if light else 0.3
        speed = 2.4
        tt = t * speed

        def drifted(
            color: QColor,
            hue_amplitude: float,
            phase: float,
            value_amplitude: float = 0.0,
            value_phase: float = 0.0,
        ) -> QColor:
            if abs(t) < 1e-9 or not (hue_amplitude or value_amplitude):
                return QColor(color)
            hue, sat, val, _alpha = color.getHsv()
            if hue < 0:
                hue = 0
            shifted = (
                hue + int(round(hue_amplitude * math.sin(tt * phase)))
            ) % 360
            if value_amplitude:
                val = max(
                    0,
                    min(
                        255,
                        int(
                            round(
                                val
                                * (
                                    1.0
                                    + value_amplitude
                                    * math.sin(tt * value_phase)
                                )
                            )
                        ),
                    ),
                )
            return QColor.fromHsv(shifted, sat, val)

        def pulse(value: float, amplitude: float, phase: float) -> int:
            if abs(t) < 1e-9:
                return max(0, min(255, int(round(value))))
            factor = 1.0 + amplitude * math.sin(tt * phase)
            return max(0, min(255, int(round(value * factor))))

        specs = (
            (
                colors[0],
                0.06 * math.sin(tt * 0.37),
                0.05 * math.sin(tt * 0.29),
                1.35 + 0.15 * math.sin(tt * 0.23),
                alpha_values[0],
                0.30,
                0.31,
                10.0,
                0.11,
                0.16,
                0.19,
            ),
            (
                colors[1],
                -0.40 + 0.22 * math.sin(tt * 0.19),
                -0.32 + 0.18 * math.sin(tt * 0.23),
                1.02 + 0.18 * math.sin(tt * 0.27),
                alpha_values[1],
                0.34,
                0.25,
                14.0,
                0.14,
                0.20,
                0.21,
            ),
            (
                colors[2],
                0.40 + 0.22 * math.sin(tt * 0.17),
                0.34 + 0.18 * math.sin(tt * 0.21),
                1.02 + 0.18 * math.sin(tt * 0.29),
                alpha_values[2],
                0.34,
                0.23,
                -14.0,
                0.13,
                0.20,
                0.27,
            ),
            (
                colors[1],
                0.16 * math.sin(tt * 0.26),
                0.06 + 0.11 * math.sin(tt * 0.22),
                0.90 + 0.14 * math.sin(tt * 0.19),
                alpha_values[3],
                0.36,
                0.27,
                12.0,
                0.17,
                0.18,
                0.15,
            ),
        )
        for (
            color,
            dx,
            dy,
            scale,
            alpha,
            alpha_amp,
            alpha_phase,
            hue_amp,
            hue_phase,
            value_amp,
            value_phase,
        ) in specs:
            gradient = QRadialGradient(
                QPointF(cx + dx * side, cy + dy * side),
                side * max(0.2, scale),
            )
            layer_color = drifted(
                color, hue_amp, hue_phase, value_amp, value_phase
            )
            start = QColor(layer_color)
            start.setAlpha(pulse(alpha, alpha_amp, alpha_phase))
            middle = QColor(layer_color)
            middle.setAlpha(
                pulse(alpha * middle_factor, alpha_amp, alpha_phase)
            )
            end = QColor(layer_color)
            end.setAlpha(0)
            gradient.setColorAt(0.0, start)
            gradient.setColorAt(0.42, middle)
            gradient.setColorAt(1.0, end)
            painter.fillRect(rect, gradient)

        top = drifted(colors[0], 8.0, 0.16, 0.18, 0.22)
        top.setAlpha(pulse(44 if light else 18, 0.55, 0.20))
        glow = QRadialGradient(QPointF(cx, cy - side * 0.1), side * 1.5)
        glow.setColorAt(0.0, top)
        glow.setColorAt(
            1.0,
            QColor(243, 243, 247, 0) if light else QColor(8, 8, 11, 0),
        )
        painter.fillRect(rect, glow)

    def _ambient_frame_pixmap(
        self,
        width: int,
        height: int,
        cx: float,
        cy: float,
        side: float,
        colors: list[QColor],
        light: bool,
        t: float,
    ) -> QPixmap:
        key = (
            width,
            height,
            light,
            tuple(color.rgba() for color in colors),
            round(cx, 2),
            round(cy, 2),
            round(side, 2),
            round(t, 3),
        )
        if self._ambient_bg_pixmap is not None and self._ambient_bg_key == key:
            return self._ambient_bg_pixmap
        scale = min(
            1.0,
            260.0 / max(1, width),
            260.0 / max(1, height),
        )
        img_w = max(1, min(width, int(round(width * scale))))
        img_h = max(
            1, min(height, int(round(img_w * height / max(1, width))))
        )
        factor = img_w / max(1, width)
        image = QImage(
            img_w, img_h, QImage.Format.Format_ARGB32_Premultiplied
        )
        image.fill(Qt.GlobalColor.transparent)
        image_painter = QPainter(image)
        image_painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        image_painter.setRenderHint(
            QPainter.RenderHint.SmoothPixmapTransform, True
        )
        self._paint_ambient_layers(
            image_painter,
            QRect(0, 0, img_w, img_h),
            cx * factor,
            cy * factor,
            side * factor,
            colors,
            light,
            t,
        )
        image_painter.end()
        pixmap = QPixmap.fromImage(image)
        self._ambient_bg_pixmap = pixmap
        self._ambient_bg_key = key
        return pixmap

    def paintEvent(self, event) -> None:  # noqa: N802, ANN001
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        light = is_light()
        painter.fillRect(
            self.rect(), QColor("#F3F3F7") if light else QColor("#000000")
        )
        if not self._ambient_enabled or self._active_tab != "wave":
            painter.end()
            return

        geometry = self._cover_rect()
        side = max(geometry.width(), 240)
        cx = geometry.center().x() if geometry.width() else self.width() / 2
        cy = geometry.center().y() if geometry.height() else self.height() * 0.36
        colors = self._ambient_colors or [
            QColor("#FFDB4D"),
            QColor("#FF6B9D"),
            QColor("#5B8CFF"),
        ]
        if light:
            colors = [self._vivid(color) for color in colors]
        t = (
            float(self._ambient_phase)
            if getattr(self, "_ambient_animated", False)
            else 0.0
        )
        if self._ambient_animated:
            frame = self._ambient_frame_pixmap(
                self.width(),
                self.height(),
                float(cx),
                float(cy),
                float(side),
                colors,
                light,
                t,
            )
            painter.setRenderHint(
                QPainter.RenderHint.SmoothPixmapTransform, True
            )
            painter.drawPixmap(
                self.rect(),
                frame,
                QRect(0, 0, frame.width(), frame.height()),
            )
        else:
            self._paint_ambient_layers(
                painter,
                self.rect(),
                float(cx),
                float(cy),
                float(side),
                colors,
                light,
                0.0,
            )

        if not self.timer_panel.isVisible() and not self._orbit_animated_covers:
            if self._cover_shadow_pix is None:
                self._cover_shadow_pix = self._build_cover_shadow(
                    self.cover.width()
                )
            cover_geometry = self._cover_rect()
            painter.drawPixmap(
                cover_geometry.x() - self._cover_shadow_pad,
                cover_geometry.y() - self._cover_shadow_pad,
                self._cover_shadow_pix,
            )
        painter.end()
