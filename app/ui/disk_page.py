"""Экран «Проводник»: локальная папка, сканирование и категории."""

from __future__ import annotations

import os
import threading
import time
from dataclasses import dataclass
from pathlib import Path

from PySide6.QtCore import (
    QAbstractAnimation,
    QEasingCurve,
    QEvent,
    QPoint,
    Qt,
    QTimer,
    QVariantAnimation,
    Signal,
)
from PySide6.QtGui import QColor, QImageReader, QPainter, QPalette
from PySide6.QtWidgets import (
    QDialog,
    QFileDialog,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QProgressBar,
    QPushButton,
    QScrollArea,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from app.bookmarks import empty_string_bookmarks
from app.covers import CoverLoader, CoverView
from app.disk_music import (
    DiskGroup,
    DiskTrack,
    generated_cover_url,
    group_tracks,
    load_library_cache,
    plural_ru,
    save_library_cache,
    scan_music_folder,
)
from app.ui.theme import is_light, restyle
from app.ui.widgets import (
    LocalSearchBar,
    PlayingBars,
    RoundButton,
    RoundedScrollBar,
    RowActionButton,
    RowPlayGlyph,
    ScreenFreeze,
    SmoothWheelScroller,
    TitleTooltip,
    TrackList,
    add_tile_size_submenu,
    folder_icon,
    make_popup_menu,
    resolved_tile_metrics,
)

TILE_MIN = 150
TILE_TARGET = 220
TILE_MAX = 420
TILE_GAP = 14
TILE_LEFT = 0
TILE_RIGHT = 8

# Сколько рядов держать готовыми за пределами экрана. Два ряда дают
# запас на быструю прокрутку, пока карточки строятся небольшими порциями.
TILE_OVERSCAN_ROWS = 2
MATERIALIZE_BUDGET_MS = 7.0
MATERIALIZE_MAX_CARDS = 8


def _tile_metrics(
    width: int, target: int = TILE_TARGET
) -> tuple[int, int]:
    """Та же сетка плиток, что и в «Звёздах»."""
    return resolved_tile_metrics(width, target, gap=TILE_GAP)


def _configure_opaque_scroll(
    scroll: QScrollArea,
    content: QWidget,
    *,
    viewport_name: str,
) -> None:
    """Делает область прокрутки непрозрачной.

    При прозрачном viewport Qt перерисовывает весь экран на каждый шаг
    прокрутки. С непрозрачным фоном он сдвигает готовое изображение и
    перерисовывает только открывшуюся полосу.
    """
    scroll.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, False)
    viewport = scroll.viewport()
    viewport.setObjectName(viewport_name)
    viewport.setAutoFillBackground(True)
    viewport.setBackgroundRole(QPalette.ColorRole.Window)
    viewport.setAttribute(Qt.WidgetAttribute.WA_OpaquePaintEvent, True)
    content.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, False)
    content.setAutoFillBackground(True)
    content.setBackgroundRole(QPalette.ColorRole.Window)


def _track_key(track: DiskTrack) -> str:
    return track.bookmark_key


def _variant_path_key(path) -> str:  # noqa: ANN001
    """Быстрый ключ пути без обращения к файловой системе."""
    try:
        return os.path.normcase(os.path.abspath(os.fspath(path)))
    except (TypeError, ValueError, OSError):
        return os.path.normcase(str(path))


def _album_key(track: DiskTrack) -> str:
    album = track.albums[0].title if track.albums else "Без альбома"
    artist = track.artists[0].name if track.artists else ""
    return f"{artist.casefold()}|{album.casefold()}"


def _artist_key(track: DiskTrack) -> str:
    artist = (
        track.artists[0].name
        if track.artists
        else "Неизвестный исполнитель"
    )
    return artist.casefold()


class ElidedLabel(QLabel):
    """Однострочный текст с многоточием и полным текстом в подсказке."""

    def __init__(
        self, text: str = "", parent: QWidget | None = None
    ) -> None:
        super().__init__("", parent)
        self._full_text = ""
        self.setWordWrap(False)
        self.setMinimumWidth(0)
        self.setText(text)

    def setText(self, text: str) -> None:  # noqa: N802
        self._full_text = text or ""
        self.setToolTip(self._full_text)
        self._apply_elide()

    def full_text(self) -> str:
        return self._full_text

    def _apply_elide(self) -> None:
        width = self.width()
        if width <= 0:
            super().setText(self._full_text)
            return
        super().setText(
            self.fontMetrics().elidedText(
                self._full_text,
                Qt.TextElideMode.ElideRight,
                width,
            )
        )

    def resizeEvent(self, event) -> None:  # noqa: N802, ANN001
        super().resizeEvent(event)
        self._apply_elide()


@dataclass(slots=True)
class DiskEntry:
    kind: str
    key: str
    title: str
    subtitle: str
    cover_url: str = ""
    folder: bool = False
    track: DiskTrack | None = None
    tracks: list[DiskTrack] | None = None
    group: DiskGroup | None = None
    path: Path | None = None
    track_id: int | None = None
    bookmarked: bool = False
    count: int = 0


class DiskTile(QWidget):
    """Плитка трека, альбома, исполнителя или папки — как в «Звёздах»."""

    clicked = Signal()
    bookmarkToggled = Signal(bool)

    def __init__(
        self,
        loader: CoverLoader,
        title: str,
        subtitle: str,
        cover_url: str,
        folder: bool,
        parent: QWidget | None = None,
        *,
        kind: str = "group",
        track_id: int | None = None,
        bookmarked: bool = False,
    ) -> None:
        super().__init__(parent)
        self.entry: DiskEntry | None = None
        self._kind = kind
        self._folder = bool(folder)
        self.track_id = track_id
        self._bookmarked = bool(bookmarked)
        self._current = False
        self._playing = False
        self._inside_playing = False
        self._animated_covers = False
        self._width = 170
        self.setProperty("active", "false")
        self.setObjectName(
            "trackCoverCard" if kind == "track" else "albumCard"
        )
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
        self.cover_holder.setFixedSize(self._width, self._width)
        self.cover = CoverView(loader, 150, 14, self.cover_holder)
        self.cover.setAttribute(
            Qt.WidgetAttribute.WA_TransparentForMouseEvents, True
        )
        self.cover.set_url(cover_url, "600x600")
        self._folder_icon: QLabel | None = None
        if folder:
            self._ensure_folder_icon()
        self.play_glyph: RowPlayGlyph | None = None
        self.play_bars: PlayingBars | None = None
        if kind == "track":
            self.play_glyph = RowPlayGlyph(self.cover)
        else:
            self.play_bars = PlayingBars(self.cover)
        self._cue_badge = QLabel("CUE", self)
        self._cue_badge.setObjectName("cueBadge")
        self._cue_badge.setAttribute(
            Qt.WidgetAttribute.WA_TransparentForMouseEvents, True
        )
        self._cue_badge.setStyleSheet(
            "background: rgba(0, 0, 0, 150); color: #FFDB4D;"
            "border-radius: 4px; padding: 1px 5px;"
            "font-size: 9px; font-weight: 600;"
        )
        self._cue_badge.hide()

        self.bookmark_button: RowActionButton | None = None
        if kind in {
            "track",
            "album",
            "artist",
            "folder",
            "folder_tracks",
        }:
            self.bookmark_button = RowActionButton(
                "bookmark", 30, self, cover=True
            )
            self.bookmark_button.set_on(self._bookmarked)
            self.bookmark_button.setToolTip(
                "Убрать из закладок" if self._bookmarked else "В закладки"
            )
            self.bookmark_button.clicked.connect(self._on_bookmark)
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
        self.title_label = ElidedLabel(title, text)
        self.title_label.setObjectName("albumCardTitle")
        self.title_label.setAttribute(
            Qt.WidgetAttribute.WA_TransparentForMouseEvents, True
        )
        self.meta_label = ElidedLabel(subtitle, text)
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
            title,
            lambda: self.clicked.emit(),
        )
        self._sync_play_glyph()

    def _cover_side(self, hover: bool = False) -> int:
        # Рамка вокруг обложки не меняется при наведении.
        return max(64, self._width - 20)

    def _ensure_folder_icon(self) -> QLabel:
        if self._folder_icon is None:
            self._folder_icon = QLabel(self.cover)
            self._folder_icon.setPixmap(folder_icon(28).pixmap(28, 28))
            self._folder_icon.setFixedSize(28, 28)
            self._folder_icon.setAttribute(
                Qt.WidgetAttribute.WA_TransparentForMouseEvents, True
            )
        self._folder_icon.move(8, 8)
        self._folder_icon.show()
        self._folder_icon.raise_()
        return self._folder_icon

    def _update_folder_icon(self) -> None:
        # В анимированном виде папка/альбом/исполнитель — это диск
        # в прозрачном боксе, отдельная иконка папки не нужна.
        if self._folder and not self._animated_covers:
            self._ensure_folder_icon()
        elif self._folder_icon is not None:
            self._folder_icon.hide()

    def set_animated(self, animated: bool) -> None:
        animated = bool(animated)
        self._animated_covers = animated
        mode = None
        if animated:
            mode = "disc" if self._kind == "track" else "case"
        self.cover.set_animated_mode(mode)
        self._update_folder_icon()
        self._sync_play_glyph()

    def set_entry(self, entry: DiskEntry) -> None:
        """Переиспользует плитку из пула под другую запись."""
        self.entry = entry
        self._kind = entry.kind
        self._folder = bool(entry.folder)
        self.track_id = entry.track_id
        self._bookmarked = bool(entry.bookmarked)
        self._current = False
        self._playing = False
        self._inside_playing = False
        self.set_cue(
            bool(
                entry.track is not None
                and getattr(entry.track, "is_cue_segment", False)
            )
        )
        self.setObjectName(
            "trackCoverCard" if entry.kind == "track" else "albumCard"
        )
        self.setProperty("active", "false")
        self.setProperty("current", "false")
        self.title_label.setProperty("current", "false")
        self.title_label.setText(entry.title)
        self.meta_label.setText(entry.subtitle)
        self.cover.set_url(entry.cover_url, "600x600")
        self._update_folder_icon()
        if self.bookmark_button is not None:
            self.bookmark_button.set_on(self._bookmarked)
            self.bookmark_button.setToolTip(
                "Убрать из закладок" if self._bookmarked else "В закладки"
            )
        restyle(self)
        restyle(self.title_label)
        self._sync_play_glyph()

    def set_cue(self, cue: bool) -> None:
        self._cue_badge.setVisible(bool(cue))
        if cue:
            self._cue_badge.adjustSize()
            self._place_cover(False)

    def release_cover(self) -> None:
        """Освобождает память обложки у плитки, уехавшей в пул."""
        self.cover.set_spinning(False)
        self.cover.clear()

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
        if self._folder_icon is not None:
            self._folder_icon.move(8, 8)
            self._folder_icon.raise_()
        if self.play_glyph is not None:
            self.play_glyph.move(
                (side - self.play_glyph.width()) // 2,
                (side - self.play_glyph.height()) // 2,
            )
            self.play_glyph.raise_()
        if self.play_bars is not None:
            self.play_bars.move(
                (side - self.play_bars.width()) // 2,
                (side - self.play_bars.height()) // 2,
            )
            self.play_bars.raise_()
        if self.bookmark_button is not None:
            self.bookmark_button.move(
                offset + side - self.bookmark_button.width() - 6,
                offset + 6,
            )
            self.bookmark_button.raise_()
        self._cue_badge.adjustSize()
        self._cue_badge.move(
            offset + 7,
            offset + side - self._cue_badge.height() - 7,
        )
        self._cue_badge.raise_()

    def _set_active_highlight(self, active: bool) -> None:
        value = "true" if active else "false"
        if self.property("active") == value:
            return
        self.setProperty("active", value)
        restyle(self)

    def _sync_play_glyph(self) -> None:
        if self.cover is not None:
            if self._kind == "track":
                spinning = self._current and self._playing
            else:
                spinning = self._inside_playing and self._playing
            self.cover.set_spinning(spinning)
        if self.play_glyph is not None:
            if self._current or self.underMouse():
                self.play_glyph.set_playing(
                    self._playing and self._current
                )
                self.play_glyph.show()
                self.play_glyph.raise_()
            else:
                self.play_glyph.hide()
        if self.play_bars is not None:
            # В анимированном режиме вместо кружка эквалайзера —
            # вращающийся диск в боксе.
            self.play_bars.set_state(
                self._inside_playing and not self._animated_covers,
                self._playing,
            )

    def enterEvent(self, event) -> None:  # noqa: N802, ANN001
        # Намеренно не меняем размер обложки при наведении: это создавало
        # новый pixmap и заметно дёргало прокрутку под курсором.
        self._place_cover(False)
        self._sync_play_glyph()
        super().enterEvent(event)

    def leaveEvent(self, event) -> None:  # noqa: N802, ANN001
        self._place_cover(False)
        self._sync_play_glyph()
        super().leaveEvent(event)

    def set_current(self, current: bool) -> None:
        if self._kind != "track":
            return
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

    def set_inside_playing(self, inside: bool) -> None:
        inside = bool(inside)
        if self._inside_playing == inside:
            return
        self._inside_playing = inside
        self._set_active_highlight(inside)
        self._sync_play_glyph()

    def set_bookmarked(self, bookmarked: bool) -> None:
        self._bookmarked = bool(bookmarked)
        if self.bookmark_button is not None:
            self.bookmark_button.set_on(self._bookmarked)
            self.bookmark_button.setToolTip(
                "Убрать из закладок" if self._bookmarked else "В закладки"
            )

    def _on_bookmark(self) -> None:
        self._bookmarked = not self._bookmarked
        self.set_bookmarked(self._bookmarked)
        self.bookmarkToggled.emit(self._bookmarked)

    def mousePressEvent(self, event) -> None:  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton:
            if (
                self.bookmark_button is not None
                and self.bookmark_button.geometry().contains(
                    event.position().toPoint()
                )
            ):
                event.accept()
                return
            event.accept()
            self.clicked.emit()
            return
        super().mousePressEvent(event)


