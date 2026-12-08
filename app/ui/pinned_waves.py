"""Закреплённые орбиты: колонка круглых обложек слева."""

from __future__ import annotations

from PySide6.QtCore import QPoint, QPointF, QRectF, Qt, Signal
from PySide6.QtGui import (
    QColor,
    QLinearGradient,
    QPainter,
    QPainterPath,
    QPen,
    QPixmap,
    QPolygonF,
)
from PySide6.QtWidgets import QAbstractButton, QWidget

from app.covers import CoverLoader
from app.ui.theme import is_light
from app.ui.widgets import RoundedScrollBar

BEAD_SIZE = 44
BEAD_GAP = 10
SCROLL_WIDTH = 11
SCROLL_GAP = 6
SCROLL_HANDLE_WIDTH = 3
BEAD_STEP = BEAD_SIZE + BEAD_GAP
COVER_SIZE = "200x200"


class WaveScrollBar(RoundedScrollBar):
    """Тонкий ползунок как у таймера: узкий и с тем же отступом."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setFixedWidth(SCROLL_WIDTH)
        self.setStyleSheet(
            "QScrollBar:vertical { width: 11px; background: transparent;"
            " border: none; }"
        )
        self.setAttribute(Qt.WidgetAttribute.WA_Hover, True)

    def paintEvent(self, event) -> None:  # noqa: N802, ANN001
        span = self.maximum() - self.minimum()
        if span <= 0:
            return
        light = is_light()
        if self.isSliderDown():
            color = QColor("#AEAEBA") if light else QColor("#414150")
        elif self.underMouse():
            color = QColor("#BEBEC8") if light else QColor("#353541")
        else:
            color = QColor("#C6C6D0") if light else QColor("#2E2E38")
        page = max(1, self.pageStep())
        height = max(44, int(self.height() * page / (span + page)))
        position = int(
            (self.height() - height)
            * (self.value() - self.minimum())
            / span
        )
        x = 1
        rect = QRectF(x, position + 1, SCROLL_HANDLE_WIDTH, height - 2)
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(color)
        radius = SCROLL_HANDLE_WIDTH / 2.0
        painter.drawRoundedRect(rect, radius, radius)
        painter.end()


class WaveBead(QAbstractButton):
    """Круглая обложка закреплённой орбиты с play/pause при наведении."""

    removeRequested = Signal(QPoint)
    hovered = Signal()

    def __init__(
        self,
        loader: CoverLoader,
        seed_id: int,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.seed_id = int(seed_id)
        self._loader = loader
        self._cover_key = ""
        self._cover = QPixmap()
        self._active = False
        self._playing = False
        self.setFixedSize(BEAD_SIZE, BEAD_SIZE)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setAttribute(Qt.WidgetAttribute.WA_Hover, True)
        self.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.customContextMenuRequested.connect(self.removeRequested.emit)
        loader.ready.connect(self._on_ready)

    def set_cover(self, url: str) -> None:
        key = CoverLoader.key_for(url, COVER_SIZE) if url else ""
        if key == self._cover_key:
            return
        self._cover_key = key
        self._cover = QPixmap()
        self.update()
        if url:
            self._loader.request(url, COVER_SIZE)

    def set_state(self, active: bool, playing: bool) -> None:
        if self._active == active and self._playing == playing:
            return
        self._active = active
        self._playing = playing
        self.update()

    def _on_ready(self, key: str, pixmap: QPixmap) -> None:
        if key != self._cover_key:
            return
        self._cover = pixmap
        self.update()

    def enterEvent(self, event) -> None:  # noqa: N802, ANN001
        self.update()
        self.hovered.emit()
        super().enterEvent(event)

    def leaveEvent(self, event) -> None:  # noqa: N802, ANN001
        self.update()
        super().leaveEvent(event)

    def wheelEvent(self, event) -> None:  # noqa: N802, ANN001
        parent = self.parentWidget()
        scroll_by = getattr(parent, "scroll_by", None)
        if scroll_by is not None:
            scroll_by(event.angleDelta().y())
            event.accept()
            return
        super().wheelEvent(event)

    def paintEvent(self, event) -> None:  # noqa: N802, ANN001
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
        light = is_light()
        side = min(self.width(), self.height())
        rect = QRectF(0.5, 0.5, side - 1.0, side - 1.0)
        path = QPainterPath()
        path.addEllipse(rect)

        if not self._cover.isNull():
            scaled = self._cover.scaled(
                side,
                side,
                Qt.AspectRatioMode.KeepAspectRatioByExpanding,
                Qt.TransformationMode.SmoothTransformation,
            )
            x = max(0, (scaled.width() - side) // 2)
            y = max(0, (scaled.height() - side) // 2)
            painter.save()
            painter.setClipPath(path)
            painter.drawPixmap(0, 0, scaled, x, y, side, side)
            painter.restore()
        else:
            gradient = QLinearGradient(0, 0, side, side)
            if light:
                gradient.setColorAt(0.0, QColor("#EDEDF3"))
                gradient.setColorAt(1.0, QColor("#D8D8E1"))
            else:
                gradient.setColorAt(0.0, QColor("#2C2C36"))
                gradient.setColorAt(1.0, QColor("#16161D"))
            painter.fillPath(path, gradient)
            painter.setPen(
                QColor("#9A9AA4") if light else QColor("#4A4A56")
            )
            painter.drawText(
                rect, Qt.AlignmentFlag.AlignCenter, "♪"
            )

        if self._active:
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.setPen(QPen(QColor("#FFDB4D"), 2))
            painter.drawEllipse(rect.adjusted(1, 1, -1, -1))
        else:
            border = (
                QColor(0, 0, 0, 30) if light else QColor(255, 255, 255, 30)
            )
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.setPen(QPen(border, 1))
            painter.drawEllipse(rect)

        show_glyph = self.underMouse() or (self._active and self._playing)
        if show_glyph:
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(0, 0, 0, 145))
            painter.drawEllipse(rect.adjusted(2, 2, -2, -2))
            painter.setBrush(QColor("#FFFFFF"))
            cx = side / 2
            cy = side / 2
            if self._playing:
                painter.drawRoundedRect(
                    QRectF(cx - 7, cy - 7, 5, 14), 2, 2
                )
                painter.drawRoundedRect(
                    QRectF(cx + 2, cy - 7, 5, 14), 2, 2
                )
            else:
                painter.drawPolygon(
                    QPolygonF(
                        [
                            QPointF(cx - 5, cy - 8),
                            QPointF(cx + 8, cy),
                            QPointF(cx - 5, cy + 8),
                        ]
                    )
                )
        painter.end()


class PinnedWaves(QWidget):
    """Вертикальная колонка закреплённых орбит с прокруткой."""

    activateRequested = Signal(int)
    removeRequested = Signal(int, QPoint)
    hovered = Signal(int, str, QPoint)
    hoverLeft = Signal()

    def __init__(
        self, loader: CoverLoader, parent: QWidget | None = None
    ) -> None:
        super().__init__(parent)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setFixedWidth(SCROLL_WIDTH + SCROLL_GAP + BEAD_SIZE)
        self._loader = loader
        self._pins: list[dict] = []
        self._beads: dict[int, WaveBead] = {}
        self._active_id = 0
        self._playing = False
        self._hovered = False
        self._scroll = WaveScrollBar(self)
        self._scroll.setSingleStep(BEAD_STEP)
        self._scroll.setCursor(Qt.CursorShape.ArrowCursor)
        self._scroll.valueChanged.connect(self._layout_beads)
        self._scroll.hide()
        self.hide()

    # ------------------------------------------------------------------ API

    @property
    def count(self) -> int:
        return len(self._pins)

    def set_pins(
        self, pins: list[dict], focus_id: int = 0
    ) -> None:
        ordered: list[dict] = []
        seen: set[int] = set()
        for raw in pins:
            try:
                seed_id = int(raw.get("id") or 0)
            except (TypeError, ValueError, AttributeError):
                continue
            if seed_id <= 0 or seed_id in seen:
                continue
            seen.add(seed_id)
            ordered.append(
                {
                    "id": seed_id,
                    "title": str(raw.get("title") or ""),
                    "artist": str(raw.get("artist") or ""),
                    "cover": str(raw.get("cover") or ""),
                }
            )
        for seed_id in list(self._beads):
            if seed_id not in seen:
                bead = self._beads.pop(seed_id)
                bead.hide()
                bead.deleteLater()
        for pin in ordered:
            seed_id = pin["id"]
            bead = self._beads.get(seed_id)
            if bead is None:
                bead = WaveBead(self._loader, seed_id, self)
                bead.clicked.connect(
                    lambda _checked=False, sid=seed_id: (
                        self.activateRequested.emit(sid)
                    )
                )
                bead.hovered.connect(
                    lambda sid=seed_id: self._emit_hover(sid)
                )
                bead.removeRequested.connect(
                    lambda pos, sid=seed_id: self._emit_remove(sid, pos)
                )
                self._beads[seed_id] = bead
            bead.set_cover(pin["cover"])
            bead.show()
        self._pins = ordered
        self._active_id = int(self._active_id or 0)
        self._layout_beads()
        self.setVisible(bool(ordered))
        if not ordered:
            self._scroll.hide()
            return
        self._apply_states()
        if focus_id:
            self.ensure_visible(int(focus_id))
        elif self._scroll.maximum() > 0:
            self._scroll.blockSignals(True)
            self._scroll.setValue(self._scroll.maximum() // 2)
            self._scroll.blockSignals(False)
            self._layout_beads()
        self._update_scroll_visibility()

    def set_state(self, active_id: int, playing: bool) -> None:
        active = max(0, int(active_id or 0))
        changed = active != self._active_id
        self._active_id = active
        self._playing = bool(playing)
        self._apply_states()
        if changed and active in self._beads:
            self.ensure_visible(active)

    def after_layout(self, focus_id: int = 0) -> None:
        if self._scroll.maximum() <= 0:
            return
        if focus_id:
            self.ensure_visible(int(focus_id))
        else:
            self._scroll.setValue(self._scroll.maximum() // 2)

    def ensure_visible(self, seed_id: int) -> None:
        ids = [pin["id"] for pin in self._pins]
        try:
            index = ids.index(int(seed_id))
        except ValueError:
            return
        if self._scroll.maximum() <= 0:
            return
        top = index * BEAD_STEP
        bottom = top + BEAD_SIZE
        value = self._scroll.value()
        if top < value:
            self._scroll.setValue(top)
        elif bottom > value + self.height():
            self._scroll.setValue(bottom - self.height())

    # ------------------------------------------------------------- internal

    def _apply_states(self) -> None:
        for seed_id, bead in self._beads.items():
            active = seed_id == self._active_id
            bead.set_state(active, active and self._playing)

    def _emit_hover(self, seed_id: int) -> None:
        pin = next(
            (item for item in self._pins if item["id"] == seed_id), None
        )
        bead = self._beads.get(seed_id)
        if pin is None or bead is None:
            return
        title = pin["title"] or "Орбита"
        self.hovered.emit(
            seed_id,
            title,
            bead.mapToGlobal(QPoint(bead.width(), bead.height() // 2)),
        )

    def _emit_remove(self, seed_id: int, pos: QPoint) -> None:
        bead = self._beads.get(seed_id)
        if bead is None:
            return
        self.removeRequested.emit(seed_id, bead.mapToGlobal(pos))

    def _layout_beads(self) -> None:
        if not hasattr(self, "_scroll"):
            return
        count = len(self._pins)
        avail = max(1, self.height())
        total = (
            count * BEAD_SIZE + max(0, count - 1) * BEAD_GAP
            if count
            else 0
        )
        maximum = max(0, total - avail)
        self._scroll.blockSignals(True)
        self._scroll.setRange(0, maximum)
        self._scroll.setPageStep(avail)
        self._scroll.setSingleStep(BEAD_STEP)
        if maximum <= 0:
            self._scroll.setValue(0)
        else:
            self._scroll.setValue(min(self._scroll.value(), maximum))
        self._scroll.blockSignals(False)
        self._scroll.setGeometry(0, 0, SCROLL_WIDTH, avail)
        x = self.width() - BEAD_SIZE
        if total <= avail:
            top = (avail - total) // 2
        else:
            top = -self._scroll.value()
        for index, pin in enumerate(self._pins):
            bead = self._beads.get(pin["id"])
            if bead is None:
                continue
            bead.move(x, top + index * BEAD_STEP)
        self._update_scroll_visibility()

    def _update_scroll_visibility(self) -> None:
        visible = (
            self.isVisible()
            and self._scroll.maximum() > 0
            and self._hovered
        )
        if self._scroll.isVisible() != visible:
            self._scroll.setVisible(visible)
        if visible:
            self._scroll.raise_()

    def wheelEvent(self, event) -> None:  # noqa: N802, ANN001
        self.scroll_by(event.angleDelta().y())
        event.accept()

    def scroll_by(self, delta: int) -> None:
        if self._scroll.maximum() <= 0:
            return
        steps = delta / 120.0
        self._scroll.setValue(
            self._scroll.value() - int(round(steps * BEAD_STEP))
        )

    def enterEvent(self, event) -> None:  # noqa: N802, ANN001
        self._hovered = True
        self._update_scroll_visibility()
        super().enterEvent(event)

    def leaveEvent(self, event) -> None:  # noqa: N802, ANN001
        self._hovered = False
        self._scroll.hide()
        self.hoverLeft.emit()
        super().leaveEvent(event)

    def resizeEvent(self, event) -> None:  # noqa: N802, ANN001
        super().resizeEvent(event)
        self._layout_beads()
        self._update_scroll_visibility()
