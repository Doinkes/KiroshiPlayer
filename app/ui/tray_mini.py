"""Мини-плеер, который появляется над иконкой в трее."""

from __future__ import annotations

from PySide6.QtCore import QRectF, Qt, Signal
from PySide6.QtGui import QColor, QPainter
from PySide6.QtWidgets import QHBoxLayout, QLabel, QVBoxLayout, QWidget

from app.covers import CoverLoader, CoverView
from app.ui.theme import is_light
from app.ui.widgets import RoundButton


class TrayMiniPlayer(QWidget):
    """Компактная панель с предыдущим, play/pause и следующим треком."""

    prevRequested = Signal()
    playRequested = Signal()
    nextRequested = Signal()
    hovered = Signal()
    left = Signal()

    WIDTH = 300
    HEIGHT = 78

    def __init__(self, loader: CoverLoader) -> None:
        super().__init__()
        self.setWindowFlags(
            Qt.WindowType.Tool
            | Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.WindowDoesNotAcceptFocus
        )
        self.setAttribute(
            Qt.WidgetAttribute.WA_TranslucentBackground, True
        )
        self.setAttribute(
            Qt.WidgetAttribute.WA_ShowWithoutActivating, True
        )
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setFixedSize(self.WIDTH, self.HEIGHT)
        self._title = ""
        self._artist = ""
        self._cover_url = ""
        self._cover_size = "200x200"
        self._playing = False
        self._animated = False

        layout = QHBoxLayout(self)
        layout.setContentsMargins(12, 8, 8, 8)
        layout.setSpacing(6)

        self.cover = CoverView(loader, 46, 10, self)
        self.cover.setAttribute(
            Qt.WidgetAttribute.WA_TransparentForMouseEvents, True
        )
        layout.addWidget(self.cover, 0, Qt.AlignmentFlag.AlignVCenter)

        text = QVBoxLayout()
        text.setContentsMargins(0, 0, 0, 0)
        text.setSpacing(2)
        self.title = QLabel("", self)
        self.title.setObjectName("trayMiniTitle")
        self.title.setFixedWidth(132)
        self.artist = QLabel("", self)
        self.artist.setObjectName("trayMiniArtist")
        self.artist.setFixedWidth(132)
        self.artist.setStyleSheet("background: transparent;")
        text.addStretch(1)
        text.addWidget(self.title)
        text.addWidget(self.artist)
        text.addSpacing(1)
        text.addStretch(1)
        layout.addLayout(text, 1)

        buttons = QHBoxLayout()
        buttons.setContentsMargins(0, 0, 0, 0)
        buttons.setSpacing(0)
        self.prev_button = RoundButton(
            "prev", 28, "", style="bare", parent=self
        )
        self.play_button = RoundButton(
            "play", 34, "", style="bare", parent=self
        )
        self.next_button = RoundButton(
            "next", 28, "", style="bare", parent=self
        )
        self.prev_button.clicked.connect(self.prevRequested.emit)
        self.play_button.clicked.connect(self.playRequested.emit)
        self.next_button.clicked.connect(self.nextRequested.emit)
        buttons.addWidget(
            self.prev_button, 0, Qt.AlignmentFlag.AlignVCenter
        )
        buttons.addWidget(
            self.play_button, 0, Qt.AlignmentFlag.AlignVCenter
        )
        buttons.addWidget(
            self.next_button, 0, Qt.AlignmentFlag.AlignVCenter
        )
        layout.addLayout(buttons)
        self.refresh_theme()

    def refresh_theme(self) -> None:
        light = is_light()
        title_color = "#17171C" if light else "#F2F2F2"
        artist_color = "#5A5A64" if light else "#9A9A9A"
        self.title.setStyleSheet(
            "background: transparent; color: "
            f"{title_color}; font-size: 13px; font-weight: 600;"
        )
        self.artist.setStyleSheet(
            "background: transparent; color: "
            f"{artist_color}; font-size: 11.5px;"
        )
        self._apply_text()
        self.update()

    def cover_request_size(self) -> str:
        """Размер обложки под мини-плеер из допустимых размеров сервера."""
        ratio = max(1.0, float(self.devicePixelRatioF() or 1.0))
        side = max(24, int(round(self.cover.width() * ratio)))
        for bucket in (100, 200, 300, 400, 600):
            if side <= bucket:
                return f"{bucket}x{bucket}"
        return f"{side}x{side}"

    def set_track(
        self,
        title: str,
        artist: str,
        cover_url: str = "",
        cover_size: str = "200x200",
    ) -> None:
        new_title = title or "Ничего не играет"
        new_artist = artist or ""
        new_url = cover_url or ""
        new_size = cover_size or "200x200"
        changed = (
            new_title != self._title
            or new_artist != self._artist
            or new_size != self._cover_size
        )
        self._title = new_title
        self._artist = new_artist
        if new_url != self._cover_url or changed:
            self._cover_url = new_url
            self._cover_size = new_size
            self.cover.set_url(new_url, new_size)
            self.cover.reset_spin_angle()
        self._apply_text()

    def set_playing(self, playing: bool) -> None:
        self._playing = bool(playing)
        self.play_button.set_mode("pause" if playing else "play")
        self._sync_cover_spin()
        self.refresh_theme()

    def set_animated(self, animated: bool) -> None:
        animated = bool(animated)
        if animated != self._animated:
            self._animated = animated
        self.cover.set_animated_mode("disc" if animated else None)
        self._sync_cover_spin()

    def _sync_cover_spin(self) -> None:
        self.cover.set_spinning(self._animated and self._playing)

    def _apply_text(self) -> None:
        width = self.title.width()
        self.title.setText(
            self.title.fontMetrics().elidedText(
                self._title,
                Qt.TextElideMode.ElideRight,
                max(20, width),
            )
        )
        self.artist.setText(
            self.artist.fontMetrics().elidedText(
                self._artist,
                Qt.TextElideMode.ElideRight,
                max(20, width),
            )
        )
        self.artist.setVisible(bool(self._artist))
        self.setToolTip(
            f"{self._title}\n{self._artist}".strip()
        )

    def paintEvent(self, event) -> None:  # noqa: N802, ANN001
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        light = is_light()
        background = (
            QColor("#FFFFFF") if light else QColor("#1A1A1A")
        )
        border = QColor("#DCDCE4") if light else QColor("#343434")
        rect = QRectF(0.5, 0.5, self.width() - 1.0, self.height() - 1.0)
        painter.setPen(border)
        painter.setBrush(background)
        painter.drawRoundedRect(rect, 16.0, 16.0)
        painter.end()

    def enterEvent(self, event) -> None:  # noqa: N802, ANN001
        super().enterEvent(event)
        self.hovered.emit()

    def leaveEvent(self, event) -> None:  # noqa: N802, ANN001
        super().leaveEvent(event)
        self.left.emit()