class DiskGrid(QWidget):
    """Виртуализированная сетка плиток: создаются только видимые карточки."""

    activated = Signal(object)
    bookmarkRequested = Signal(object, bool)

    def __init__(
        self,
        loader: CoverLoader,
        parent: QWidget | None = None,
        *,
        embedded: bool = False,
        outer_scroll: QScrollArea | None = None,
    ) -> None:
        super().__init__(parent)
        self._loader = loader
        self._embedded = bool(embedded)
        self._outer_scroll = outer_scroll
        self._highlight_inside = True
        self._animated_covers = False
        self._entries: list[DiskEntry] = []
        self._cards: dict[int, DiskTile] = {}
        self._pool: dict[tuple[str, bool], list[DiskTile]] = {}
        self._pool_limit = 512
        self._columns = 1
        self._tile_target = TILE_TARGET
        self._tile_width = TILE_TARGET
        self._tile_height = TILE_TARGET + 74
        self._current_id: int | None = None
        self._playing = False
        self._scroll_anim = QVariantAnimation(self)
        self._scroll_anim.setDuration(280)
        self._scroll_anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        self._scroll_anim.valueChanged.connect(self._apply_scroll_anim)
        self._anchor_token = 0
        self._layout_timer = QTimer(self)
        self._layout_timer.setSingleShot(True)
        self._layout_timer.setInterval(30)
        self._layout_timer.timeout.connect(self._relayout)
        self._materialize_timer = QTimer(self)
        self._materialize_timer.setSingleShot(True)
        self._materialize_timer.setInterval(8)
        self._materialize_timer.timeout.connect(self._materialize)

        self.scroll: QScrollArea | None = None
        if self._embedded:
            # Секция живёт внутри общего QScrollArea страницы поиска.
            # Своя прокрутка здесь не нужна: видимость считаем по
            # положению секции во внешнем viewport.
            self.content = self
            if self._outer_scroll is not None:
                self._outer_scroll.verticalScrollBar().valueChanged.connect(
                    self._schedule_materialize
                )
        else:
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
            _configure_opaque_scroll(
                self.scroll,
                self.content,
                viewport_name="diskViewport",
            )
            self.scroll.setWidget(self.content)
            self._wheel_scroller = SmoothWheelScroller(self.scroll, 96)
            self.scroll.viewport().installEventFilter(self)
            layout.addWidget(self.scroll, 1)
            self.scroll.verticalScrollBar().valueChanged.connect(
                self._schedule_materialize
            )

    # ------------------------------------------------------------------ data

    @property
    def entries(self) -> list[DiskEntry]:
        return list(self._entries)

    def count(self) -> int:
        return len(self._entries)

    def set_entries(self, entries: list[DiskEntry]) -> None:
        self._release_all()
        self._entries = list(entries)
        bar = self._scroll_bar()
        if bar is not None and not self._embedded:
            bar.setValue(0)
        self._relayout(force=True)
        self._materialize()
        QTimer.singleShot(0, self._materialize)

    def prepare_visible(self) -> None:
        """Достраивает все плитки видимой области до показа страницы.

        Обычная материализация идёт порциями, чтобы не подвешивать UI.
        Здесь наоборот: страницу показываем только целиком, иначе на
        новом экране плитки появляются на глазах одна за другой.
        """
        self._materialize_timer.stop()
        for _ in range(128):
            before = len(self._cards)
            self._materialize()
            self._materialize_timer.stop()
            if len(self._cards) == before:
                break

    def set_inside_highlight(self, enabled: bool) -> None:
        """Подсветка альбомов/папок с играющим треком."""
        self._highlight_inside = bool(enabled)

    @property
    def animated_covers(self) -> bool:
        return self._animated_covers

    def set_animated_covers(self, animated: bool) -> None:
        animated = bool(animated)
        self._animated_covers = animated
        for card in list(self._cards.values()):
            card.set_animated(animated)

    def _scroll_bar(self):  # noqa: ANN202
        if self.scroll is not None:
            return self.scroll.verticalScrollBar()
        if self._outer_scroll is not None:
            return self._outer_scroll.verticalScrollBar()
        return None

    def _viewport_height(self) -> int:
        if self.scroll is not None:
            return max(1, self.scroll.viewport().height() or self.height())
        if self._outer_scroll is not None:
            return max(
                1, self._outer_scroll.viewport().height() or self.height()
            )
        return max(1, self.height())

    def _visible_range(self) -> tuple[int, int] | None:
        """Видимый диапазон своей сетки в общем/своём скролле."""
        if self.scroll is not None:
            return (
                max(0, self.scroll.verticalScrollBar().value()),
                self._viewport_height(),
            )
        if self._outer_scroll is not None:
            viewport = self._outer_scroll.viewport()
            viewport_height = max(1, viewport.height())
            offset = self.mapTo(viewport, QPoint(0, 0)).y()
            if offset >= viewport_height or offset + self.height() <= 0:
                return None
            top = max(0, -offset)
            bottom = min(self.height(), top + viewport_height)
            return top, max(1, bottom - top)
        return 0, self._viewport_height()

    def set_tile_target(self, target: int) -> None:
        target = max(TILE_MIN, min(TILE_MAX, int(target)))
        if target == self._tile_target:
            return
        self._tile_target = target
        self._relayout(force=True)

    def set_current(self, track_id: int | None) -> None:
        self._current_id = None if track_id is None else int(track_id)
        for index, card in self._cards.items():
            entry = (
                self._entries[index]
                if 0 <= index < len(self._entries)
                else None
            )
            card.set_current(
                card.track_id is not None
                and int(card.track_id) == self._current_id
            )
            card.set_inside_playing(
                self._highlight_inside
                and entry is not None
                and self._entry_contains(entry, self._current_id)
            )
            card.set_playing(self._playing)

    def _apply_scroll_anim(self, value) -> None:  # noqa: ANN001
        bar = self._scroll_bar()
        if bar is not None:
            bar.setValue(int(value))

    def prepare_for_focus(self) -> None:
        """Фиксирует раскладку сетки перед центрированием плитки."""
        self._layout_timer.stop()
        self._scroll_anim.stop()
        if not self._embedded:
            self._wheel_scroller.stop()
        if self.scroll is not None:
            self._relayout(force=True)
        self._anchor_token += 1

    def scroll_to_index(
        self, index: int, animated: bool | None = True
    ) -> None:
        if not self._entries:
            return
        bar = self._scroll_bar()
        if bar is None:
            return
        # Отменяем отложенное восстановление якоря: фокус должен
        # остаться на выбранной плитке.
        self._anchor_token += 1
        index = max(0, min(len(self._entries) - 1, int(index)))
        row = index // max(1, self._columns)
        viewport = self._viewport_height()
        target = (
            row * (self._tile_height + TILE_GAP)
            - max(0, (viewport - self._tile_height) // 2)
        )
        if self._embedded and self._outer_scroll is not None:
            content = self._outer_scroll.widget()
            if content is not None:
                target += self.mapTo(content, QPoint(0, 0)).y()
        target = max(bar.minimum(), min(bar.maximum(), target))
        if animated is None:
            pitch = max(1, self._tile_height + TILE_GAP)
            animated = abs(target - bar.value()) <= pitch * 1.5
        if (
            self._scroll_anim.state() == QAbstractAnimation.State.Running
            and abs(float(self._scroll_anim.endValue()) - target) < 2
        ):
            return
        self._scroll_anim.stop()
        if not self._embedded:
            self._wheel_scroller.stop()
        if not animated or abs(target - bar.value()) < 2:
            bar.setValue(target)
        else:
            self._scroll_anim.setStartValue(bar.value())
            self._scroll_anim.setEndValue(target)
            self._scroll_anim.start()
        self._schedule_materialize()

    def set_playing(self, playing: bool) -> None:
        self._playing = bool(playing)
        for card in self._cards.values():
            card.set_playing(self._playing)

    @staticmethod
    def _entry_contains(entry: DiskEntry, track_id: int | None) -> bool:
        if track_id is None:
            return False
        if entry.track_id is not None and int(entry.track_id) == track_id:
            return True
        return any(
            int(track.id) == track_id for track in (entry.tracks or [])
        )

    def sync_bookmarks(self, bookmarked: list[bool]) -> None:
        for index, entry in enumerate(self._entries):
            if index < len(bookmarked):
                entry.bookmarked = bool(bookmarked[index])
        for index, card in self._cards.items():
            if index < len(self._entries):
                card.set_bookmarked(self._entries[index].bookmarked)

    # --------------------------------------------------------------- layout

    def _capture_anchor(self) -> tuple[int, float] | None:
        """Запоминает плитку в центре экрана перед пересборкой сетки."""
        if self._embedded or not self._entries or self._columns <= 0:
            return None
        viewport_height = max(
            1, self.scroll.viewport().height() or self.height()
        )
        pitch = self._tile_height + TILE_GAP
        if pitch <= 0:
            return None
        bar = self.scroll.verticalScrollBar()
        center = bar.value() + viewport_height / 2.0
        total_rows = (
            len(self._entries) + self._columns - 1
        ) // self._columns
        row = max(
            0, min(total_rows - 1, int(center // pitch))
        )
        index = min(
            len(self._entries) - 1,
            row * self._columns + self._columns // 2,
        )
        anchor_top = (index // self._columns) * pitch
        return index, anchor_top - center

    def _restore_anchor(self, anchor: tuple[int, float]) -> None:
        index, offset = anchor
        self._anchor_token += 1
        token = self._anchor_token

        def apply() -> None:
            if token != self._anchor_token:
                return
            if index >= len(self._entries):
                return
            viewport_height = max(
                1, self.scroll.viewport().height() or self.height()
            )
            pitch = self._tile_height + TILE_GAP
            row = index // max(1, self._columns)
            target = int(
                round(
                    row * pitch
                    - offset
                    - viewport_height / 2.0
                )
            )
            bar = self.scroll.verticalScrollBar()
            target = max(bar.minimum(), min(bar.maximum(), target))
            bar.setValue(target)

        QTimer.singleShot(0, apply)

    def _relayout(self, force: bool = False) -> None:
        if self.scroll is not None:
            viewport = self.scroll.viewport().width() or self.width()
            available = max(0, viewport - TILE_LEFT - TILE_RIGHT)
        else:
            available = max(
                0, (self.width() or 600) - TILE_LEFT - TILE_RIGHT
            )
        columns, tile_width = _tile_metrics(
            available, self._tile_target
        )
        tile_height = tile_width + 74
        changed = (
            force
            or columns != self._columns
            or tile_width != self._tile_width
        )
        anchor = self._capture_anchor() if changed else None
        if changed:
            self._columns = columns
            self._tile_width = tile_width
            self._tile_height = tile_height
            for index, card in self._cards.items():
                card.set_tile_width(tile_width)
                self._place_card(index, card)
        rows = (
            0
            if not self._entries
            else (len(self._entries) + columns - 1) // columns
        )
        height = 0
        if rows:
            height = (
                rows * tile_height
                + max(0, rows - 1) * TILE_GAP
                + TILE_RIGHT
            )
        if self._embedded:
            self.setFixedHeight(max(1, height))
        else:
            self.content.setMinimumHeight(height)
            self.content.updateGeometry()
        if anchor is not None:
            self._restore_anchor(anchor)
        self._materialize()

    def _place_card(self, index: int, card: DiskTile) -> None:
        row = index // self._columns
        column = index % self._columns
        x = TILE_LEFT + column * (self._tile_width + TILE_GAP)
        y = row * (self._tile_height + TILE_GAP)
        card.move(x, y)
        card.show()

    def _schedule_materialize(self, _value: int = 0) -> None:
        if not self._materialize_timer.isActive():
            self._materialize_timer.start()

    def _materialize(self) -> None:
        if not self._entries:
            self._release_all()
            return
        visible = self._visible_range()
        if visible is None:
            self._release_all()
            return
        top, viewport_height = visible
        pitch = max(1, self._tile_height + TILE_GAP)
        bottom = top + viewport_height
        columns = max(1, self._columns)
        total_rows = (len(self._entries) + columns - 1) // columns
        first_visible = min(total_rows - 1, top // pitch)
        last_visible = min(
            total_rows - 1, max(first_visible, (bottom - 1) // pitch)
        )
        first_row = max(0, first_visible - TILE_OVERSCAN_ROWS)
        last_row = min(
            total_rows - 1, last_visible + TILE_OVERSCAN_ROWS
        )
        first = first_row * columns
        last = min(
            len(self._entries) - 1,
            (last_row + 1) * columns - 1,
        )
        needed = set(range(first, last + 1))
        for index in list(self._cards):
            if index not in needed:
                self._release_card(index)

        missing = [index for index in needed if index not in self._cards]
        if not missing:
            return

        # Сначала видимые ряды, затем ближайшие ряды запаса. Так при
        # прыжке по скроллбару экран заполняется сверху вниз, а не
        # отдельными случайными плитками.
        center_row = (first_visible + last_visible) / 2.0

        def priority(index: int) -> tuple[int, float, int]:
            row = index // columns
            visible = first_visible <= row <= last_visible
            return (0 if visible else 1, abs(row - center_row), index)

        missing.sort(key=priority)
        deadline = time.perf_counter() + MATERIALIZE_BUDGET_MS / 1000.0
        built = 0
        for index in missing:
            if index in self._cards:
                continue
            self._build_card(index)
            built += 1
            if (
                built >= MATERIALIZE_MAX_CARDS
                or time.perf_counter() >= deadline
            ):
                break
        if any(index not in self._cards for index in needed):
            if not self._materialize_timer.isActive():
                self._materialize_timer.start()

    def _build_card(self, index: int) -> None:
        entry = self._entries[index]
        pool_key = (entry.kind, bool(entry.folder))
        pool = self._pool.get(pool_key)
        card = pool.pop() if pool else None
        if card is None:
            card = DiskTile(
                self._loader,
                entry.title,
                entry.subtitle,
                entry.cover_url,
                entry.folder,
                self.content,
                kind=entry.kind,
                track_id=entry.track_id,
                bookmarked=entry.bookmarked,
            )
            card.clicked.connect(
                lambda card=card: self._activate_card(card)
            )
            card.bookmarkToggled.connect(
                lambda checked, card=card: self._bookmark_card(
                    card, checked
                )
            )
            card.entry = entry
        else:
            card.set_tile_width(self._tile_width)
            card.set_entry(entry)
        card.set_animated(self._animated_covers)
        card.set_cue(
            bool(
                entry.track is not None
                and getattr(entry.track, "is_cue_segment", False)
            )
        )
        card.set_tile_width(self._tile_width)
        if entry.track_id is not None:
            card.set_current(int(entry.track_id) == self._current_id)
        card.set_inside_playing(
            self._highlight_inside
            and self._entry_contains(entry, self._current_id)
        )
        card.set_playing(self._playing)
        self._place_card(index, card)
        self._cards[index] = card

    def _activate_card(self, card: DiskTile) -> None:
        if card.entry is not None:
            self.activated.emit(card.entry)

    def _bookmark_card(self, card: DiskTile, checked: bool) -> None:
        if card.entry is not None:
            self._on_bookmark(card.entry, checked)

    def _on_bookmark(self, entry: DiskEntry, checked: bool) -> None:
        entry.bookmarked = bool(checked)
        self.bookmarkRequested.emit(entry, bool(checked))

    def _release_card(self, index: int) -> None:
        card = self._cards.pop(index, None)
        if card is None:
            return
        # Плитка уходит в пул: пересоздание QWidget с обложкой и стилями
        # намного дороже, чем переиспользование готового виджета.
        card.entry = None
        card.release_cover()
        pool = self._pool.setdefault(
            (card._kind, bool(card._folder)), []
        )
        if len(pool) < self._pool_limit:
            card.move(-100000, 0)
            pool.append(card)
            return
        card.hide()
        card.deleteLater()

    def _release_all(self) -> None:
        for index in list(self._cards):
            self._release_card(index)

    # --------------------------------------------------------------- events

    def showEvent(self, event) -> None:  # noqa: N802, ANN001
        super().showEvent(event)
        self._relayout(force=True)
        QTimer.singleShot(0, self._materialize)

    def eventFilter(self, obj, event) -> bool:  # noqa: N802, ANN001
        if (
            self.scroll is not None
            and obj is self.scroll.viewport()
            and event.type() == QEvent.Type.Resize
        ):
            # Скроллбар может появиться/исчезнуть и изменить ширину
            # viewport без изменения размеров самой сетки.
            self._layout_timer.start()
        return super().eventFilter(obj, event)

    def resizeEvent(self, event) -> None:  # noqa: N802, ANN001
        super().resizeEvent(event)
        self._layout_timer.start()


class DiskBusyOverlay(QWidget):
    """Накладка с настоящим прогресс-баром при сборке вида."""

    def __init__(self, parent: QWidget) -> None:
        super().__init__(parent)
        self.setCursor(Qt.CursorShape.WaitCursor)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        outer = QVBoxLayout(self)
        outer.setContentsMargins(24, 24, 24, 24)
        outer.setSpacing(8)
        outer.addStretch(1)
        self.title = QLabel("Строим список…", self)
        self.title.setObjectName("diskEmptyTitle")
        self.title.setAlignment(Qt.AlignmentFlag.AlignCenter)
        outer.addWidget(self.title)
        self.detail = QLabel("", self)
        self.detail.setObjectName("diskEmptyHint")
        self.detail.setAlignment(Qt.AlignmentFlag.AlignCenter)
        outer.addWidget(self.detail)
        row = QHBoxLayout()
        row.addStretch(1)
        self.progress = QProgressBar(self)
        self.progress.setObjectName("diskProgress")
        self.progress.setTextVisible(False)
        self.progress.setRange(0, 100)
        self.progress.setValue(0)
        self.progress.setFixedHeight(8)
        self.progress.setFixedWidth(420)
        row.addWidget(self.progress)
        row.addStretch(1)
        outer.addSpacing(10)
        outer.addLayout(row)
        outer.addStretch(1)
        self.hide()

    def start(self, text: str) -> None:
        self.title.setText(text)
        self.detail.setText("")
        self.progress.setRange(0, 100)
        self.progress.setValue(0)
        parent = self.parentWidget()
        if parent is not None:
            self.setGeometry(parent.rect())
        self.raise_()
        self.show()
        self.setFocus(Qt.FocusReason.OtherFocusReason)

    def set_progress(self, value: int, detail: str = "") -> None:
        self.progress.setValue(max(0, min(100, int(value))))
        if detail:
            self.detail.setText(detail)

    def stop(self) -> None:
        self.hide()

    def keyPressEvent(self, event) -> None:  # noqa: N802, ANN001
        event.accept()

    def mousePressEvent(self, event) -> None:  # noqa: N802, ANN001
        event.accept()

    def mouseReleaseEvent(self, event) -> None:  # noqa: N802, ANN001
        event.accept()

    def paintEvent(self, event) -> None:  # noqa: N802, ANN001
        painter = QPainter(self)
        light = is_light()
        painter.fillRect(
            self.rect(),
            QColor(247, 247, 250, 220)
            if light
            else QColor(8, 8, 12, 205),
        )
        painter.end()


class DiskViewPage(QWidget):
    """Страница плиточного вида с заголовком категории."""

    def __init__(
        self,
        loader: CoverLoader,
        parent: QWidget | None = None,
        *,
        header: bool = True,
    ) -> None:
        super().__init__(parent)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(14)
        self.header: QWidget | None = None
        self.title_label: QLabel | None = None
        self.subtitle_label: QLabel | None = None
        if header:
            self.header = QWidget(self)
            header_layout = QHBoxLayout(self.header)
            header_layout.setContentsMargins(
                TILE_LEFT, 0, TILE_RIGHT, 0
            )
            header_layout.setSpacing(10)
            titles = QVBoxLayout()
            titles.setContentsMargins(0, 0, 0, 0)
            titles.setSpacing(2)
            self.title_label = ElidedLabel("", self.header)
            self.title_label.setObjectName("albumsTitle")
            self.subtitle_label = ElidedLabel("", self.header)
            self.subtitle_label.setObjectName("albumArtist")
            titles.addWidget(self.title_label)
            titles.addWidget(self.subtitle_label)
            header_layout.addLayout(titles, 1)
            layout.addWidget(self.header)
        self.grid = DiskGrid(loader, self)
        layout.addWidget(self.grid, 1)

    def set_header(self, title: str, subtitle: str) -> None:
        if self.title_label is not None:
            self.title_label.setText(title)
        if self.subtitle_label is not None:
            self.subtitle_label.setText(subtitle)

    def set_animated_covers(self, animated: bool) -> None:
        self.grid.set_animated_covers(animated)


class BookmarkSection(QWidget):
    """Одна категория закладок: заголовок и плитки под ним."""

    activated = Signal(object)
    bookmarkRequested = Signal(object, bool)

    def __init__(
        self,
        loader: CoverLoader,
        title: str,
        entries: list[DiskEntry],
        parent: QWidget | None = None,
        target: int = TILE_TARGET,
    ) -> None:
        super().__init__(parent)
        self.entries = list(entries)
        self._tiles: list[DiskTile] = []
        self._animated_covers = False
        self._columns = 0
        self._tile_width = 0
        self._tile_target = max(
            TILE_MIN, min(TILE_MAX, int(target))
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
        self.grid_layout.setSpacing(TILE_GAP)
        self.grid_layout.setAlignment(
            Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop
        )
        layout.addWidget(self.grid)
        for entry in self.entries:
            tile = DiskTile(
                loader,
                entry.title,
                entry.subtitle,
                entry.cover_url,
                entry.folder,
                self.grid,
                kind=entry.kind,
                track_id=entry.track_id,
                bookmarked=entry.bookmarked,
            )
            tile.set_animated(self._animated_covers)
            tile.set_tile_width(self._tile_target)
            tile.clicked.connect(
                lambda value=entry: self.activated.emit(value)
            )
            tile.bookmarkToggled.connect(
                lambda checked, value=entry: self.bookmarkRequested.emit(
                    value, checked
                )
            )
            self._tiles.append(tile)
        self._reflow()

    def _reflow(self) -> None:
        columns, tile_width = _tile_metrics(
            self.width(), self._tile_target
        )
        if columns == self._columns and tile_width == self._tile_width:
            return
        self._columns = columns
        self._tile_width = tile_width
        for tile in self._tiles:
            self.grid_layout.removeWidget(tile)
            tile.set_tile_width(tile_width)
        for index, tile in enumerate(self._tiles):
            self.grid_layout.addWidget(
                tile, index // columns, index % columns
            )

    def resizeEvent(self, event) -> None:  # noqa: N802, ANN001
        super().resizeEvent(event)
        self._reflow()

    def set_current(self, track_id: int | None) -> None:
        for tile, entry in zip(
            self._tiles, self.entries, strict=False
        ):
            tile.set_current(
                entry.track_id is not None
                and track_id is not None
                and int(entry.track_id) == int(track_id)
            )
            tile.set_inside_playing(
                DiskGrid._entry_contains(entry, track_id)
            )

    def set_playing(self, playing: bool) -> None:
        for tile in self._tiles:
            tile.set_playing(bool(playing))

    def sync_bookmarks(self, flags: list[bool]) -> None:
        for index, tile in enumerate(self._tiles):
            if index < len(flags):
                tile.set_bookmarked(bool(flags[index]))

    def set_animated_covers(self, animated: bool) -> None:
        animated = bool(animated)
        self._animated_covers = animated
        for tile in self._tiles:
            tile.set_animated(animated)


class DiskBookmarksView(QWidget):
    """Все закладки «Проводника», сгруппированные по категориям."""

    activated = Signal(object)
    bookmarkRequested = Signal(object, bool)

    def __init__(
        self, loader: CoverLoader, parent: QWidget | None = None
    ) -> None:
        super().__init__(parent)
        self._loader = loader
        self._sections: list[BookmarkSection] = []
        self._tile_target = TILE_TARGET
        self._current_id: int | None = None
        self._playing = False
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
        _configure_opaque_scroll(
            self.scroll,
            self.content,
            viewport_name="diskViewport",
        )
        self.scroll.setWidget(self.content)
        self._content_layout = QVBoxLayout(self.content)
        self._content_layout.setContentsMargins(
            TILE_LEFT, 4, TILE_RIGHT, TILE_RIGHT
        )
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
    def entries(self) -> list[DiskEntry]:
        return [
            entry
            for section in self._sections
            for entry in section.entries
        ]

    @property
    def sections(self) -> list[tuple[str, list[DiskEntry]]]:
        return [
            (section.title_label.text(), list(section.entries))
            for section in self._sections
        ]

    def set_tile_target(self, target: int) -> None:
        target = max(TILE_MIN, min(TILE_MAX, int(target)))
        if target == self._tile_target:
            return
        self._tile_target = target
        for section in self._sections:
            section._tile_target = target
            section._reflow()

    def set_sections(
        self,
        sections: list[tuple[str, list[DiskEntry]]],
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
        self.setUpdatesEnabled(False)
        for section in self._sections:
            # Убираем старую секцию из раскладки и прячем до удаления.
            # setParent(None) делал её отдельным окном: при быстрой
            # пересборке такие окна мигали поверх интерфейса.
            self._content_layout.removeWidget(section)
            section.hide()
            section.deleteLater()
        self._sections = []
        for title, entries in sections:
            if not entries:
                continue
            section = BookmarkSection(
                self._loader,
                title,
                entries,
                self.content,
                target=self._tile_target,
            )
            section.activated.connect(self.activated.emit)
            section.bookmarkRequested.connect(
                self.bookmarkRequested.emit
            )
            self._content_layout.insertWidget(
                self._content_layout.count() - 1, section
            )
            self._sections.append(section)
        for section in self._sections:
            section.set_animated_covers(self._animated_covers)
            section._reflow()
            # Плитки пересоздаются вместе с фильтром закладок, поэтому
            # текущий трек и состояние плеера нужно применить заново.
            section.set_current(self._current_id)
            section.set_playing(self._playing)
        self.content.updateGeometry()
        self._content_layout.activate()
        if preserve_scroll:
            self._restore_scroll()
            # Раскладка секций и сеток доезжает не сразу: восстанавливаем
            # позицию несколько раз, когда уже известна итоговая высота.
            self._scroll_restore_left = 2
            self._scroll_restore_timer.start(0)
        else:
            self.scroll.verticalScrollBar().setValue(0)
        QTimer.singleShot(
            0, lambda token=token: self._finish_sections_render(token)
        )

    def _finish_sections_render(self, token: int) -> None:
        if token != self._content_token:
            return
        self.content.updateGeometry()
        self._content_layout.activate()
        self.setUpdatesEnabled(True)
        self.content.update()
        self.scroll.viewport().update()
        self.update()

    def _capture_scroll_anchor(self) -> tuple[str, str, int] | None:
        viewport = self.scroll.viewport()
        for section in self._sections:
            title = section.title_label.text()
            for entry, tile in zip(
                section.entries, section._tiles, strict=False
            ):
                pos = tile.mapTo(viewport, QPoint(0, 0))
                if pos.y() + tile.height() > 0:
                    return title, entry.key, pos.y()
        return None

    def _anchor_tile(self, anchor: tuple[str, str, int]):
        title, key, _offset = anchor
        for section in self._sections:
            if section.title_label.text() != title:
                continue
            for entry, tile in zip(
                section.entries, section._tiles, strict=False
            ):
                if entry.key == key:
                    return tile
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
                tile = self._anchor_tile(self._scroll_anchor)
                if tile is not None:
                    viewport = self.scroll.viewport()
                    pos = tile.mapTo(viewport, QPoint(0, 0))
                    target = bar.value() + pos.y() - self._scroll_anchor[2]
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

    def set_current(self, track_id: int | None) -> None:
        self._current_id = None if track_id is None else int(track_id)
        for section in self._sections:
            section.set_current(self._current_id)

    def set_playing(self, playing: bool) -> None:
        self._playing = bool(playing)
        for section in self._sections:
            section.set_playing(self._playing)

    def set_animated_covers(self, animated: bool) -> None:
        animated = bool(animated)
        self._animated_covers = animated
        for section in self._sections:
            section.set_animated_covers(animated)

    def sync_bookmarks(self, flags: list[bool]) -> None:
        offset = 0
        for section in self._sections:
            count = len(section.entries)
            section.sync_bookmarks(flags[offset : offset + count])
            offset += count

    def prepare_for_focus(self) -> None:
        """Отменяет отложенное восстановление скролла перед фокусом."""
        self._scroll_restore_timer.stop()
        self._scroll_restore_left = 0
        self._restoring_scroll = False

    def scroll_to_track(self, track_id: int) -> bool:
        for section in self._sections:
            for tile, entry in zip(
                section._tiles, section.entries, strict=False
            ):
                if DiskGrid._entry_contains(entry, track_id):
                    self.scroll.ensureWidgetVisible(tile, 0, 60)
                    return True
        return False


class SearchSection(QWidget):
    """Категория результатов поиска с виртуализированной сеткой."""

    activated = Signal(object)
    bookmarkRequested = Signal(object, bool)

    def __init__(
        self,
        loader: CoverLoader,
        title: str,
        entries: list[DiskEntry],
        parent: QWidget | None = None,
        outer_scroll: QScrollArea | None = None,
        target: int = TILE_TARGET,
    ) -> None:
        super().__init__(parent)
        self.entries = list(entries)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(8)
        self.title_label = QLabel(title, self)
        self.title_label.setObjectName("bookmarksSection")
        layout.addWidget(self.title_label)
        self.grid = DiskGrid(
            loader,
            self,
            embedded=True,
            outer_scroll=outer_scroll,
        )
        # В результатах поиска не подсвечиваем альбомы, исполнителей и
        # папки, внутри которых лежит играющий трек: со стороны это
        # выглядит как случайное выделение.
        self.grid.set_inside_highlight(False)
        self.grid.set_tile_target(target)
        self.grid.activated.connect(self.activated.emit)
        self.grid.bookmarkRequested.connect(self.bookmarkRequested.emit)
        layout.addWidget(self.grid)
        self.grid.set_entries(self.entries)

    def set_tile_target(self, target: int) -> None:
        self.grid.set_tile_target(target)

    def set_current(self, track_id: int | None) -> None:
        self.grid.set_current(track_id)

    def set_playing(self, playing: bool) -> None:
        self.grid.set_playing(playing)

    def set_animated_covers(self, animated: bool) -> None:
        self.grid.set_animated_covers(animated)

    def sync_bookmarks(self, flags: list[bool]) -> None:
        self.grid.sync_bookmarks(flags)


class DiskSearchView(QWidget):
    """Результаты поиска «Проводника» по категориям."""

    activated = Signal(object)
    bookmarkRequested = Signal(object, bool)
    scrollRestored = Signal()

    def __init__(
        self, loader: CoverLoader, parent: QWidget | None = None
    ) -> None:
        super().__init__(parent)
        self._loader = loader
        self._sections: list[SearchSection] = []
        self._tile_target = TILE_TARGET
        self._current_id: int | None = None
        self._playing = False
        self._animated_covers = False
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
        _configure_opaque_scroll(
            self.scroll,
            self.content,
            viewport_name="diskViewport",
        )
        self.scroll.setWidget(self.content)
        self._content_layout = QVBoxLayout(self.content)
        self._content_layout.setContentsMargins(
            TILE_LEFT, 4, TILE_RIGHT, TILE_RIGHT
        )
        self._content_layout.setSpacing(18)
        self._content_layout.addStretch(1)
        self._wheel_scroller = SmoothWheelScroller(self.scroll, 96)
        layout.addWidget(self.scroll, 1)
        self._saved_scroll = 0
        self._at_bottom = False
        self._restoring_scroll = False
        self._scroll_restore_left = 0
        self._scroll_restore_timer = QTimer(self)
        self._scroll_restore_timer.setSingleShot(True)
        self._scroll_restore_timer.timeout.connect(
            self._step_scroll_restore
        )
        self.scroll.verticalScrollBar().valueChanged.connect(
            self._on_scroll_changed
        )

    @property
    def entries(self) -> list[DiskEntry]:
        return [
            entry
            for section in self._sections
            for entry in section.entries
        ]

    @property
    def sections(self) -> list[tuple[str, list[DiskEntry]]]:
        return [
            (section.title_label.text(), list(section.entries))
            for section in self._sections
        ]

    def set_tile_target(self, target: int) -> None:
        target = max(TILE_MIN, min(TILE_MAX, int(target)))
        if target == self._tile_target:
            return
        self._tile_target = target
        for section in self._sections:
            section.set_tile_target(target)

    def set_sections(
        self, sections: list[tuple[str, list[DiskEntry]]]
    ) -> None:
        # Пока пересобираем секции, скроллбар может временно
        # схлопнуться в 0 — не запоминаем это как позицию пользователя.
        self._restoring_scroll = True
        for section in self._sections:
            self._content_layout.removeWidget(section)
            section.hide()
            section.deleteLater()
        self._sections = []
        for title, entries in sections:
            if not entries:
                continue
            section = SearchSection(
                self._loader,
                title,
                entries,
                self.content,
                self.scroll,
                target=self._tile_target,
            )
            section.activated.connect(self.activated.emit)
            section.bookmarkRequested.connect(
                self.bookmarkRequested.emit
            )
            self._content_layout.insertWidget(
                self._content_layout.count() - 1, section
            )
            self._sections.append(section)
        for section in self._sections:
            section.set_animated_covers(self._animated_covers)
            section.set_current(self._current_id)
            section.set_playing(self._playing)
        self.content.updateGeometry()
        self._content_layout.activate()
        self._restore_scroll()
        # Раскладка секций и сеток доезжает не сразу: восстанавливаем
        # позицию несколько раз, когда уже известна итоговая высота.
        self._scroll_restore_left = 2
        self._scroll_restore_timer.start(0)

    def _on_scroll_changed(self, value: int) -> None:
        if self._restoring_scroll:
            return
        bar = self.scroll.verticalScrollBar()
        self._saved_scroll = max(0, int(value))
        self._at_bottom = (
            bar.maximum() > 0 and int(value) >= bar.maximum() - 2
        )

    def reset_scroll(self) -> None:
        """Новый запрос всегда начинается с верхушки выдачи."""
        self._scroll_restore_timer.stop()
        self._scroll_restore_left = 0
        self._saved_scroll = 0
        self._at_bottom = False
        self._restoring_scroll = True
        self.scroll.verticalScrollBar().setValue(0)
        self._restoring_scroll = False

    def _restore_scroll(self) -> None:
        bar = self.scroll.verticalScrollBar()
        target = (
            bar.maximum()
            if self._at_bottom
            else min(self._saved_scroll, bar.maximum())
        )
        self._restoring_scroll = True
        bar.setValue(max(0, target))

    def _step_scroll_restore(self) -> None:
        if self._scroll_restore_left <= 0:
            self._restoring_scroll = False
            self.scrollRestored.emit()
            return
        self._restore_scroll()
        self._scroll_restore_left -= 1
        if self._scroll_restore_left <= 0:
            self._restoring_scroll = False
            self.scrollRestored.emit()
            return
        self._scroll_restore_timer.start(50)

    def set_current(self, track_id: int | None) -> None:
        self._current_id = None if track_id is None else int(track_id)
        for section in self._sections:
            section.set_current(self._current_id)

    def set_playing(self, playing: bool) -> None:
        self._playing = bool(playing)
        for section in self._sections:
            section.set_playing(self._playing)

    def set_animated_covers(self, animated: bool) -> None:
        animated = bool(animated)
        self._animated_covers = animated
        for section in self._sections:
            section.set_animated_covers(animated)

    def sync_bookmarks(self, flags: list[bool]) -> None:
        offset = 0
        for section in self._sections:
            count = len(section.entries)
            section.sync_bookmarks(flags[offset : offset + count])
            offset += count

    def prepare_for_focus(self) -> None:
        """Отменяет отложенное восстановление скролла перед фокусом."""
        self._scroll_restore_timer.stop()
        self._scroll_restore_left = 0
        self._restoring_scroll = False

    def scroll_to_track(self, track_id: int) -> bool:
        for section in self._sections:
            for index, entry in enumerate(section.entries):
                if DiskGrid._entry_contains(entry, track_id):
                    section.grid.scroll_to_index(index, animated=False)
                    return True
        return False


class DiskPage(QWidget):
    playRequested = Signal(object)
    bookmarkChanged = Signal(str)
    bookmarkToggled = Signal(object, bool)
    bookmarkRemovalRequested = Signal(object)
    bookmarksCleared = Signal()
    tracksViewChanged = Signal(bool)
    libraryReady = Signal()
    viewReady = Signal()
    scanStarted = Signal()
    scanProgress = Signal(int, int, int, str)
    scanFinished = Signal(int, object)
    scanFailed = Signal(int, str)
    shuffleOrbitRequested = Signal()

    def __init__(
        self,
        loader: CoverLoader,
        settings,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._loader = loader
        self._settings = settings
        self._tracks: list[DiskTrack] = []
        self._nav_stack: list[tuple] = []
        self._view_mode = self._settings.disk_view
        self._animated_covers = bool(
            getattr(self._settings, "disk_animated_covers", False)
        )
        self._search_query = ""
        self._pending_search_text = ""
        self._tile_target = self._settings.disk_tile_size
        self._current_id: int | None = None
        self._playing = False
        self._defer_bookmark_removal = False
        self._pending_bookmark_tracks: set[str] = set()
        self._pending_bookmark_albums: set[str] = set()
        self._pending_bookmark_artists: set[str] = set()
        self._dirty_bookmark_pages: set[int] = set()
        self._bookmark_ui_signature: tuple | None = None
        self._tracks_view_visible = False
        self._nav_restored = False
        self._scanning = False
        self._scan_generation = 0
        self._scan_folder: Path | None = None
        self._scanned_folder: Path | None = None
        self._build_token = 0
        self._search_show_token = 0
        self._pending_search_show: tuple[int, str] | None = None
        self._busy_pending: tuple[int, str] | None = None
        self._freeze_release_token = 0
        self._pending_focus_id: int | None = None
        self._pending_focus_animated: bool | None = False
        self._focus_apply_timer = QTimer(self)
        self._focus_apply_timer.setSingleShot(True)
        self._focus_apply_timer.setInterval(0)
        self._focus_apply_timer.timeout.connect(self._apply_pending_focus)
        self._busy_delay = QTimer(self)
        self._busy_delay.setSingleShot(True)
        self._busy_delay.setInterval(220)
        self._busy_delay.timeout.connect(self._show_pending_busy)
        self._built_views: set[str] = set()
        self._groups_cache: dict[str, list[DiskGroup]] = {}
        self._all_groups_cache: dict[str, list[DiskGroup]] = {}
        self._folder_index: dict[Path, list[DiskTrack]] = {}
        self._direct_index: dict[Path, list[DiskTrack]] = {}
        self._children_index: dict[Path, set[Path]] = {}
        self._track_key_by_id: dict[int, str] = {}
        self._album_key_by_id: dict[int, str] = {}
        self._track_ids_by_key: dict[str, list[int]] = {}
        self._track_path_variants: dict[str, Path] = {}
        self._folder_path_variants: dict[str, Path] = {}
        self._folder_cover_urls: dict[
            tuple[Path, tuple[str, ...]], str
        ] = {}
        self.setObjectName("diskPage")

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 6)
        root.setSpacing(8)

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
        root.addWidget(self.top_bar)

        self.view_button = RoundButton(
            "more", 42, "Вид «Проводника»", style="bare",
            parent=self.top_bar,
        )
        self.view_button.clicked.connect(self._open_view_menu)
        self.back_button = RoundButton(
            "back", 42, "Назад", style="bare", parent=self.top_bar
        )
        self.back_button.clicked.connect(self._back)
        self.back_button.hide()

        self.change_button = RoundButton(
            "folder",
            42,
            "Сменить папку",
            style="bare",
            parent=self.top_bar,
        )
        self.change_button.clicked.connect(self._choose_folder)
        self.refresh_button = RoundButton(
            "refresh",
            42,
            "Обновить каталог",
            style="bare",
            parent=self.top_bar,
        )
        self.refresh_button.clicked.connect(self._refresh_catalog)
        self.search_bar = LocalSearchBar(
            self.top_bar, "трек, альбом, исполнитель, папка..."
        )
        self.search_bar.textChanged.connect(self._schedule_search_changed)
        self._search_delay = QTimer(self)
        self._search_delay.setSingleShot(True)
        self._search_delay.setInterval(300)
        self._search_delay.timeout.connect(self._apply_pending_search)
        self._top_timer = QTimer(self)
        self._top_timer.setSingleShot(True)
        self._top_timer.setInterval(16)
        self._top_timer.timeout.connect(self._place_top_buttons)

        self.stack = QStackedWidget(self)
        root.addWidget(self.stack, 1)

        self.empty_page = QWidget(self)
        empty_layout = QVBoxLayout(self.empty_page)
        empty_layout.setContentsMargins(20, 20, 20, 20)
        empty_layout.addStretch(1)
        self.empty_icon = QLabel(self.empty_page)
        self.empty_icon.setPixmap(folder_icon(120).pixmap(120, 120))
        self.empty_icon.setAlignment(Qt.AlignmentFlag.AlignCenter)
        empty_layout.addWidget(self.empty_icon)
        self.empty_title = QLabel("Добавьте путь до музыки", self.empty_page)
        self.empty_title.setObjectName("diskEmptyTitle")
        self.empty_title.setAlignment(Qt.AlignmentFlag.AlignCenter)
        empty_layout.addWidget(self.empty_title)
        self.empty_hint = QLabel(
            "Выберите папку с музыкой на диске — приложение "
            "просканирует её.",
            self.empty_page,
        )
        self.empty_hint.setObjectName("diskEmptyHint")
        self.empty_hint.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.empty_hint.setWordWrap(True)
        empty_layout.addWidget(self.empty_hint)
        choose_row = QHBoxLayout()
        choose_row.addStretch(1)
        self.choose_button = QPushButton("Выбрать папку", self.empty_page)
        self.choose_button.setObjectName("primaryButton")
        self.choose_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.choose_button.setMinimumHeight(44)
        self.choose_button.clicked.connect(self._choose_folder)
        choose_row.addWidget(self.choose_button)
        choose_row.addStretch(1)
        empty_layout.addSpacing(10)
        empty_layout.addLayout(choose_row)
        empty_layout.addStretch(1)
        self.stack.addWidget(self.empty_page)

        self.scan_page = QWidget(self)
        scan_layout = QVBoxLayout(self.scan_page)
        scan_layout.setContentsMargins(20, 20, 20, 20)
        scan_layout.addStretch(1)
        self.scan_title = QLabel("Сканируем папку…", self.scan_page)
        self.scan_title.setObjectName("diskEmptyTitle")
        self.scan_title.setAlignment(Qt.AlignmentFlag.AlignCenter)
        scan_layout.addWidget(self.scan_title)
        self.scan_label = QLabel("", self.scan_page)
        self.scan_label.setObjectName("diskEmptyHint")
        self.scan_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.scan_label.setWordWrap(True)
        scan_layout.addWidget(self.scan_label)
        self.progress = QProgressBar(self.scan_page)
        self.progress.setObjectName("diskProgress")
        self.progress.setTextVisible(False)
        self.progress.setFixedHeight(8)
        self.progress.setMinimumWidth(420)
        progress_row = QHBoxLayout()
        progress_row.addStretch(1)
        progress_row.addWidget(self.progress)
        progress_row.addStretch(1)
        scan_layout.addSpacing(12)
        scan_layout.addLayout(progress_row)
        scan_layout.addStretch(1)
        self.stack.addWidget(self.scan_page)

        self.content_page = QWidget(self)
        content_layout = QVBoxLayout(self.content_page)
        content_layout.setContentsMargins(0, 0, 0, 0)
        content_layout.setSpacing(0)
        self.content_stack = QStackedWidget(self.content_page)
        content_layout.addWidget(self.content_stack)
        self.list_widget = TrackList(
            self._loader,
            self.content_page,
            large=True,
            columns=2,
            show_actions=False,
            show_bookmark=True,
        )
        self.list_widget.playRequested.connect(self.playRequested.emit)
        self.list_widget.bookmarkRequested.connect(
            self._on_list_bookmark
        )
        self.content_stack.addWidget(self.list_widget)
        self.cover_page = DiskViewPage(
            self._loader, self.content_page, header=False
        )
        self.albums_page = DiskViewPage(self._loader, self.content_page)
        self.artists_page = DiskViewPage(self._loader, self.content_page)
        self.artist_albums_page = DiskViewPage(
            self._loader, self.content_page
        )
        self.folders_page = DiskViewPage(self._loader, self.content_page)
        self.group_tracks_page = DiskViewPage(
            self._loader, self.content_page
        )
        for page in (
            self.cover_page,
            self.albums_page,
            self.artists_page,
            self.artist_albums_page,
            self.folders_page,
            self.group_tracks_page,
        ):
            page.grid.activated.connect(self._open_entry)
            page.grid.bookmarkRequested.connect(
                self._on_grid_bookmark
            )
            page.set_animated_covers(self._animated_covers)
            self.content_stack.addWidget(page)
        self.bookmarks_view = DiskBookmarksView(
            self._loader, self.content_page
        )
        self.bookmarks_view.set_animated_covers(self._animated_covers)
        self.bookmarks_view.activated.connect(self._open_entry)
        self.bookmarks_view.bookmarkRequested.connect(
            self._on_grid_bookmark
        )
        self.content_stack.addWidget(self.bookmarks_view)
        self.search_view = DiskSearchView(
            self._loader, self.content_page
        )
        self.search_view.set_animated_covers(self._animated_covers)
        self.search_view.activated.connect(self._open_entry)
        self.search_view.bookmarkRequested.connect(
            self._on_grid_bookmark
        )
        self.search_view.scrollRestored.connect(
            self._finish_deferred_search_show
        )
        self.content_stack.addWidget(self.search_view)
        self.stack.addWidget(self.content_page)
        self._view_freeze = ScreenFreeze(self.content_page)

        self.stack.setCurrentWidget(self.empty_page)
        self.busy = DiskBusyOverlay(self)
        self.scanProgress.connect(self._on_scan_progress)
        self.scanFinished.connect(self._on_scan_finished)
        self.scanFailed.connect(self._on_scan_failed)
        self._apply_tile_target(self._tile_target, save=False)
        QTimer.singleShot(0, self._place_top_buttons)

    # ------------------------------------------------------------------ API

    @property
    def animated_covers(self) -> bool:
        return self._animated_covers

    def find_track_path_variant(self, path) -> Path | None:  # noqa: ANN001
        """Канонический путь трека из библиотеки без перебора тысяч путей."""
        if not self._track_path_variants:
            return None
        return self._track_path_variants.get(_variant_path_key(path))

    def find_folder_path_variant(self, folder) -> Path | None:  # noqa: ANN001
        if not self._folder_path_variants:
            return None
        return self._folder_path_variants.get(_variant_path_key(folder))

    def set_animated_covers(self, active: bool) -> None:
        active = bool(active)
        self._animated_covers = active
        for page in self._grid_pages():
            page.set_animated_covers(active)
        self.bookmarks_view.set_animated_covers(active)
        self.search_view.set_animated_covers(active)

    @property
    def playback_tracks(self) -> list[DiskTrack]:
        return self._current_tracks()

    @property
    def tracks(self) -> list[DiskTrack]:
        return list(self._tracks)

    def set_current(self, track_id: int | None) -> None:
        self._current_id = None if track_id is None else int(track_id)
        self.list_widget.set_playing(self._current_id)
        for page in self._grid_pages():
            page.grid.set_current(self._current_id)
        self.bookmarks_view.set_current(self._current_id)
        self.search_view.set_current(self._current_id)

    def set_play_state(self, playing: bool) -> None:
        self._playing = bool(playing)
        self.list_widget.set_play_state(self._playing)
        for page in self._grid_pages():
            page.grid.set_playing(self._playing)
        self.bookmarks_view.set_playing(self._playing)
        self.search_view.set_playing(self._playing)

    def is_track_list_visible(self) -> bool:
        if not self._tracks:
            return False
        if self.content_stack.currentWidget() in {
            self.bookmarks_view,
            self.search_view,
        }:
            return False
        if self._view_mode == "cover":
            return True
        return (
            self._view_mode == "list"
            and self.content_stack.currentWidget() is self.list_widget
        )

    def center_track(
        self, track_id: int, animated: bool | None = True
    ) -> bool:
        track_id = int(track_id)
        widget = self.content_stack.currentWidget()
        if widget is self.list_widget:
            return bool(
                self.list_widget.scroll_to_track(
                    track_id, animated=animated
                )
            )
        if widget is self.bookmarks_view:
            return bool(self.bookmarks_view.scroll_to_track(track_id))
        if widget is self.search_view:
            return bool(self.search_view.scroll_to_track(track_id))
        if not isinstance(widget, DiskViewPage):
            return False
        entries = widget.grid.entries
        for index, entry in enumerate(entries):
            if entry.track_id == track_id:
                widget.grid.scroll_to_index(
                    index, animated=animated
                )
                return True
            tracks = entry.tracks or []
            if any(int(track.id) == track_id for track in tracks):
                widget.grid.scroll_to_index(
                    index, animated=animated
                )
                return True
        return False

    def has_pending_focus(self) -> bool:
        """Есть ли ещё не применённый фокус на трек."""
        return self._pending_focus_id is not None

    def _schedule_pending_focus_apply(self, delay: int = 0) -> None:
        if self._pending_focus_id is None:
            return
        self._focus_apply_timer.start(max(0, int(delay)))

    def _request_focus(
        self, track_id: int, animated: bool | None = True
    ) -> None:
        self._pending_focus_id = int(track_id)
        self._pending_focus_animated = animated
        self._schedule_pending_focus_apply(0)

    def _view_is_building(self) -> bool:
        if self._scanning or self._busy_pending is not None:
            return True
        return self.stack.currentWidget() is self.scan_page

    def _prepare_view_for_focus(self, widget) -> None:  # noqa: ANN001
        prepare = getattr(widget, "prepare_for_focus", None)
        if callable(prepare):
            prepare()
        elif isinstance(widget, DiskViewPage):
            widget.grid.prepare_for_focus()

    def _finish_view_focus(
        self, widget, animated: bool | None  # noqa: ANN001
    ) -> None:
        if animated:
            return
        if widget is self.list_widget:
            self.list_widget.prepare_visible()
        elif isinstance(widget, DiskViewPage):
            widget.grid.prepare_visible()

    def _apply_pending_focus(self, instant: bool = False) -> bool:
        track_id = self._pending_focus_id
        if track_id is None:
            return True
        if not self.isVisible():
            # Дождёмся showEvent: скрытый виджет ещё не имеет
            # окончательной геометрии для центрирования.
            return False
        if self._view_is_building():
            self._schedule_pending_focus_apply(30)
            return False
        if self.stack.currentWidget() is self.empty_page:
            self._pending_focus_id = None
            self._pending_focus_animated = False
            return True
        if self.stack.currentWidget() is not self.content_page:
            self._schedule_pending_focus_apply(30)
            return False
        widget = self.content_stack.currentWidget()
        self._prepare_view_for_focus(widget)
        animated = False if instant else self._pending_focus_animated
        found = bool(self.center_track(track_id, animated=animated))
        if not found:
            # Трека нет в текущем представлении — фокусировать нечего.
            self._pending_focus_id = None
            self._pending_focus_animated = False
            return True
        self._finish_view_focus(widget, animated)
        self._pending_focus_id = None
        self._pending_focus_animated = False
        return True

    def settle_pending_focus(self, instant: bool = True) -> bool:
        """Применяет отложенный фокус после окончательной раскладки."""
        self._focus_apply_timer.stop()
        return self._apply_pending_focus(instant=instant)

    def _schedule_center_current(self, animated: bool = True) -> None:
        if self._current_id is None:
            return
        self._request_focus(int(self._current_id), animated=animated)

    def _focus_playing_track(self, animated: bool = True) -> None:
        if self._current_id is not None and self._playing:
            self._schedule_center_current(animated=animated)

    def reveal_track(
        self, track_id: int, animated: bool | None = True
    ) -> None:
        if not self._tracks:
            return
        # Не переключаем вид: текущий трек должен подсвечиваться
        # и находиться в том режиме, который выбрал пользователь.
        self._request_focus(int(track_id), animated=animated)

    def _group_for_track(
        self, mode: str, track: DiskTrack
    ) -> DiskGroup | None:
        key = _album_key(track) if mode == "albums" else _artist_key(track)
        track_key = _track_key(track)
        for group in self._all_groups(mode):
            if group.key != key:
                continue
            if any(
                _track_key(item) == track_key for item in group.tracks
            ):
                return group
        return None

    def _focus_album_track(
        self, track: DiskTrack, animated: bool | None
    ) -> None:
        track_id = int(track.id)
        group = self._group_for_track("albums", track)
        if group is None:
            self.reveal_track(track_id, animated=animated)
            return
        top = self._nav_stack[-1] if self._nav_stack else None
        if (
            top is not None
            and top[0] == "group"
            and top[1] == "albums"
            and top[4] == group.key
        ):
            self.reveal_track(track_id, animated=animated)
            return
        self._cancel_pending_build()
        self._nav_stack = [
            (
                "group",
                "albums",
                group.title,
                list(group.tracks),
                group.key,
                "album",
            )
        ]
        self._save_nav_state()
        self._render()
        self.reveal_track(track_id, animated=animated)

    def _focus_artist_track(
        self, track: DiskTrack, animated: bool | None
    ) -> None:
        track_id = int(track.id)
        artist = self._group_for_track("artists", track)
        if artist is None:
            self.reveal_track(track_id, animated=animated)
            return
        albums = group_tracks(
            list(artist.tracks),
            "albums",
            self._settings.disk_music_dir,
        )
        album_key = _album_key(track)
        album = next(
            (
                item
                for item in albums
                if item.key == album_key
                and any(
                    _track_key(candidate) == _track_key(track)
                    for candidate in item.tracks
                )
            ),
            None,
        )
        nav: list[tuple] = [
            (
                "artist_albums",
                artist.title,
                list(artist.tracks),
                artist.key,
                albums,
            )
        ]
        if album is not None:
            nav.append(
                (
                    "group",
                    "albums",
                    album.title,
                    list(album.tracks),
                    album.key,
                    "album",
                )
            )
        if self._nav_matches(nav):
            self.reveal_track(track_id, animated=animated)
            return
        self._cancel_pending_build()
        self._nav_stack = nav
        self._save_nav_state()
        self._render()
        self.reveal_track(track_id, animated=animated)

    def _nav_matches(self, nav: list[tuple]) -> bool:
        if len(self._nav_stack) != len(nav):
            return False
        for current, target in zip(self._nav_stack, nav, strict=False):
            if current[0] != target[0]:
                return False
            if current[0] == "artist_albums" and current[3] != target[3]:
                return False
            if current[0] == "group" and (
                current[1] != target[1] or current[4] != target[4]
            ):
                return False
        return True

    def _cancel_pending_build(self) -> None:
        """Отменяет фоновую сборку плиток, если фокус уже открыл трек."""
        self._build_token += 1
        self._busy_delay.stop()
        self._busy_pending = None
        self.busy.stop()

    def focus_track(
        self, track, animated: bool | None = None
    ) -> None:  # noqa: ANN001
        """Открывает категорию или папки трека и центрирует его в списке."""
        if track is None or not self._tracks:
            return
        track_id = int(track.id)
        if self._view_mode == "albums":
            if self._settings.disk_bookmarks_only:
                self.reveal_track(track_id, animated=animated)
            else:
                self._focus_album_track(track, animated)
            return
        if self._view_mode == "artists":
            if self._settings.disk_bookmarks_only:
                self.reveal_track(track_id, animated=animated)
            else:
                self._focus_artist_track(track, animated)
            return
        if self._view_mode != "folders":
            self.reveal_track(track_id, animated=animated)
            return
        folder = getattr(track, "folder", None)
        root = self._settings.disk_music_dir
        if folder is None or root is None:
            self.reveal_track(track_id, animated=animated)
            return
        folder = Path(folder)
        root = Path(root)
        if self._nav_stack:
            top = self._nav_stack[-1]
            if top and top[0] == "folder_tracks" and top[1] == folder:
                self.reveal_track(track_id, animated=animated)
                return
        nav: list[tuple] = []
        try:
            relative = folder.relative_to(root)
        except ValueError:
            relative = None
        if relative is not None:
            current = root
            for part in relative.parts:
                current = current / part
                nav.append(("folder", current))
        tracks = list(self._direct_index.get(folder, []))
        if not tracks:
            tracks = [
                item for item in self._tracks if item.folder == folder
            ]
        if not tracks:
            self.reveal_track(track_id, animated=animated)
            return
        nav.append(
            (
                "folder_tracks",
                folder,
                folder.name or str(folder),
                tracks,
            )
        )
        self._cancel_pending_build()
        self._nav_stack = nav
        self._save_nav_state()
        self._render()
        self.reveal_track(track_id, animated=animated)

    def activate(self) -> None:
        folder = self._settings.disk_music_dir
        if folder is None or not folder.exists():
            self._show_empty()
            return
        if self._tracks:
            self._restore_nav_state()
            self._render()
            self.libraryReady.emit()
            return
        if self._scanning:
            self.stack.setCurrentWidget(self.scan_page)
            self._place_top_buttons()
            return
        if self._scanned_folder == folder:
            self._show_empty(
                "В папке не найдено музыки",
                "Выберите другую папку или добавьте аудиофайлы.",
            )
            return
        cached = load_library_cache(folder)
        if cached is not None:
            self._scanned_folder = folder
            self._tracks = cached
            self._reset_library_state()
            self._rebuild_folder_index()
            if not self._tracks:
                self._show_empty(
                    "В папке не найдено музыки",
                    "Нажмите «Обновить каталог», если добавили файлы.",
                )
                return
            self.stack.setCurrentWidget(self.content_page)
            self._restore_nav_state()
            self._render()
            self.libraryReady.emit()
            return
        self._start_scan(folder)

    # --------------------------------------------------------------- folder

    def _choose_folder(self) -> None:
        current = self._settings.disk_music_dir
        start = str(current) if current is not None else ""
        folder = QFileDialog.getExistingDirectory(
            self, "Выберите папку с музыкой", start
        )
        if not folder:
            return
        path = Path(folder)
        self._settings.disk_music_dir = path
        self._settings.disk_nav = []
        self._start_scan(path)

    def _refresh_catalog(self) -> None:
        folder = self._settings.disk_music_dir
        if folder is None or self._scanning:
            return
        self._start_scan(folder)

    def rescan_catalog(self) -> None:
        """Принудительно перечитывает каталог после очистки кэша."""
        folder = self._settings.disk_music_dir
        if folder is None:
            return
        self._start_scan(folder)

    def show_root(self) -> None:
        """Возвращает «Проводник» к корню текущего вида."""
        self._search_query = ""
        self._nav_stack.clear()
        self._save_nav_state()
        self._render()

    def _start_scan(self, folder: Path) -> None:
        self._scan_generation += 1
        generation = self._scan_generation
        self._scan_folder = folder
        self._scanned_folder = None
        self._scanning = True
        self._tracks = []
        self.scanStarted.emit()
        self._reset_library_state()
        self.scan_title.setText("Сканируем папку…")
        self.scan_label.setText(str(folder))
        self.progress.setRange(0, 0)
        self.stack.setCurrentWidget(self.scan_page)
        self.total_label.setText("")
        self.view_button.hide()
        self.back_button.hide()
        self.change_button.setVisible(True)
        self.refresh_button.setVisible(True)
        self.change_button.setEnabled(False)
        self.refresh_button.setEnabled(False)
        self._place_top_buttons()

        def progress(done: int, total: int, name: str) -> None:
            if generation != self._scan_generation:
                return
            if done == total or done % 5 == 0:
                try:
                    self.scanProgress.emit(
                        generation, done, total, name
                    )
                except RuntimeError:
                    return

        def work() -> None:
            try:
                tracks = scan_music_folder(
                    folder,
                    progress=progress,
                    cancelled=lambda: generation != self._scan_generation,
                )
            except RuntimeError:
                return
            except Exception as exc:  # noqa: BLE001
                try:
                    self.scanFailed.emit(generation, str(exc))
                except RuntimeError:
                    pass
                return
            if generation == self._scan_generation:
                try:
                    self.scanFinished.emit(generation, tracks)
                except RuntimeError:
                    pass

        threading.Thread(target=work, daemon=True).start()

    def _on_scan_progress(
        self, generation: int, done: int, total: int, name: str
    ) -> None:
        if generation != self._scan_generation:
            return
        if total > 0:
            self.progress.setRange(0, total)
            self.progress.setValue(done)
        self.scan_label.setText(
            f"{done} из {total} · {name}" if total else name
        )

    def _on_scan_finished(self, generation: int, tracks) -> None:
        if generation != self._scan_generation:
            return
        self._scanning = False
        self.change_button.setEnabled(True)
        self.refresh_button.setEnabled(True)
        self._scanned_folder = self._scan_folder
        self._tracks = list(tracks or [])
        self._reset_library_state()
        self._rebuild_folder_index()
        if self._scanned_folder is not None:
            save_library_cache(self._scanned_folder, self._tracks)
        if not self._tracks:
            self._show_empty(
                "В папке не найдено музыки",
                "Выберите другую папку или добавьте аудиофайлы.",
            )
            return
        self.stack.setCurrentWidget(self.content_page)
        self._restore_nav_state()
        self._render()
        self.libraryReady.emit()

    def _on_scan_failed(self, generation: int, message: str) -> None:
        if generation != self._scan_generation:
            return
        self._scanning = False
        self.change_button.setEnabled(True)
        self.refresh_button.setEnabled(True)
        self.busy.stop()
        self._show_empty("Не удалось прочитать папку", message)

    # ------------------------------------------------------------------ data

    def _grid_pages(self) -> tuple[DiskViewPage, ...]:
        return (
            self.cover_page,
            self.albums_page,
            self.artists_page,
            self.artist_albums_page,
            self.folders_page,
            self.group_tracks_page,
        )

    def _bookmark_sets(self) -> tuple[set[str], set[str], set[str]]:
        data = self._settings.disk_bookmarks
        return (
            set(data["tracks"]),
            set(data["albums"]),
            set(data["artists"]),
        )

    def _bookmark_icon_sets(self) -> tuple[set[str], set[str], set[str]]:
        """Закладки без тех, что ждут отложенного удаления."""
        tracks, albums, artists = self._bookmark_sets()
        return (
            tracks - self._pending_bookmark_tracks,
            albums - self._pending_bookmark_albums,
            artists - self._pending_bookmark_artists,
        )

    def set_defer_bookmark_removal(self, enabled: bool) -> None:
        """Откладывает фактическое удаление закладок на время уведомления."""
        self._defer_bookmark_removal = bool(enabled)

    def _pending_bookmark_set(self, kind: str) -> set[str]:
        kind = str(kind)
        if kind in {"track", "tracks"}:
            return self._pending_bookmark_tracks
        if kind in {"artist", "artists"}:
            return self._pending_bookmark_artists
        return self._pending_bookmark_albums

    def _refresh_after_bookmark_change(self) -> None:
        if self._settings.disk_bookmarks_only:
            self._freeze_view_build()
            self._built_views.clear()
            for page in self._grid_pages():
                page.grid.set_entries([])
            self._render()
            return
        self._refresh_bookmarks_ui()

    def clear_pending_bookmark_removals(self) -> None:
        if not (
            self._pending_bookmark_tracks
            or self._pending_bookmark_albums
            or self._pending_bookmark_artists
        ):
            return
        self._pending_bookmark_tracks.clear()
        self._pending_bookmark_albums.clear()
        self._pending_bookmark_artists.clear()
        self._refresh_after_bookmark_change()

    def defer_bookmark_key(self, kind: str, value: str) -> None:
        pending = self._pending_bookmark_set(kind)
        value = str(value)
        if value in pending:
            return
        pending.add(value)
        self._refresh_after_bookmark_change()

    def cancel_bookmark_key(self, kind: str, value: str) -> None:
        pending = self._pending_bookmark_set(kind)
        value = str(value)
        if value not in pending:
            return
        pending.discard(value)
        self._refresh_after_bookmark_change()

    def commit_bookmark_key(self, kind: str, value: str) -> None:
        pending = self._pending_bookmark_set(kind)
        value = str(value)
        pending.discard(value)
        data = self._settings.disk_bookmarks
        tracks = set(data["tracks"])
        albums = set(data["albums"])
        artists = set(data["artists"])
        normalized = str(kind)
        if normalized in {"track", "tracks"}:
            tracks.discard(value)
        elif normalized in {"artist", "artists"}:
            artists.discard(value)
        else:
            albums.discard(value)
        self._settings.disk_bookmarks = {
            "tracks": sorted(tracks),
            "albums": sorted(albums),
            "artists": sorted(artists),
        }
        self._refresh_after_bookmark_change()

    @staticmethod
    def _search_key(text: str) -> str:
        return " ".join(
            str(text or "").casefold().replace("ё", "е").split()
        )

    def _entity_matches_search(self, text: str) -> bool:
        if not self._search_query:
            return True
        return self._search_query in self._search_key(text)

    def _track_title_matches(self, track: DiskTrack) -> bool:
        return self._entity_matches_search(
            f"{track.title} {track.version or ''}"
        )

    def _search_tracks(self) -> list[DiskTrack]:
        tracks = [
            track
            for track in self._tracks
            if self._track_title_matches(track)
        ]
        tracks.sort(
            key=lambda track: (
                track.title.casefold(),
                (
                    track.artists[0].name
                    if track.artists
                    else ""
                ).casefold(),
            )
        )
        return tracks

    def _schedule_search_changed(self, text: str) -> None:
        self._pending_search_text = str(text or "")
        if not self._search_key(self._pending_search_text):
            # Очистку применяем сразу: страница должна вернуться без
            # задержки, пока пользователь стирает запрос.
            self._search_delay.stop()
            self._on_search_changed(self._pending_search_text)
            return
        self._search_delay.start()

    def _apply_pending_search(self) -> None:
        self._on_search_changed(self._pending_search_text)

    def _search_entry_index(self) -> int | None:
        for index, item in enumerate(self._nav_stack):
            if item and item[0] == "search":
                return index
        return None

    def _flush_pending_search(self) -> None:
        if self._search_delay.isActive():
            self._search_delay.stop()
            self._on_search_changed(self._pending_search_text)

    def _on_search_changed(self, text: str) -> None:
        self._search_delay.stop()
        query = self._search_key(text)
        if query == self._search_query:
            return
        self._search_query = query
        self._built_views.clear()
        self._groups_cache.clear()
        if query:
            index = self._search_entry_index()
            if index is None:
                # Страница выдачи поиска становится отдельным уровнем
                # навигации: из найденного альбома «Назад» вернёт сюда.
                self._nav_stack.append(("search",))
            else:
                del self._nav_stack[index + 1:]
        else:
            self._nav_stack = [
                item
                for item in self._nav_stack
                if not item or item[0] != "search"
            ]
        self.search_view.reset_scroll()
        self._save_nav_state()
        self._render()
        self._focus_playing_track(animated=False)

    def _filtered_tracks(self) -> list[DiskTrack]:
        if self._settings.disk_bookmarks_only:
            tracks_set, _albums, _artists = self._bookmark_sets()
            tracks = [
                track
                for track in self._tracks
                if _track_key(track) in tracks_set
            ]
        else:
            tracks = list(self._tracks)
        return tracks

    def _track_bookmarked(self, track: DiskTrack) -> bool:
        tracks_set, _albums, _artists = self._bookmark_icon_sets()
        return _track_key(track) in tracks_set

    def _album_bookmarked(self, group: DiskGroup) -> bool:
        _tracks, albums, _artists = self._bookmark_icon_sets()
        return group.key in albums

    def _artist_bookmarked(self, group: DiskGroup) -> bool:
        _tracks, _albums, artists = self._bookmark_icon_sets()
        return group.key in artists

    def _album_has_bookmarks(self, group: DiskGroup) -> bool:
        tracks_set, albums, _artists = self._bookmark_sets()
        return group.key in albums or any(
            _track_key(track) in tracks_set for track in group.tracks
        )

    def _artist_has_bookmarks(self, group: DiskGroup) -> bool:
        tracks_set, albums, artists = self._bookmark_sets()
        if group.key in artists:
            return True
        for track in group.tracks:
            if _track_key(track) in tracks_set:
                return True
            if _album_key(track) in albums:
                return True
        return False

    def _folder_bookmarked(self, folder: Path) -> bool:
        _tracks, albums, _artists = self._bookmark_sets()
        return str(folder) in albums

    def _bookmarked_nav_container(self) -> bool:
        """Открыта ли папка/альбом/исполнитель, отмеченный закладкой."""
        if not self._settings.disk_bookmarks_only:
            return False
        _tracks, albums, artists = self._bookmark_sets()
        for item in self._nav_stack:
            kind = item[0]
            if kind in {"folder", "folder_tracks"}:
                if str(item[1]) in albums:
                    return True
            elif kind == "group" and len(item) > 5:
                key = str(item[4])
                if item[5] == "artist":
                    if key in artists:
                        return True
                elif key in albums:
                    return True
            elif kind == "artist_albums":
                if str(item[3]) in artists:
                    return True
        return False

    def _group_visible(self, group: DiskGroup, mode: str) -> bool:
        if not self._settings.disk_bookmarks_only:
            return True
        if mode == "artists":
            return self._artist_has_bookmarks(group)
        return self._album_has_bookmarks(group)

    def _current_tracks(self) -> list[DiskTrack]:
        if not self._nav_stack:
            if (
                self._settings.disk_bookmarks_only
                and self.content_stack.currentWidget() is self.bookmarks_view
            ):
                # В режиме закладок порядок воспроизведения должен совпадать
                # с порядком плиток на экране, а не с порядком файлов в папках.
                return [
                    entry.track
                    for entry in self.bookmarks_view.entries
                    if entry.kind == "track" and entry.track is not None
                ]
            return self._filtered_tracks()
        top = self._nav_stack[-1]
        if top[0] == "search":
            return self._search_tracks()
        if top[0] == "group":
            tracks = list(top[3])
        elif top[0] == "folder_tracks":
            tracks = list(top[3])
        elif top[0] == "artist_albums":
            return list(top[2])
        else:
            return list(self._tracks)
        if self._settings.disk_bookmarks_only and not (
            self._bookmarked_nav_container()
        ):
            tracks_set, _albums, _artists = self._bookmark_sets()
            tracks = [
                track
                for track in tracks
                if _track_key(track) in tracks_set
            ]
        return tracks

    # --------------------------------------------------------------- views

    def _show_empty(
        self,
        title: str = "Добавьте путь до музыки",
        hint: str = "Выберите папку с музыкой на диске — приложение "
        "просканирует её.",
        *,
        choose: bool = True,
    ) -> None:
        self.empty_title.setText(title)
        self.empty_hint.setText(hint)
        self.choose_button.setVisible(choose)
        self.stack.setCurrentWidget(self.empty_page)
        self._notify_tracks_view(False)
        self.total_label.setText("")
        folder = self._settings.disk_music_dir
        has_folder = folder is not None and folder.exists()
        self.change_button.setVisible(has_folder)
        self.refresh_button.setVisible(has_folder)
        self.view_button.setVisible(has_folder)
        self.back_button.setVisible(
            bool(self._nav_stack)
            and self._nav_stack[-1][0] != "search"
        )
        self._place_top_buttons()
        self.viewReady.emit()
        self._release_view_freeze()

    def _place_top_buttons(self) -> None:
        center = TILE_LEFT + 10
        x = max(0, center - 21)
        y = max(0, (self.top_bar.height() - 42) // 2)
        for button in (
            self.view_button,
            self.back_button,
        ):
            if button.isHidden():
                continue
            button.move(x, y)
            button.raise_()
            x += button.width() + 6
        self.search_bar.move(x, y)
        self.search_bar.raise_()
        right = self.top_bar.width() - TILE_RIGHT
        for button in (
            self.refresh_button,
            self.change_button,
        ):
            if button.isHidden():
                continue
            right -= button.width()
            button.move(max(0, right), y)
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

    def _top_text(self, count: int) -> str:
        word = plural_ru(count, "трек", "трека", "треков")
        return f"{count} {word}"

    def _notify_tracks_view(self, visible: bool) -> None:
        visible = bool(visible)
        if visible == self._tracks_view_visible:
            return
        self._tracks_view_visible = visible
        self.tracksViewChanged.emit(visible)

    def _show_list(
        self,
        tracks: list[DiskTrack],
        total_text: str,
        *,
        root: bool,
    ) -> None:
        self._set_list_tracks(tracks)
        self.content_stack.show()
        self.content_stack.setCurrentWidget(self.list_widget)
        self._notify_tracks_view(True)
        self.stack.setCurrentWidget(self.content_page)
        self.total_label.setText(total_text)
        self.view_button.show()
        self.back_button.setVisible(not root)
        self.change_button.setVisible(True)
        self.refresh_button.setVisible(True)
        self._place_top_buttons()
        QTimer.singleShot(0, self.list_widget.refresh_visible)
        self.viewReady.emit()
        self._release_view_freeze_when_ready()

    def _show_track_tiles(
        self,
        tracks: list[DiskTrack],
        title: str,
        subtitle: str,
    ) -> None:
        entries = [self._track_entry(track) for track in tracks]
        self.group_tracks_page.grid.set_entries(entries)
        self.group_tracks_page.set_header(title, subtitle)
        self._show_grid_page(
            self.group_tracks_page, subtitle, root=False
        )

    def _show_grid_page(
        self,
        page: DiskViewPage,
        total_text: str,
        *,
        root: bool,
    ) -> None:
        if id(page) in self._dirty_bookmark_pages:
            self._sync_grid_page_bookmarks(page)
            self._dirty_bookmark_pages.discard(id(page))
        self.content_stack.show()
        self.content_stack.setCurrentWidget(page)
        self.stack.setCurrentWidget(self.content_page)
        self._notify_tracks_view(
            page is self.cover_page or page is self.group_tracks_page
        )
        self.total_label.setText(total_text)
        self.view_button.show()
        self.back_button.setVisible(not root)
        self.change_button.setVisible(True)
        self.refresh_button.setVisible(True)
        self._place_top_buttons()
        page.grid.prepare_visible()
        page.update()
        page.grid.scroll.viewport().update()
        self.content_stack.update()
        self.viewReady.emit()
        self._release_view_freeze_when_ready()

    def _set_list_tracks(self, tracks: list[DiskTrack]) -> None:
        ids = [int(track.id) for track in tracks]
        current = [int(track.id) for track in self.list_widget.tracks]
        if ids != current:
            self.list_widget.set_tracks(
                tracks, lambda _track_id: False
            )
        self.list_widget.set_likes_visible(False)
        self.list_widget.set_bookmarked_ids(
            {int(track.id) for track in tracks if self._track_bookmarked(track)}
        )
        self.list_widget.set_playing(self._current_id)
        self.list_widget.set_play_state(self._playing)

    def _render(self) -> None:
        self._search_show_token += 1
        if self._pending_search_show is not None:
            self._pending_search_show = None
            self.search_view.setUpdatesEnabled(True)
        if not self._tracks:
            self._show_empty()
            return
        if self._nav_stack:
            self._render_nav()
            return
        self._render_root()

    def _render_root(self) -> None:
        if self._settings.disk_bookmarks_only:
            self._render_bookmarks_root()
            return
        mode = self._view_mode
        if mode == "list":
            tracks = self._filtered_tracks()
            if not tracks:
                self._show_empty(
                    "В закладках нет треков",
                    "Отметьте треки закладкой — они появятся здесь.",
                    choose=False,
                )
                return
            self._show_list(tracks, self._top_text(len(tracks)), root=True)
            return
        if mode == "folders":
            self._render_folders_root()
            return
        if mode not in self._built_views:
            self._start_async_build(mode)
            return
        tracks = self._filtered_tracks()
        if mode == "cover":
            self._show_grid_page(
                self.cover_page, self._top_text(len(tracks)), root=True
            )
            return
        page = (
            self.albums_page if mode == "albums" else self.artists_page
        )
        groups = self._groups_cache.get(mode) or []
        count = len(groups)
        if not count:
            self._show_empty(
                "В закладках нет альбомов"
                if mode == "albums"
                else "В закладках нет исполнителей",
                "Отметьте их закладкой — они появятся здесь.",
                choose=False,
            )
            return
        self._show_grid_page(
            page, self._top_text(len(tracks)), root=True
        )

    def _render_nav(self) -> None:
        top = self._nav_stack[-1]
        kind = top[0]
        if kind == "search":
            self._render_search_results()
            return
        if kind == "group":
            self._render_group(top)
            return
        if kind == "folder":
            self._render_folder(top[1])
            return
        if kind == "folder_tracks":
            self._render_folder_tracks(top[1], top[2], top[3])
            return
        if kind == "artist_albums":
            self._render_artist_albums(top)
            return
        self._render_root()

    def _render_group(self, top: tuple) -> None:
        title = top[2]
        tracks = list(top[3])
        if self._settings.disk_bookmarks_only and not (
            self._bookmarked_nav_container()
        ):
            tracks_set, _albums, _artists = self._bookmark_sets()
            tracks = [
                track
                for track in tracks
                if _track_key(track) in tracks_set
            ]
        if not tracks:
            self._show_empty(
                "В закладках нет треков"
                if self._settings.disk_bookmarks_only
                else "Треков нет",
                "Отметьте треки закладкой — они появятся здесь."
                if self._settings.disk_bookmarks_only
                else "Выберите другой альбом.",
                choose=False,
            )
            return
        word = plural_ru(len(tracks), "трек", "трека", "треков")
        subtitle = f"{len(tracks)} {word}"
        if self._settings.disk_tiles_in_groups:
            self._show_track_tiles(tracks, title, subtitle)
        else:
            self._show_list(
                tracks, f"{title} · {subtitle}", root=False
            )

    def _render_folder_tracks(
        self, path: Path, title: str, tracks: list[DiskTrack]
    ) -> None:
        tracks = list(tracks)
        if self._settings.disk_bookmarks_only and not (
            self._bookmarked_nav_container()
        ):
            tracks_set, _albums, _artists = self._bookmark_sets()
            tracks = [
                track
                for track in tracks
                if _track_key(track) in tracks_set
            ]
        if not tracks:
            self._show_empty(
                "В закладках нет треков"
                if self._settings.disk_bookmarks_only
                else "В этой папке нет треков",
                "Отметьте треки закладкой — они появятся здесь."
                if self._settings.disk_bookmarks_only
                else "Выберите другую папку.",
                choose=False,
            )
            return
        label = title or path.name or "Все треки"
        word = plural_ru(len(tracks), "трек", "трека", "треков")
        subtitle = f"{len(tracks)} {word}"
        if self._settings.disk_tiles_in_groups:
            self._show_track_tiles(tracks, label, subtitle)
        else:
            self._show_list(
                tracks, f"{label} · {subtitle}", root=False
            )

    def _render_artist_albums(self, top: tuple) -> None:
        title = top[1]
        groups: list[DiskGroup] = list(top[4])
        if self._settings.disk_bookmarks_only and not (
            self._bookmarked_nav_container()
        ):
            groups = [
                group
                for group in groups
                if self._group_visible(group, "albums")
            ]
        if not groups:
            self._show_empty(
                "В закладках нет альбомов"
                if self._settings.disk_bookmarks_only
                else "Альбомов нет",
                "Отметьте альбомы закладкой — они появятся здесь."
                if self._settings.disk_bookmarks_only
                else "Выберите другого исполнителя.",
                choose=False,
            )
            return
        entries = [
            self._group_entry(group, "albums") for group in groups
        ]
        self.artist_albums_page.grid.set_entries(entries)
        word = plural_ru(len(entries), "альбом", "альбома", "альбомов")
        self.artist_albums_page.set_header(
            "Альбомы", f"{len(entries)} {word}"
        )
        self._show_grid_page(
            self.artist_albums_page, title, root=False
        )

    def _render_folder(self, folder: Path) -> None:
        children = self._child_folders(folder)
        entries = self._folder_entries(
            folder,
            children,
            show_all=self._bookmarked_nav_container(),
        )
        if not entries:
            self._show_empty(
                "В закладках нет папок"
                if self._settings.disk_bookmarks_only
                else "В этой папке нет музыки",
                "Отметьте папки закладкой — они появятся здесь."
                if self._settings.disk_bookmarks_only
                else "Выберите другую папку.",
                choose=False,
            )
            return
        self.folders_page.grid.set_entries(entries)
        folders = sum(
            1 for entry in entries if entry.kind == "folder"
        )
        tracks = self._tracks_under(folder)
        word = plural_ru(len(children), "папка", "папки", "папок")
        tracks_word = plural_ru(
            len(tracks), "трек", "трека", "треков"
        )
        self.folders_page.set_header(
            folder.name or str(folder),
            f"{folders} {word} · {len(tracks)} {tracks_word}",
        )
        self._show_grid_page(
            self.folders_page,
            self._top_text(len(self._filtered_tracks())),
            root=False,
        )

    def _render_folders_root(self) -> None:
        root = self._settings.disk_music_dir
        if root is None:
            self._show_empty()
            return
        if self._settings.disk_bookmarks_only:
            self._render_bookmarks_root()
            return
        children = self._child_folders(root)
        if not children:
            tracks = self._filtered_tracks()
            if not tracks:
                self._show_empty(
                    "В папке не найдено музыки",
                    "Выберите другую папку или добавьте аудиофайлы.",
                    choose=False,
                )
                return
            self._show_list(
                tracks, self._top_text(len(tracks)), root=True
            )
            return
        entries = self._folder_entries(root, children)
        if not entries:
            self._show_empty(
                "В этой папке нет музыки",
                "Выберите другую папку или добавьте аудиофайлы.",
                choose=False,
            )
            return
        self.folders_page.grid.set_entries(entries)
        tracks = self._filtered_tracks()
        visible_folders = sum(
            1 for entry in entries if entry.kind == "folder"
        )
        word = plural_ru(
            visible_folders, "папка", "папки", "папок"
        )
        tracks_word = plural_ru(
            len(tracks), "трек", "трека", "треков"
        )
        self.folders_page.set_header(
            "Папки",
            f"{visible_folders} {word} · {len(tracks)} {tracks_word}",
        )
        self._show_grid_page(
            self.folders_page, self._top_text(len(tracks)), root=True
        )

    def _all_groups(self, mode: str) -> list[DiskGroup]:
        groups = self._all_groups_cache.get(mode)
        if groups is None:
            groups = group_tracks(
                self._tracks, mode, self._settings.disk_music_dir
            )
            self._all_groups_cache[mode] = groups
        return groups

    def _search_sections(self) -> list[tuple[str, list[DiskEntry]]]:
        """Результаты поиска по всему каталогу, по категориям."""
        root = self._settings.disk_music_dir
        track_entries = [
            self._track_entry(track) for track in self._search_tracks()
        ]
        album_entries = [
            self._group_entry(group, "albums")
            for group in self._all_groups("albums")
            if self._entity_matches_search(group.title)
        ]
        artist_entries = [
            self._group_entry(group, "artists")
            for group in self._all_groups("artists")
            if self._entity_matches_search(group.title)
        ]
        folder_entries = self._search_folder_entries(root)
        return [
            ("Треки", track_entries),
            ("Альбомы", album_entries),
            ("Исполнители", artist_entries),
            ("Папки", folder_entries),
        ]

    def _search_folder_entries(
        self, root: Path | None
    ) -> list[DiskEntry]:
        _icon_tracks, icon_albums, _icon_artists = (
            self._bookmark_icon_sets()
        )
        entries: list[DiskEntry] = []
        for folder in self._folder_index:
            if not self._entity_matches_search(folder.name):
                continue
            relative = ""
            if root is not None:
                try:
                    relative_path = folder.relative_to(root)
                except ValueError:
                    continue
                if not relative_path.parts:
                    continue
                relative = relative_path.as_posix()
            tracks = self._tracks_under(folder)
            if not tracks:
                continue
            count = len(tracks)
            word = plural_ru(count, "трек", "трека", "треков")
            subtitle = f"{count} {word}"
            if "/" in relative:
                subtitle = f"{relative} · {subtitle}"
            entries.append(
                DiskEntry(
                    kind="folder",
                    key=str(folder),
                    title=folder.name or str(folder),
                    subtitle=subtitle,
                    cover_url=self._folder_cover_url(tracks, folder),
                    folder=True,
                    tracks=tracks,
                    path=folder,
                    bookmarked=str(folder) in icon_albums,
                    count=count,
                )
            )
        entries.sort(key=lambda entry: entry.title.casefold())
        return entries

    def _render_search_results(self) -> None:
        sections = [
            (title, entries)
            for title, entries in self._search_sections()
            if entries
        ]
        if not sections:
            self._show_empty(
                "Ничего не найдено",
                "Попробуйте изменить запрос.",
                choose=False,
            )
            return
        was_current = (
            self.content_stack.currentWidget() is self.search_view
        )
        defer_show = not was_current and bool(self.search_view._sections)
        if defer_show:
            # Возвращаемся из папки/альбома: собираем выдачу, пока
            # пользователь ещё видит предыдущую страницу, и показываем
            # её только после окончательной раскладки и скролла.
            self.search_view.setUpdatesEnabled(False)
        self.search_view.set_sections(sections)
        self.search_view.set_current(self._current_id)
        self.search_view.set_playing(self._playing)
        total_text = self._sections_total_text(sections)
        if defer_show:
            self._pending_search_show = (
                self._search_show_token,
                total_text,
            )
        else:
            self._show_bookmarks_page(self.search_view, total_text)

    def _finish_deferred_search_show(self) -> None:
        pending = self._pending_search_show
        if pending is None:
            return
        token, total_text = pending
        if token != self._search_show_token:
            return
        self._pending_search_show = None
        self.search_view.setUpdatesEnabled(True)
        self._show_bookmarks_page(self.search_view, total_text)

    @staticmethod
    def _sections_total_text(
        sections: list[tuple[str, list[DiskEntry]]],
    ) -> str:
        names = {
            "Треки": ("трек", "трека", "треков"),
            "Альбомы": ("альбом", "альбома", "альбомов"),
            "Папки": ("папка", "папки", "папок"),
            "Исполнители": (
                "исполнитель",
                "исполнителя",
                "исполнителей",
            ),
        }
        parts: list[str] = []
        for title, entries in sections:
            count = len(entries)
            parts.append(
                f"{count} {plural_ru(count, *names[title])}"
            )
        return " · ".join(parts)

    @staticmethod
    def _bookmark_entry_artist(entry: DiskEntry) -> str:
        track = entry.track
        if track is None and entry.tracks:
            track = entry.tracks[0]
        artists = getattr(track, "artists", None) or []
        if artists:
            return str(getattr(artists[0], "name", "") or "").casefold()
        return ""

    def _sort_bookmark_entries(
        self,
        track_entries: list[DiskEntry],
        album_entries: list[DiskEntry],
        artist_entries: list[DiskEntry],
        folder_entries: list[DiskEntry],
    ) -> None:
        mode = self._settings.disk_bookmark_sort
        if mode == "artist":
            track_entries.sort(
                key=lambda entry: (
                    self._bookmark_entry_artist(entry),
                    entry.title.casefold(),
                    entry.subtitle.casefold(),
                )
            )
            album_entries.sort(
                key=lambda entry: (
                    self._bookmark_entry_artist(entry),
                    entry.title.casefold(),
                )
            )
            artist_entries.sort(key=lambda entry: entry.title.casefold())
            folder_entries.sort(key=lambda entry: entry.title.casefold())
            return
        if mode == "added":
            added = self._settings.disk_bookmark_added

            def added_key(kind: str):
                stamps = added.get(kind, {})

                def key(entry: DiskEntry) -> tuple[float, str, str]:
                    return (
                        -float(stamps.get(entry.key, 0.0)),
                        entry.title.casefold(),
                        entry.subtitle.casefold(),
                    )

                return key

            track_entries.sort(key=added_key("tracks"))
            album_entries.sort(key=added_key("albums"))
            artist_entries.sort(key=added_key("artists"))
            folder_entries.sort(key=added_key("albums"))
            return
        track_entries.sort(
            key=lambda entry: (
                entry.title.casefold(),
                entry.subtitle.casefold(),
            )
        )
        album_entries.sort(key=lambda entry: entry.title.casefold())
        folder_entries.sort(key=lambda entry: entry.title.casefold())
        artist_entries.sort(key=lambda entry: entry.title.casefold())

    def _set_bookmark_sort(self, mode: str) -> None:
        if mode not in {"alpha", "artist", "added"}:
            return
        if self._settings.disk_bookmark_sort == mode:
            return
        self._settings.disk_bookmark_sort = mode
        if not (
            self._settings.disk_bookmarks_only
            and not self._nav_stack
            and self.content_stack.currentWidget() is self.bookmarks_view
        ):
            return
        current = self._current_id
        self._freeze_view_build()
        self._render_bookmarks_root()
        if current is not None:
            self._schedule_center_current(animated=False)
            QTimer.singleShot(
                100, self._release_view_freeze_when_ready
            )
        else:
            self._release_view_freeze_when_ready()

    def _render_bookmarks_root(self) -> None:
        """Все закладки, сгруппированные по категориям."""
        root = self._settings.disk_music_dir
        tracks_set, albums_set, artists_set = self._bookmark_sets()
        _icon_tracks, icon_albums, _icon_artists = (
            self._bookmark_icon_sets()
        )

        album_groups = (
            self._bookmark_groups("albums") if albums_set else {}
        )
        artist_groups = (
            self._bookmark_groups("artists") if artists_set else {}
        )
        album_entries: list[DiskEntry] = []
        folder_entries: list[DiskEntry] = []
        for raw in sorted(albums_set, key=str.casefold):
            group = album_groups.get(raw)
            if group is not None:
                album_entries.append(
                    self._group_entry(group, "albums")
                )
                continue
            try:
                folder = Path(raw)
            except (TypeError, ValueError, OSError):
                continue
            if not folder.is_absolute():
                continue
            if not (
                folder in self._folder_index
                or folder in self._children_index
                or folder in self._direct_index
            ):
                continue
            tracks = self._tracks_under(folder)
            count = len(tracks)
            word = plural_ru(count, "трек", "трека", "треков")
            relative = ""
            if root is not None:
                try:
                    relative = folder.relative_to(root).as_posix()
                except ValueError:
                    relative = ""
            subtitle = f"{count} {word}"
            if relative and "/" in relative:
                subtitle = f"{relative} · {subtitle}"
            folder_entries.append(
                DiskEntry(
                    kind="folder",
                    key=str(folder),
                    title=folder.name or str(folder),
                    subtitle=subtitle,
                    cover_url=self._folder_cover_url(tracks, folder),
                    folder=True,
                    tracks=tracks,
                    path=folder,
                    bookmarked=str(folder) in icon_albums,
                    count=count,
                )
            )

        artist_entries = []
        for raw in sorted(artists_set, key=str.casefold):
            group = artist_groups.get(str(raw).casefold())
            if group is not None:
                artist_entries.append(self._group_entry(group, "artists"))

        track_entries = [
            self._track_entry(track)
            for track in self._tracks
            if _track_key(track) in tracks_set
        ]
        self._sort_bookmark_entries(
            track_entries,
            album_entries,
            artist_entries,
            folder_entries,
        )
        sections = [
            ("Треки", track_entries),
            ("Альбомы", album_entries),
            ("Исполнители", artist_entries),
            ("Папки", folder_entries),
        ]
        sections = [
            (title, entries) for title, entries in sections if entries
        ]
        if not sections:
            self._show_empty(
                "В закладках пусто",
                "Отметьте трек, альбом, папку или исполнителя "
                "закладкой — они появятся здесь.",
                choose=False,
            )
            return
        preserve_scroll = (
            self.content_stack.currentWidget() is self.bookmarks_view
            and self.bookmarks_view.isVisible()
        )
        self.bookmarks_view.set_sections(
            sections, preserve_scroll=preserve_scroll
        )
        self.bookmarks_view.set_current(self._current_id)
        self.bookmarks_view.set_playing(self._playing)
        self._show_bookmarks_page(
            self.bookmarks_view, self._sections_total_text(sections)
        )

    def _bookmark_groups(self, mode: str) -> dict[str, DiskGroup]:
        """Полные группы альбомов/исполнителей для закладок."""
        groups = group_tracks(
            self._tracks, mode, self._settings.disk_music_dir
        )
        return {group.key: group for group in groups}

    def _show_bookmarks_page(
        self,
        page: DiskBookmarksView | DiskSearchView,
        total_text: str,
    ) -> None:
        self.content_stack.show()
        self.content_stack.setCurrentWidget(page)
        self.stack.setCurrentWidget(self.content_page)
        self._notify_tracks_view(False)
        self.total_label.setText(total_text)
        self.view_button.show()
        self.back_button.setVisible(False)
        self.change_button.setVisible(True)
        self.refresh_button.setVisible(True)
        self._place_top_buttons()
        page.update()
        page.scroll.viewport().update()
        self.content_stack.update()
        self._release_view_freeze_when_ready()

    # --------------------------------------------------------------- folders

    def _rebuild_folder_index(self) -> None:
        """Строит индексы папок один раз, чтобы не сканировать список."""
        self._folder_index = {}
        self._direct_index = {}
        self._children_index = {}
        self._track_key_by_id = {}
        self._album_key_by_id = {}
        self._track_ids_by_key = {}
        self._track_path_variants = {}
        self._folder_path_variants = {}
        for track in self._tracks:
            track_id = int(track.id)
            key = _track_key(track)
            self._track_key_by_id[track_id] = key
            self._album_key_by_id[track_id] = _album_key(track)
            self._track_ids_by_key.setdefault(key, []).append(track_id)
            self._track_path_variants.setdefault(
                _variant_path_key(track.path), track.path
            )
            self._folder_path_variants.setdefault(
                _variant_path_key(track.folder), track.folder
            )
        root = self._settings.disk_music_dir
        for track in self._tracks:
            folder = track.folder
            self._direct_index.setdefault(folder, []).append(track)
            if root is None:
                self._folder_index.setdefault(folder, []).append(track)
                continue
            try:
                folder.relative_to(root)
            except ValueError:
                self._folder_index.setdefault(folder, []).append(track)
                continue
            current = folder
            while True:
                self._folder_index.setdefault(current, []).append(track)
                if current == root or current.parent == current:
                    break
                parent = current.parent
                self._children_index.setdefault(parent, set()).add(current)
                current = parent

    def _child_folders(self, folder: Path) -> list[Path]:
        return sorted(
            self._children_index.get(folder, set()),
            key=lambda item: item.name.casefold(),
        )

    def _tracks_under(self, folder: Path) -> list[DiskTrack]:
        return list(self._folder_index.get(folder, []))

    def track_bookmarked(self, track: DiskTrack) -> bool:
        return self._track_bookmarked(track)

    def toggle_track_bookmark(self, track: DiskTrack) -> bool:
        data = self._settings.disk_bookmarks
        tracks = set(data["tracks"])
        albums = set(data["albums"])
        artists = set(data["artists"])
        key = _track_key(track)
        bookmarked = key in self._bookmark_icon_sets()[0]
        checked = not bookmarked
        if not checked and self._defer_bookmark_removal:
            self.defer_bookmark_key("track", key)
            self.bookmarkRemovalRequested.emit(self._track_entry(track))
            return False
        self._pending_bookmark_tracks.discard(key)
        if checked:
            tracks.add(key)
        else:
            tracks.discard(key)
        self._settings.disk_bookmarks = {
            "tracks": sorted(tracks),
            "albums": sorted(albums),
            "artists": sorted(artists),
        }
        self._refresh_after_bookmark_change()
        self.bookmarkChanged.emit(
            "Добавлено в закладки" if checked else "Удалено из закладок"
        )
        if checked:
            # Сообщаем MainPage, чтобы он отменил отложенное удаление
            # и добавил парную закладку в «Звёзды».
            self.bookmarkToggled.emit(self._track_entry(track), True)
        return checked

    def current_folder(self) -> Path | None:
        """Папка, открытая в «Проводнике», или корень каталога."""
        for item in reversed(self._nav_stack):
            if item and item[0] in {"folder", "folder_tracks"}:
                try:
                    return Path(item[1])
                except (TypeError, ValueError):
                    break
        return self._settings.disk_music_dir

    def folder_tracks_for_orbit(self, recursive: bool) -> list[DiskTrack]:
        folder = self.current_folder()
        if folder is None:
            return []
        index = self._folder_index if recursive else self._direct_index
        return list(index.get(folder, []))

    def orbit_tracks_for_folder(
        self, folder: Path, recursive: bool
    ) -> list[DiskTrack]:
        """Очередь локальной орбиты для сохранённой папки."""
        index = self._folder_index if recursive else self._direct_index
        return list(index.get(folder, []))

    def has_cached_library(self) -> bool:
        folder = self._settings.disk_music_dir
        if folder is None or not Path(folder).is_dir():
            return False
        return load_library_cache(Path(folder)) is not None

    def is_view_settled(self) -> bool:
        """Текущий вид достроен и готов к показу без «дорисовывания»."""
        if self._scanning:
            return False
        current = self.stack.currentWidget()
        if current is self.empty_page:
            return True
        if current is not self.content_page:
            return False
        if self.has_pending_focus():
            return False
        widget = self.content_stack.currentWidget()
        if widget is self.list_widget:
            if (
                self.list_widget._scroll_anim.state()
                == QAbstractAnimation.State.Running
            ):
                return False
            if self.list_widget._materialize_timer.isActive():
                return False
        if isinstance(widget, DiskViewPage):
            if widget.grid._layout_timer.isActive():
                return False
            if widget.grid._materialize_timer.isActive():
                return False
            if (
                widget.grid._scroll_anim.state()
                == QAbstractAnimation.State.Running
            ):
                return False
        if self._view_freeze.isVisible():
            return False
        return True

    def _folder_cover_url(
        self, tracks: list[DiskTrack], folder: Path
    ) -> str:
        signature = tuple(
            sorted(
                {
                    str(track.cover_path)
                    for track in tracks
                    if track.cover_path is not None
                }
            )
        )
        cache_key = (folder, signature)
        cached = self._folder_cover_urls.get(cache_key)
        if cached is not None:
            return cached

        best_url = ""
        best_score = -1
        seen: set[Path] = set()
        for track in tracks:
            path = track.cover_path
            if path is None or path in seen:
                continue
            seen.add(path)
            score = 0
            try:
                size = QImageReader(str(path)).size()
                if size.isValid():
                    score = size.width() * size.height()
            except Exception:  # noqa: BLE001
                score = 0
            if score <= 0:
                try:
                    score = path.stat().st_size
                except OSError:
                    score = 0
            if score > best_score:
                best_score = score
                best_url = track.get_cover_url("600x600")
        if not best_url:
            best_url = generated_cover_url(str(folder), folder.name)
        self._folder_cover_urls[cache_key] = best_url
        return best_url

    def _folder_entries(
        self,
        folder: Path,
        children: list[Path],
        *,
        show_all: bool = False,
    ) -> list[DiskEntry]:
        tracks_set, albums_set, _artists = self._bookmark_sets()
        _icon_tracks, icon_albums, _icon_artists = (
            self._bookmark_icon_sets()
        )
        only = self._settings.disk_bookmarks_only
        folder_bookmarked = str(folder) in albums_set
        entries: list[DiskEntry] = []
        direct = list(self._direct_index.get(folder, []))
        if only and not show_all and not folder_bookmarked:
            direct = [
                track
                for track in direct
                if _track_key(track) in tracks_set
            ]
        if direct:
            entries.append(
                DiskEntry(
                    kind="folder_tracks",
                    key=str(folder),
                    title="Треки в этой папке",
                    subtitle=f"{len(direct)} "
                    f"{plural_ru(len(direct), 'трек', 'трека', 'треков')}",
                    cover_url=self._folder_cover_url(direct, folder),
                    folder=True,
                    tracks=direct,
                    path=folder,
                    bookmarked=str(folder) in icon_albums,
                    count=len(direct),
                )
            )
        for child in children:
            tracks = self._tracks_under(child)
            child_bookmarked = str(child) in albums_set
            if only and not show_all and not child_bookmarked:
                tracks = [
                    track
                    for track in tracks
                    if _track_key(track) in tracks_set
                ]
            if not tracks:
                continue
            entries.append(
                DiskEntry(
                    kind="folder",
                    key=str(child),
                    title=child.name or str(child),
                    subtitle=f"{len(tracks)} "
                    f"{plural_ru(len(tracks), 'трек', 'трека', 'треков')}",
                    cover_url=self._folder_cover_url(tracks, child),
                    folder=True,
                    tracks=tracks,
                    path=child,
                    bookmarked=str(child) in icon_albums,
                    count=len(tracks),
                )
            )
        return entries

    # --------------------------------------------------------------- entries

    def _track_entry(self, track: DiskTrack) -> DiskEntry:
        subtitle = track.artists[0].name if track.artists else ""
        if getattr(track, "is_cue_segment", False):
            subtitle = f"{subtitle} · CUE" if subtitle else "CUE"
        return DiskEntry(
            kind="track",
            key=_track_key(track),
            title=track.title,
            subtitle=subtitle,
            cover_url=track.get_cover_url("300x300"),
            track=track,
            track_id=int(track.id),
            bookmarked=self._track_bookmarked(track),
        )

    def _group_entry(self, group: DiskGroup, mode: str) -> DiskEntry:
        kind = "artist" if mode == "artists" else "album"
        bookmarked = (
            self._artist_bookmarked(group)
            if kind == "artist"
            else self._album_bookmarked(group)
        )
        return DiskEntry(
            kind=kind,
            key=group.key,
            title=group.title,
            subtitle=group.subtitle,
            cover_url=group.cover_url,
            tracks=list(group.tracks),
            group=group,
            bookmarked=bookmarked,
            count=len(group.tracks),
        )

    def _show_pending_busy(self) -> None:
        pending = self._busy_pending
        self._busy_pending = None
        if pending is None:
            return
        token, text = pending
        if token != self._build_token:
            return
        if self._view_freeze.isVisible():
            # Пользователь уже видит готовый прежний кадр: надпись
            # «Строим…» только выдала бы перестроение.
            return
        self.busy.start(text)

    def _freeze_view_build(self) -> None:
        """Оставляет готовый кадр на месте, пока новый вид собирается."""
        if not self.isVisible():
            return
        if self.stack.currentWidget() is not self.content_page:
            return
        self._view_freeze.cover(self.content_page)

    def _release_view_freeze(self) -> None:
        self._freeze_release_token += 1
        if self._view_freeze.isVisible():
            self._view_freeze.hide()
            self.content_page.repaint()

    def _release_view_freeze_when_ready(
        self, *, delay_ms: int = 90, timeout_ms: int = 600
    ) -> None:
        """Убирает снимок, когда плитки и обложки уже готовы."""
        if not self._view_freeze.isVisible():
            return
        self._freeze_release_token += 1
        token = self._freeze_release_token
        deadline = time.monotonic() + max(0, timeout_ms) / 1000.0

        def tick() -> None:
            if token != self._freeze_release_token:
                return
            if self._loader.has_pending() and time.monotonic() < deadline:
                QTimer.singleShot(25, tick)
                return
            self._view_freeze.hide()
            self.content_page.repaint()

        QTimer.singleShot(max(0, delay_ms), tick)

    def _start_async_build(self, mode: str) -> None:
        self._build_token += 1
        token = self._build_token
        self._busy_delay.stop()
        self.busy.stop()
        self._freeze_view_build()
        # На быстрых переключениях лучше показать готовый прежний кадр,
        # чем пустой экран и появляющиеся по одной плитки.
        self.content_stack.hide()
        self._notify_tracks_view(mode == "cover")
        self._busy_pending = (
            token,
            "Готовим плитки…" if mode != "cover" else "Строим обложки…",
        )
        self._busy_delay.start()
        tracks = self._filtered_tracks()
        groups: list[DiskGroup] = []
        if mode != "cover":
            groups = group_tracks(
                tracks, mode, self._settings.disk_music_dir
            )
            groups = [
                group
                for group in groups
                if self._group_visible(group, mode)
            ]
            self._groups_cache[mode] = groups
        total = len(tracks) if mode == "cover" else len(groups)
        entries: list[DiskEntry] = []
        index = 0
        chunk = 250

        def finish() -> None:
            if token != self._build_token:
                return
            self._busy_delay.stop()
            self._busy_pending = None
            if not entries:
                self.busy.stop()
                if mode == "albums":
                    title = "В закладках нет альбомов"
                elif mode == "artists":
                    title = "В закладках нет исполнителей"
                else:
                    title = "В закладках нет треков"
                self._show_empty(
                    title,
                    "Отметьте их закладкой — они появятся здесь.",
                    choose=False,
                )
                return
            page = (
                self.cover_page
                if mode == "cover"
                else (
                    self.albums_page
                    if mode == "albums"
                    else self.artists_page
                )
            )
            page.grid.set_entries(entries)
            if mode == "albums":
                word = plural_ru(
                    len(entries), "альбом", "альбома", "альбомов"
                )
                page.set_header("Альбомы", f"{len(entries)} {word}")
            elif mode == "artists":
                word = plural_ru(
                    len(entries),
                    "исполнитель",
                    "исполнителя",
                    "исполнителей",
                )
                page.set_header("Исполнители", f"{len(entries)} {word}")
            self._built_views.add(mode)
            self.busy.set_progress(
                100, f"{total} из {total}"
            )
            self.busy.stop()
            self._render_root()
            self._schedule_center_current(animated=False)

        def step() -> None:
            nonlocal index
            if (
                token != self._build_token
                or mode != self._view_mode
                or self._nav_stack
            ):
                return
            if mode == "cover":
                part = tracks[index:index + chunk]
                entries.extend(
                    self._track_entry(track) for track in part
                )
            else:
                part = groups[index:index + chunk]
                entries.extend(
                    self._group_entry(group, mode) for group in part
                )
            index += len(part)
            if index < total:
                percent = int(index * 100 / max(1, total))
                self.busy.set_progress(
                    percent, f"{index} из {total}"
                )
                QTimer.singleShot(0, step)
                return
            finish()

        step()

    # ------------------------------------------------------------ navigation

    def _save_nav_state(self) -> None:
        if not getattr(self._settings, "remember_position", True):
            if getattr(self._settings, "disk_nav", None):
                self._settings.disk_nav = []
            return
        data: list[dict] = []
        for item in self._nav_stack:
            kind = item[0]
            if kind == "search":
                # Выдача поиска — временный уровень, его не сохраняем.
                continue
            if kind == "group":
                data.append(
                    {
                        "kind": "group",
                        "mode": item[1],
                        "title": item[2],
                        "key": item[4],
                    }
                )
            elif kind == "folder":
                data.append({"kind": "folder", "path": str(item[1])})
            elif kind == "folder_tracks":
                data.append(
                    {
                        "kind": "folder_tracks",
                        "path": str(item[1]),
                        "title": item[2],
                    }
                )
            elif kind == "artist_albums":
                data.append(
                    {
                        "kind": "artist_albums",
                        "title": item[1],
                        "key": item[3],
                    }
                )
        self._settings.disk_nav = data

    def _restore_nav_state(self) -> None:
        if self._nav_restored:
            return
        self._nav_restored = True
        if not getattr(self._settings, "remember_position", True):
            # Без запоминания трека и позиции «Проводник» стартует с корня.
            self._nav_stack.clear()
            if getattr(self._settings, "disk_nav", None):
                self._settings.disk_nav = []
            return
        saved = self._settings.disk_nav
        if not saved:
            return
        root = self._settings.disk_music_dir
        stack: list[tuple] = []
        for item in saved:
            kind = str(item.get("kind") or "")
            if kind == "group":
                mode = str(item.get("mode") or "albums")
                if mode not in {"albums", "artists"}:
                    mode = "albums"
                key = str(item.get("key") or "")
                group = next(
                    (
                        group
                        for group in group_tracks(
                            self._tracks, mode, root
                        )
                        if group.key == key
                    ),
                    None,
                )
                if group is None:
                    break
                stack.append(
                    (
                        "group",
                        mode,
                        group.title,
                        list(group.tracks),
                        group.key,
                        "artist" if mode == "artists" else "album",
                    )
                )
            elif kind == "folder":
                path = Path(str(item.get("path") or ""))
                if not path.is_dir():
                    break
                stack.append(("folder", path))
            elif kind == "folder_tracks":
                path = Path(str(item.get("path") or ""))
                if not path.is_dir():
                    break
                tracks = self._tracks_under(path)
                if not tracks:
                    break
                stack.append(
                    (
                        "folder_tracks",
                        path,
                        str(item.get("title") or path.name),
                        tracks,
                    )
                )
            elif kind == "artist_albums":
                key = str(item.get("key") or "")
                group = next(
                    (
                        group
                        for group in group_tracks(
                            self._tracks, "artists", root
                        )
                        if group.key == key
                    ),
                    None,
                )
                if group is None:
                    break
                albums = group_tracks(
                    list(group.tracks), "albums", root
                )
                stack.append(
                    (
                        "artist_albums",
                        group.title,
                        list(group.tracks),
                        group.key,
                        albums,
                    )
                )
            else:
                break
        self._nav_stack = stack

    def _open_entry(self, entry: DiskEntry) -> None:
        if entry.kind == "track":
            if entry.track is not None:
                self.playRequested.emit(entry.track)
            return
        self._freeze_view_build()
        if entry.kind == "album":
            self._nav_stack.append(
                (
                    "group",
                    "albums",
                    entry.title,
                    list(entry.tracks or []),
                    entry.key,
                    entry.kind,
                )
            )
            self._save_nav_state()
            self._render()
            self._focus_playing_track(animated=True)
            return
        if entry.kind == "artist":
            albums = group_tracks(
                list(entry.tracks or []),
                "albums",
                self._settings.disk_music_dir,
            )
            self._nav_stack.append(
                (
                    "artist_albums",
                    entry.title,
                    list(entry.tracks or []),
                    entry.key,
                    albums,
                )
            )
            self._save_nav_state()
            self._render()
            self._focus_playing_track(animated=True)
            return
        if entry.kind == "folder_tracks":
            self._nav_stack.append(
                (
                    "folder_tracks",
                    entry.path,
                    entry.title,
                    list(entry.tracks or []),
                )
            )
            self._save_nav_state()
            self._render()
            self._focus_playing_track(animated=True)
            return
        if entry.kind == "folder":
            path = entry.path
            if path is None:
                return
            if self._child_folders(path):
                self._nav_stack.append(("folder", path))
            else:
                tracks = self._tracks_under(path)
                self._nav_stack.append(
                    ("folder_tracks", path, entry.title, tracks)
                )
            self._save_nav_state()
            self._render()
            self._focus_playing_track(animated=True)

    def _back(self) -> None:
        if not self._nav_stack:
            return
        self._freeze_view_build()
        self._nav_stack.pop()
        self._save_nav_state()
        self._render()
        if self._nav_stack and self._nav_stack[-1][0] == "search":
            # Возвращаемся в выдачу поиска: не дёргаем скролл к
            # текущему треку, пользователь должен остаться там, где был.
            return
        # Возврат к родительской папке должен быть мгновенным: плавная
        # прокрутка к текущему треку добавляла ощутимые полсекунды.
        self._schedule_center_current(animated=False)

    def _apply_tile_target(self, value: int, save: bool = True) -> None:
        value = max(TILE_MIN, min(TILE_MAX, int(value)))
        self._tile_target = value
        for page in self._grid_pages():
            page.grid.set_tile_target(value)
        self.bookmarks_view.set_tile_target(value)
        self.search_view.set_tile_target(value)
        if save:
            self._settings.disk_tile_size = value
        self._focus_playing_track(animated=False)

    def _select_view(self, mode: str) -> None:
        if mode not in {"list", "cover", "albums", "artists", "folders"}:
            return
        if mode == self._view_mode and not self._nav_stack:
            return
        changed = mode != self._view_mode
        self._freeze_view_build()
        self._build_token += 1
        self.busy.stop()
        self._view_mode = mode
        self._settings.disk_view = mode
        self._flush_pending_search()
        self._nav_stack.clear()
        self._save_nav_state()
        self._render()
        track = self._current_track()
        if changed and track is not None:
            # Переключение режима сразу открывает категорию текущего
            # трека (альбом/исполнитель/папку) и центрирует его.
            self.focus_track(track, animated=False)
            return
        self._schedule_center_current(animated=False)

    def _current_track(self) -> DiskTrack | None:
        if self._current_id is None:
            return None
        track_id = int(self._current_id)
        for track in self._tracks:
            if int(track.id) == track_id:
                return track
        return None

    def _open_view_menu(self) -> None:
        albums, artists, folders = self._menu_counts()
        tracks_set, albums_set, artists_set = self._bookmark_sets()
        menu = make_popup_menu(self)
        for mode, label in (
            ("list", "Список"),
            ("cover", "Обложка"),
            ("albums", f"Альбомы · {albums}"),
            ("artists", f"Исполнители · {artists}"),
            ("folders", f"Папки · {folders}"),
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
        group_tiles.setChecked(self._settings.disk_tiles_in_groups)
        group_tiles.triggered.connect(self._toggle_group_tiles)
        animated_covers = menu.addAction("Анимированная обложка")
        animated_covers.setCheckable(True)
        animated_covers.setChecked(self._animated_covers)
        animated_covers.triggered.connect(self._toggle_animated_covers)
        add_tile_size_submenu(
            menu, self._tile_target, self._apply_tile_target
        )
        menu.addSeparator()
        only_bookmarks = menu.addAction("Закладки")
        only_bookmarks.setCheckable(True)
        only_bookmarks.setChecked(self._settings.disk_bookmarks_only)
        only_bookmarks.triggered.connect(
            self._toggle_bookmarks_filter
        )
        sort_menu = make_popup_menu(menu)
        sort_menu.setTitle("Сортировка закладок")
        for value, label in (
            ("alpha", "По алфавиту"),
            ("artist", "По исполнителю"),
            ("added", "По дате добавления"),
        ):
            action = sort_menu.addAction(label)
            action.setCheckable(True)
            action.setChecked(self._settings.disk_bookmark_sort == value)
            action.triggered.connect(
                lambda _checked=False, mode=value: self._set_bookmark_sort(
                    mode
                )
            )
        menu.addMenu(sort_menu)
        clear = menu.addAction("Удалить все закладки")
        clear.setEnabled(bool(tracks_set or albums_set or artists_set))
        clear.triggered.connect(
            lambda _checked=False: self._clear_bookmarks()
        )
        menu.addSeparator()
        shuffle = menu.addAction("Перемешать всё в орбите")
        shuffle.setEnabled(bool(self._tracks))
        shuffle.triggered.connect(
            lambda _checked=False: self.shuffleOrbitRequested.emit()
        )
        menu.exec(
            self.view_button.mapToGlobal(
                QPoint(0, self.view_button.height() + 4)
            )
        )

    def _menu_counts(self) -> tuple[int, int, int]:
        albums = len(
            {
                _album_key(track)
                for track in self._tracks
            }
        )
        artists = len(
            {
                track.artists[0].name.casefold()
                for track in self._tracks
                if track.artists
            }
        )
        folders = len(
            {
                track.folder
                for track in self._tracks
            }
        )
        return albums, artists, folders

    # -------------------------------------------------------------- bookmarks

    def _toggle_group_tiles(self, checked: bool) -> None:
        self._freeze_view_build()
        self._settings.disk_tiles_in_groups = bool(checked)
        self._render()
        self._schedule_center_current(animated=False)

    def _toggle_animated_covers(self, checked: bool) -> None:
        checked = bool(checked)
        if checked == self._animated_covers:
            return
        self._settings.disk_animated_covers = checked
        self.set_animated_covers(checked)
        for page in self._grid_pages():
            page.grid.update()
            if page.grid.scroll is not None:
                page.grid.scroll.viewport().update()
        self.update()

    def set_bookmarks_only(
        self, only: bool, *, reset_to_root: bool = False
    ) -> None:
        only = bool(only)
        changed = only != self._settings.disk_bookmarks_only
        self._settings.disk_bookmarks_only = only
        if reset_to_root:
            # «Закладки» всегда открывают свой корень, а не текущую
            # папку или альбом. Строку поиска не сбрасываем: текст
            # очищается только крестиком.
            self._flush_pending_search()
            self._nav_stack.clear()
            self._save_nav_state()
        if not changed and not reset_to_root:
            return
        self._build_token += 1
        self.busy.stop()
        self._built_views.clear()
        for page in self._grid_pages():
            page.grid.set_entries([])
        self._render()
        # После смены фильтра или удаления закладок плавно
        # возвращаемся к играющей плитке.
        self._focus_playing_track(animated=True)

    def _toggle_bookmarks_filter(self, checked: bool) -> None:
        self.set_bookmarks_only(checked, reset_to_root=bool(checked))

    def _on_list_bookmark(
        self, track: DiskTrack, checked: bool
    ) -> None:
        entry = self._track_entry(track)
        entry.bookmarked = bool(checked)
        self._apply_bookmark(entry, bool(checked))

    def _on_grid_bookmark(
        self, entry: DiskEntry, checked: bool
    ) -> None:
        self._apply_bookmark(entry, bool(checked))

    def _apply_bookmark(
        self, entry: DiskEntry, checked: bool
    ) -> None:
        if not checked and self._defer_bookmark_removal:
            # Сразу показываем снятую закладку, а из настроек убираем
            # только по таймеру в MainPage.
            self.defer_bookmark_key(entry.kind, entry.key)
            self.bookmarkRemovalRequested.emit(entry)
            return
        data = self._settings.disk_bookmarks
        tracks = set(data["tracks"])
        albums = set(data["albums"])
        artists = set(data["artists"])
        pending = self._pending_bookmark_set(entry.kind)
        key = entry.key
        pending.discard(key)
        if entry.kind == "track":
            if checked:
                tracks.add(key)
            else:
                tracks.discard(key)
        elif entry.kind == "artist":
            if checked:
                artists.add(key)
            else:
                artists.discard(key)
        else:
            # Папка, альбом и «Треки в этой папке» — самостоятельные
            # закладки: вложенные треки не затрагиваем.
            if checked:
                albums.add(key)
            else:
                albums.discard(key)
        self._settings.disk_bookmarks = {
            "tracks": sorted(tracks),
            "albums": sorted(albums),
            "artists": sorted(artists),
        }
        self.bookmarkChanged.emit(
            "Добавлено в закладки"
            if checked
            else "Удалено из закладок"
        )
        self.bookmarkToggled.emit(entry, bool(checked))
        self._refresh_after_bookmark_change()

    def refresh_bookmarks(self) -> None:
        """Обновляет отметки после синхронизации с «Звёздами»."""
        if self._search_query:
            self._render()
            return
        if self._settings.disk_bookmarks_only and not self._nav_stack:
            self._render_bookmarks_root()
            return
        self._refresh_bookmarks_ui()

    def _entry_bookmarked(
        self,
        entry: DiskEntry,
        tracks_set: set[str],
        albums_set: set[str],
        artists_set: set[str],
    ) -> bool:
        if entry.kind == "track" and entry.track is not None:
            track_id = int(entry.track.id)
            key = self._track_key_by_id.get(track_id)
            if key is None:
                key = _track_key(entry.track)
            return key in tracks_set
        if entry.kind == "album" and entry.group is not None:
            if entry.group.key in albums_set:
                return True
            for track in entry.group.tracks:
                track_id = int(track.id)
                key = self._track_key_by_id.get(track_id)
                if key is None:
                    key = _track_key(track)
                if key in tracks_set:
                    return True
            return False
        if entry.kind == "artist" and entry.group is not None:
            if entry.group.key in artists_set:
                return True
            for track in entry.group.tracks:
                track_id = int(track.id)
                key = self._track_key_by_id.get(track_id)
                if key is None:
                    key = _track_key(track)
                if key in tracks_set:
                    return True
                album_key = self._album_key_by_id.get(track_id)
                if album_key is None:
                    album_key = _album_key(track)
                if album_key in albums_set:
                    return True
            return False
        if entry.kind in {"folder", "folder_tracks"}:
            return entry.key in albums_set
        return False

    def _sync_grid_page_bookmarks(
        self,
        page: DiskViewPage,
        bookmark_sets: tuple[set[str], set[str], set[str]] | None = None,
    ) -> None:
        entries = page.grid.entries
        if not entries:
            return
        tracks_set, albums_set, artists_set = (
            bookmark_sets
            if bookmark_sets is not None
            else self._bookmark_icon_sets()
        )
        flags = [
            self._entry_bookmarked(
                entry, tracks_set, albums_set, artists_set
            )
            for entry in entries
        ]
        page.grid.sync_bookmarks(flags)

    def _refresh_bookmarks_ui(self) -> None:
        tracks_set, albums_set, artists_set = self._bookmark_icon_sets()
        signature = (
            frozenset(tracks_set),
            frozenset(albums_set),
            frozenset(artists_set),
        )
        if signature == self._bookmark_ui_signature:
            return
        self._bookmark_ui_signature = signature
        if self._track_ids_by_key:
            track_ids: set[int] = set()
            for key in tracks_set:
                ids = self._track_ids_by_key.get(key)
                if ids:
                    track_ids.update(ids)
        else:
            track_ids = {
                int(track.id)
                for track in self._tracks
                if _track_key(track) in tracks_set
            }
        self.list_widget.set_bookmarked_ids(track_ids)
        # Синхронизируем только видимую страницу. Скрытые (закэшированные)
        # страницы помечаем и обновляем при показе, чтобы клик по закладке
        # не перебирал тысячи плиток и не подвешивал анимацию диска.
        active = (
            self.content_stack.currentWidget()
            if self.stack.currentWidget() is self.content_page
            else None
        )
        bookmark_sets = (tracks_set, albums_set, artists_set)
        for page in self._grid_pages():
            if page is active:
                self._sync_grid_page_bookmarks(page, bookmark_sets)
                self._dirty_bookmark_pages.discard(id(page))
            elif page.grid.count():
                self._dirty_bookmark_pages.add(id(page))
        for view in (self.bookmarks_view, self.search_view):
            if not view.isVisible():
                continue
            flags = [
                self._entry_bookmarked(
                    entry, tracks_set, albums_set, artists_set
                )
                for entry in view.entries
            ]
            view.sync_bookmarks(flags)

    def _clear_bookmarks(self) -> None:
        data = self._settings.disk_bookmarks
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
        self._settings.disk_bookmarks = empty_string_bookmarks()
        self.bookmarksCleared.emit()
        self._built_views.clear()
        for page in self._grid_pages():
            page.grid.set_entries([])
        self._render()
        self.bookmarkChanged.emit("Закладки очищены")

    # --------------------------------------------------------------- reset

    def _reset_library_state(self) -> None:
        self._build_token += 1
        self._release_view_freeze()
        self._pending_focus_id = None
        self._pending_focus_animated = False
        self._focus_apply_timer.stop()
        self._nav_restored = False
        self.busy.stop()
        self._nav_stack.clear()
        self._built_views.clear()
        self._groups_cache.clear()
        self._all_groups_cache.clear()
        self._folder_index.clear()
        self._direct_index.clear()
        self._children_index.clear()
        self._track_key_by_id.clear()
        self._album_key_by_id.clear()
        self._track_ids_by_key.clear()
        self._track_path_variants.clear()
        self._folder_path_variants.clear()
        self._dirty_bookmark_pages.clear()
        self._bookmark_ui_signature = None
        self._folder_cover_urls.clear()
        self.list_widget.set_tracks([], lambda _track_id: False)
        for page in self._grid_pages():
            page.grid.set_entries([])

    # --------------------------------------------------------------- events

    def resizeEvent(self, event) -> None:  # noqa: N802, ANN001
        super().resizeEvent(event)
        if self.busy.isVisible():
            self.busy.setGeometry(self.rect())
        if (
            self._view_freeze is not None
            and self._view_freeze.isVisible()
        ):
            self._view_freeze.setGeometry(self.content_page.rect())
            self._view_freeze.raise_()
        self._place_top_buttons()
        if self.has_pending_focus():
            self._schedule_pending_focus_apply(0)

    def showEvent(self, event) -> None:  # noqa: N802, ANN001
        super().showEvent(event)
        self._place_top_buttons()
        self._top_timer.start()
        if self.has_pending_focus():
            self._schedule_pending_focus_apply(0)
