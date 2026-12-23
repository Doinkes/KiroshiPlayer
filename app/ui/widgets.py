"""Небольшие виджеты интерфейса: строки треков, кнопки, тосты."""

from __future__ import annotations

import math
import time
from collections.abc import Callable, Iterable
from urllib.parse import urlparse

from PySide6.QtCore import (
    QAbstractAnimation,
    QEasingCurve,
    QEvent,
    QObject,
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
    QIcon,
    QMouseEvent,
    QPainter,
    QPainterPath,
    QPalette,
    QPen,
    QPixmap,
    QPolygonF,
)
from PySide6.QtWidgets import (
    QAbstractButton,
    QAbstractScrollArea,
    QApplication,
    QDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLayout,
    QLayoutItem,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMenu,
    QPushButton,
    QScrollArea,
    QScrollBar,
    QSlider,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from app.animation_rate import FrameAnimation
from app.covers import CoverLoader, CoverView
from app.generated_covers import missing_track_cover_url
from app.service import Track, format_duration, track_meta, track_title
from app.ui.theme import is_light, restyle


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

    def changeEvent(self, event) -> None:  # noqa: N802, ANN001
        super().changeEvent(event)
        if event.type() in (
            QEvent.Type.FontChange,
            QEvent.Type.StyleChange,
            QEvent.Type.Polish,
        ):
            self._apply_elide()


def confirm_action(
    parent: QWidget | None,
    title: str,
    hint: str,
    confirm_text: str = "Да",
    cancel_text: str = "Нет",
    *,
    danger: bool = True,
) -> bool:
    """Компактное подтверждение в стиле удаления личных данных."""
    dialog = QDialog(parent)
    dialog.setObjectName("confirmDialog")
    dialog.setWindowTitle("Подтверждение")
    dialog.setModal(True)
    dialog.setFixedWidth(340)
    layout = QVBoxLayout(dialog)
    layout.setContentsMargins(22, 16, 22, 14)
    layout.setSpacing(6)
    title_label = QLabel(title, dialog)
    title_label.setObjectName("dialogTitle")
    title_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
    title_label.setWordWrap(True)
    title_label.setStyleSheet("font-size: 16px; font-weight: 700;")
    hint_label = QLabel(hint, dialog)
    hint_label.setObjectName("dialogHint")
    hint_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
    hint_label.setWordWrap(True)
    hint_label.setStyleSheet("font-size: 12px;")
    layout.addWidget(title_label)
    layout.addWidget(hint_label)
    layout.addSpacing(16)
    buttons = QHBoxLayout()
    buttons.setSpacing(10)
    buttons.addStretch(1)
    cancel = QPushButton(cancel_text, dialog)
    cancel.setObjectName("ghostButton")
    cancel.setCursor(Qt.CursorShape.PointingHandCursor)
    cancel.setMinimumHeight(36)
    cancel.setMinimumWidth(96)
    cancel.clicked.connect(dialog.reject)
    confirm = QPushButton(confirm_text, dialog)
    confirm.setCursor(Qt.CursorShape.PointingHandCursor)
    confirm.setMinimumHeight(36)
    confirm.setMinimumWidth(96)
    confirm.setDefault(True)
    if danger:
        confirm.setStyleSheet(
            "QPushButton {"
            " background: #E5484D; color: #FFFFFF; border: none;"
            " border-radius: 10px; padding: 8px 18px;"
            " font-size: 13px; font-weight: 700;"
            "}"
            "QPushButton:hover { background: #F05A5F; }"
            "QPushButton:pressed { background: #CC3B40; }"
        )
    else:
        confirm.setObjectName("primaryButton")
    confirm.clicked.connect(dialog.accept)
    buttons.addWidget(cancel)
    buttons.addWidget(confirm)
    buttons.addStretch(1)
    layout.addLayout(buttons)
    return dialog.exec() == QDialog.DialogCode.Accepted


class SmoothWheelScroller(QObject):
    """Плавная прокрутка колесом для QAbstractScrollArea."""

    def __init__(self, area: QAbstractScrollArea, step: int = 68) -> None:
        super().__init__(area)
        self._area = area
        self._step = max(1, int(step))
        self._target = 0
        self._anim = FrameAnimation(self)
        self._anim.setEasingCurve(QEasingCurve.Type.Linear)
        self._anim_start = 0.0
        self._anim_target = 0.0
        self._fast_fraction = 0.0
        self._fast_norm = 0.0
        self._tail_norm = 0.0
        self._anim.valueChanged.connect(self._apply_value)
        self._anim.finished.connect(self._sync_target)
        for target in (area, area.viewport()):
            target.installEventFilter(self)

    def _scrollbar(self):
        try:
            return self._area.verticalScrollBar()
        except RuntimeError:
            return None

    def _sync_target(self) -> None:
        bar = self._scrollbar()
        if bar is not None:
            self._target = bar.value()

    def _apply_value(self, value) -> None:  # noqa: ANN001
        bar = self._scrollbar()
        if bar is None:
            return
        progress = max(0.0, min(1.0, float(value)))
        if self._fast_fraction > 0.0 and progress <= self._fast_fraction:
            eased = self._fast_norm * (progress / self._fast_fraction)
        else:
            span = 1.0 - self._fast_fraction
            tail_progress = (
                (progress - self._fast_fraction) / span if span > 0 else 1.0
            )
            eased = self._fast_norm + self._tail_norm * math.sin(
                tail_progress * math.pi / 2.0
            )
        position = self._anim_start + (
            self._anim_target - self._anim_start
        ) * eased
        bar.setValue(int(round(position)))

    def stop(self) -> None:
        self._anim.stop()
        self._sync_target()

    def eventFilter(self, obj, event) -> bool:  # noqa: N802, ANN001
        if event.type() != QEvent.Type.Wheel:
            return super().eventFilter(obj, event)
        if event.modifiers() & Qt.KeyboardModifier.ShiftModifier:
            return super().eventFilter(obj, event)
        delta = event.angleDelta().y()
        pixel = event.pixelDelta().y()
        if not delta and not pixel:
            return super().eventFilter(obj, event)
        bar = self._scrollbar()
        if bar is None or bar.maximum() <= bar.minimum():
            return super().eventFilter(obj, event)
        if self._anim.state() != QAbstractAnimation.State.Running:
            self._target = bar.value()
        if pixel:
            amount = int(pixel)
        else:
            amount = int(delta / 120.0 * self._step)
            if amount == 0:
                amount = self._step if delta < 0 else -self._step
        target = max(
            bar.minimum(),
            min(bar.maximum(), self._target - amount),
        )
        self._target = target
        distance = abs(target - bar.value())
        self._anim.stop()
        if distance <= 0:
            event.accept()
            return True
        # Последние ~35 px проходим в замедленном темпе, а основную
        # часть дистанции — быстро, чтобы прокрутка не тормозила.
        tail = min(35, distance)
        fast = distance - tail
        tail_ms = max(200, min(600, int(tail * 5.0)))
        fast_ms = (
            max(80, min(260, int(fast * 0.45))) if fast > 0 else 0
        )
        total_ms = max(1, fast_ms + tail_ms)
        self._anim_start = bar.value()
        self._anim_target = target
        self._fast_fraction = (
            fast_ms / total_ms if fast_ms > 0 else 0.0
        )
        self._fast_norm = fast / distance
        self._tail_norm = tail / distance
        self._anim.setDuration(total_ms)
        self._anim.setStartValue(0.0)
        self._anim.setEndValue(1.0)
        self._anim.start()
        event.accept()
        return True


def _valid_remote_cover(url: str) -> bool:
    if not url.startswith(("http://", "https://")):
        return False
    if len(url) <= len("https://"):
        return False
    try:
        host = urlparse(url).hostname or ""
    except ValueError:
        return False
    return bool(host) and "." in host


def cover_url(track: Track, size: str = "200x200") -> str:
    try:
        url = track.get_cover_url(size)
    except Exception:  # noqa: BLE001
        url = ""
    if isinstance(url, str):
        if url.startswith(("local-cover:", "generated-cover:")):
            return url
        raw_uri = getattr(track, "cover_uri", None)
        has_no_uri = isinstance(raw_uri, str) and not raw_uri.strip()
        if _valid_remote_cover(url) and not has_no_uri:
            return url
    try:
        return missing_track_cover_url(track)
    except Exception:  # noqa: BLE001
        return ""


class TitleTooltip(QObject):
    """Подсказка только над названием плитки; клик по тексту — по плитке."""

    def __init__(
        self,
        tile: QWidget,
        container: QWidget,
        label: QLabel,
        text: str,
        click: Callable[[], None],
    ) -> None:
        super().__init__(tile)
        self._click = click
        tile.setToolTip("")
        container.setAttribute(
            Qt.WidgetAttribute.WA_TransparentForMouseEvents, False
        )
        label.setAttribute(
            Qt.WidgetAttribute.WA_TransparentForMouseEvents, False
        )
        label.setToolTip(text or "")
        label.setCursor(Qt.CursorShape.PointingHandCursor)
        container.setCursor(Qt.CursorShape.PointingHandCursor)
        label.installEventFilter(self)
        container.installEventFilter(self)

    def eventFilter(self, watched, event) -> bool:  # noqa: N802, ANN001
        if (
            event.type() == QEvent.Type.MouseButtonPress
            and event.button() == Qt.MouseButton.LeftButton
        ):
            self._click()
            return True
        return False


def make_icon_button(
    glyph: str,
    tooltip: str = "",
    kind: str = "ghost",
    size: int = 30,
    parent: QWidget | None = None,
) -> QToolButton:
    button = QToolButton(parent)
    button.setObjectName("iconButton")
    button.setText(glyph)
    button.setToolTip(tooltip)
    button.setCursor(Qt.CursorShape.PointingHandCursor)
    button.setFixedSize(size, size)
    button.setProperty("kind", kind)
    font = QFont("Segoe UI Symbol")
    font.setPixelSize(15 if size <= 30 else 17)
    button.setFont(font)
    return button


class SeekSlider(QSlider):
    """Слайдер, который прыгает в точку клика и поддерживает перетаскивание.

    Рисуется вручную: ручка на крайних значениях наполовину свисает за
    торец дорожки, чтобы её скругление не выглядывало из-под ручки.
    """

    hoverValue = Signal(int)
    hoverLeft = Signal()

    GROOVE = 8.0
    HANDLE = 16.0

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(Qt.Orientation.Horizontal, parent)
        self._dragging = False
        self._markers: list[int] = []
        self.setMouseTracking(True)

    def set_markers(self, values) -> None:  # noqa: ANN001
        markers = sorted({int(value) for value in (values or [])})
        if markers == self._markers:
            return
        self._markers = markers
        self.update()

    def clear_markers(self) -> None:
        self.set_markers([])

    def _value_at(self, position: QPointF) -> int:
        half = self.HANDLE / 2
        span = self.maximum() - self.minimum()
        if span <= 0:
            return self.minimum()
        if self.orientation() == Qt.Orientation.Vertical:
            ratio = (position.y() - half) / max(
                1.0, self.height() - self.HANDLE
            )
            ratio = min(1.0, max(0.0, ratio))
            return int(round(self.maximum() - ratio * span))
        ratio = (position.x() - half) / max(
            1.0, self.width() - self.HANDLE
        )
        ratio = min(1.0, max(0.0, ratio))
        return int(round(self.minimum() + ratio * span))

    def paintEvent(self, event) -> None:  # noqa: N802, ANN001
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setPen(Qt.PenStyle.NoPen)
        light = is_light()
        unfilled = QColor("#B8B8C2") if light else QColor("#45454F")
        filled = QColor("#FFDB4D")
        knob = QColor("#E58A1F") if light else QColor("#FFFFFF")
        half = self.HANDLE / 2
        radius = self.GROOVE / 2
        span = self.maximum() - self.minimum()
        ratio = (
            (self.value() - self.minimum()) / span if span > 0 else 0.0
        )
        if self.orientation() == Qt.Orientation.Horizontal:
            center_y = self.height() / 2
            length = max(0.0, self.width() - self.HANDLE)
            pos = half + ratio * length
            painter.setBrush(unfilled)
            painter.drawRoundedRect(
                QRectF(half, center_y - radius, length, self.GROOVE),
                radius,
                radius,
            )
            if pos > half + 0.5:
                painter.setBrush(filled)
                painter.drawRoundedRect(
                    QRectF(half, center_y - radius, pos - half, self.GROOVE),
                    radius,
                    radius,
                )
            if self._markers:
                marker_color = (
                    QColor("#C98000") if light else QColor("#FFD84A")
                )
                played_marker_color = QColor("#2A2A2A")
                painter.save()
                painter.setRenderHint(
                    QPainter.RenderHint.Antialiasing, False
                )
                for marker in self._markers:
                    if marker <= self.minimum() or marker >= self.maximum():
                        continue
                    ratio_marker = (
                        (marker - self.minimum()) / span if span > 0 else 0.0
                    )
                    marker_x = round(half + ratio_marker * length)
                    painter.setBrush(
                        played_marker_color
                        if marker_x <= pos
                        else marker_color
                    )
                    painter.drawRect(
                        QRectF(
                            marker_x - 1.75,
                            center_y - 4.0,
                            3.5,
                            8.0,
                        )
                    )
                painter.restore()
            painter.setBrush(knob)
            painter.drawEllipse(QPointF(pos, center_y), half, half)
        else:
            center_x = self.width() / 2
            length = max(0.0, self.height() - self.HANDLE)
            pos = half + (1.0 - ratio) * length
            painter.setBrush(unfilled)
            painter.drawRoundedRect(
                QRectF(center_x - radius, half, self.GROOVE, length),
                radius,
                radius,
            )
            if pos < half + length - 0.5:
                painter.setBrush(filled)
                painter.drawRoundedRect(
                    QRectF(
                        center_x - radius,
                        pos,
                        self.GROOVE,
                        half + length - pos,
                    ),
                    radius,
                    radius,
                )
            painter.setBrush(knob)
            painter.drawEllipse(QPointF(center_x, pos), half, half)
        painter.end()

    def cancel_drag(self) -> None:
        """Отменяет перетаскивание без применения позиции к новому треку."""
        self._dragging = False

    def mousePressEvent(self, event: QMouseEvent) -> None:  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton and self.maximum() > self.minimum():
            self._dragging = True
            value = self._value_at(event.position())
            self.setValue(value)
            self.hoverValue.emit(value)
            self.sliderPressed.emit()
            event.accept()
            return
        super().mousePressEvent(event)
    def mouseMoveEvent(self, event: QMouseEvent) -> None:  # noqa: N802
        if self.maximum() > self.minimum():
            self.hoverValue.emit(self._value_at(event.position()))
        if self._dragging and not (
            event.buttons() & Qt.MouseButton.LeftButton
        ):
            self.cancel_drag()
        if self._dragging:
            self.setValue(self._value_at(event.position()))
            self.sliderMoved.emit(self.value())
            event.accept()
            return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:  # noqa: N802
        if self._dragging and event.button() == Qt.MouseButton.LeftButton:
            self._dragging = False
            self.sliderReleased.emit()
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def leaveEvent(self, event) -> None:  # noqa: N802, ANN001
        self.hoverLeft.emit()
        super().leaveEvent(event)

    def hideEvent(self, event) -> None:  # noqa: N802, ANN001
        self.cancel_drag()
        super().hideEvent(event)


class RoundButton(QToolButton):
    """Круглая кнопка с векторной иконкой — без шрифтов и эмодзи."""

    def __init__(
        self,
        mode: str = "play",
        size: int = 56,
        tooltip: str = "",
        style: str = "bare",
        active_color: str = "#FF4D6D",
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._mode = mode
        self._style = style
        self._active_color = QColor(active_color)
        self._active = False
        self._antialiased = True
        self._hover_suppressed = False
        self._busy = False
        self._busy_angle = 0.0
        self._busy_progress = 0.0
        self._caption = ""
        self._busy_timer = QTimer(self)
        self._busy_timer.setInterval(40)
        self._busy_timer.timeout.connect(self._advance_busy)
        self.setFixedSize(size, size)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setToolTip(tooltip)
        self.setAttribute(Qt.WidgetAttribute.WA_Hover, True)
        self.pressed.connect(self.update)
        self.released.connect(self.update)

    def set_mode(self, mode: str) -> None:
        if mode != self._mode:
            self._mode = mode
            self.update()

    def set_caption(self, text: str) -> None:
        """Подпись внутри иконки (например, текущая скорость «0.8x»)."""
        if text != self._caption:
            self._caption = text
            self.update()

    def caption(self) -> str:
        return self._caption

    def mode(self) -> str:
        return self._mode

    def set_active(self, active: bool) -> None:
        if active != self._active:
            self._active = active
            self.update()

    def set_active_color(self, color: str) -> None:
        value = QColor(color)
        if value != self._active_color:
            self._active_color = value
            self.update()

    def set_antialiased(self, enabled: bool) -> None:
        """Включает/выключает сглаживание при отрисовке кнопки."""
        enabled = bool(enabled)
        if enabled != self._antialiased:
            self._antialiased = enabled
            self.update()

    def set_hover_suppressed(self, suppressed: bool) -> None:
        if suppressed != self._hover_suppressed:
            self._hover_suppressed = suppressed
            self.update()

    def set_busy(self, busy: bool) -> None:
        if busy == self._busy:
            return
        self._busy = busy
        if busy:
            self._busy_timer.start()
        else:
            self._busy_timer.stop()
        self.update()

    def _advance_busy(self) -> None:
        self._busy_angle = (self._busy_angle + 1.6) % 360.0
        self.update()

    def set_busy_progress(self, value: float) -> None:
        value = max(0.0, min(100.0, float(value)))
        if abs(value - self._busy_progress) > 0.1:
            self._busy_progress = value
            self.update()

    def enterEvent(self, event) -> None:  # noqa: N802, ANN001
        super().enterEvent(event)
        self.update()

    def leaveEvent(self, event) -> None:  # noqa: N802, ANN001
        super().leaveEvent(event)
        self.update()

    def paintEvent(self, event) -> None:  # noqa: N802, ANN001
        painter = QPainter(self)
        painter.setRenderHint(
            QPainter.RenderHint.Antialiasing, self._antialiased
        )
        side = min(self.width(), self.height())
        rect = QRectF(0.8, 0.8, self.width() - 1.6, self.height() - 1.6)
        enabled = self.isEnabled()
        hover = self.underMouse() and enabled and not self._hover_suppressed
        down = self.isDown() and enabled
        outline = self._style == "outline"
        soft_outline = self._style == "outline_soft"
        flat_mode = self._mode in {
            "speed_down",
            "speed_up",
            "speed_reset",
            "timer",
            "repeat",
            "repeat_track",
            "repeat_folder",
            "shuffle",
        }

        if outline or soft_outline:
            light = is_light()
            background = QColor(255, 255, 255, 0)
            border = QColor("#6F6F79") if light else QColor("#8E8E98")
            icon = QColor("#24242A") if light else QColor("#DCDCE2")
            if not enabled:
                border = QColor("#B8B8C0") if light else QColor("#4A4A55")
                icon = QColor("#B8B8C0") if light else QColor("#5A5A66")
            elif hover or down:
                if soft_outline:
                    background = (
                        QColor("#D6D6E0" if down else "#E2E2EC")
                        if light
                        else QColor("#262633" if down else "#1F1F2A")
                    )
                    border = (
                        QColor("#6E6E7A") if light else QColor("#C6C6D0")
                    )
                    icon = (
                        QColor("#17171C") if light else QColor("#FFFFFF")
                    )
                else:
                    background = QColor("#F0CB3C" if down else "#FFDB4D")
                    border = QColor("#FFDB4D")
                    icon = QColor("#0A0A0D")
        elif self._style == "search_clear":
            border = None
            light = is_light()
            background = QColor(0, 0, 0, 0)
            icon = QColor("#6E6E78") if light else QColor("#C3C3CE")
            if not enabled:
                icon = QColor("#B8B8C0") if light else QColor("#4A4A55")
            elif hover or down:
                background = (
                    QColor("#E7E7EF")
                    if light
                    else QColor(255, 255, 255, 26)
                )
                icon = QColor("#17171C") if light else QColor("#FFFFFF")
        elif self._style == "cover_menu":
            border = None
            if not enabled:
                background = QColor(0, 0, 0, 70)
                icon = QColor("#B8B8C0")
            else:
                background = QColor(
                    0, 0, 0, 135 if (hover or down) else 100
                )
                icon = QColor("#FFFFFF")
        elif self._style == "overlay":
            border = None
            light = is_light()
            if not enabled:
                background = QColor(0, 0, 0, 90)
                icon = QColor("#9A9AA4")
            else:
                background = QColor(
                    0, 0, 0, 195 if (hover or down) else 150
                )
                icon = QColor("#FFFFFF")
        else:
            border = None
            background = QColor(0, 0, 0, 0)
            light = is_light()
            if not enabled:
                icon = QColor("#B4B4BC") if light else QColor("#4B4B55")
            elif (
                (hover or down)
                and not flat_mode
                and self._mode != "bookmark"
            ):
                background = QColor("#F0CB3C") if down else QColor("#FFDB4D")
                if self._active:
                    icon = QColor("#16161A") if light else QColor("#FFFFFF")
                else:
                    icon = QColor("#0A0A0D")
            else:
                if self._active and self._mode == "like":
                    icon = QColor("#121216") if light else QColor("#FFFFFF")
                elif self._active and self._mode == "bookmark":
                    icon = QColor("#4A4A55") if light else QColor("#C9C9D2")
                elif self._active and self._mode in {
                    "repeat",
                    "repeat_track",
                    "repeat_folder",
                    "shuffle",
                    "timer",
                }:
                    icon = QColor("#F0B400") if light else QColor("#FFDB4D")
                elif self._active:
                    icon = self._active_color
                else:
                    icon = QColor("#4A4A55") if light else QColor("#C9C9D2")

        painter.setBrush(background)
        if border is None:
            painter.setPen(Qt.PenStyle.NoPen)
        else:
            painter.setPen(QPen(border, 1.4))
        if not (outline and self._busy and not (hover or down)):
            painter.drawEllipse(rect)
        if outline and self._busy:
            self._paint_busy_ring(painter, border, side)

        painter.save()
        if self._mode in {"sun", "moon"}:
            box = side * 0.80
        elif flat_mode:
            box = side * 0.80
        elif self._style == "search_clear":
            box = side * 0.72
        else:
            box = side * (0.44 if outline else 0.52)
        painter.translate((self.width() - box) / 2, (self.height() - box) / 2)
        painter.scale(box / 24.0, box / 24.0)
        self._paint_icon(painter, icon)
        painter.restore()
        painter.end()

    def _paint_busy_ring(
        self, painter: QPainter, color: QColor, side: float
    ) -> None:
        import math

        count = 20
        step = 360.0 / count
        radius = side / 2 - 2.4
        center_x = self.width() / 2
        center_y = self.height() / 2
        filled_count = int(round(count * self._busy_progress / 100.0))
        light = is_light()
        painter.setPen(Qt.PenStyle.NoPen)
        for index in range(count):
            angle = self._busy_angle + 90.0 + index * step
            radians = math.radians(angle)
            if index < filled_count:
                dot = QColor("#16161A" if light else "#FFDB4D")
                dot.setAlpha(
                    int(60 + 195 * (index + 1) / max(1, filled_count))
                )
            else:
                dot = QColor(color)
                dot.setAlpha(60)
            painter.setBrush(dot)
            painter.drawEllipse(
                QPointF(
                    center_x + radius * math.cos(radians),
                    center_y + radius * math.sin(radians),
                ),
                1.9,
                1.9,
            )
        painter.setBrush(color)

    def _paint_repeat_loop(
        self, painter: QPainter, color: QColor
    ) -> None:
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.setPen(
            QPen(
                color,
                1.4,
                Qt.PenStyle.SolidLine,
                Qt.PenCapStyle.RoundCap,
                Qt.PenJoinStyle.RoundJoin,
            )
        )
        painter.drawArc(QRectF(4.0, 4.4, 16.0, 15.2), 30 * 16, 300 * 16)
        painter.setBrush(color)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.drawPolygon(
            QPolygonF(
                [
                    QPointF(20.4, 12.3),
                    QPointF(20.0, 16.4),
                    QPointF(16.9, 14.2),
                ]
            )
        )

    def _paint_icon(self, painter: QPainter, color: QColor) -> None:
        mode = self._mode
        painter.setBrush(color)
        painter.setPen(Qt.PenStyle.NoPen)

        if mode == "play":
            painter.drawPolygon(
                QPolygonF([QPointF(7, 4), QPointF(19, 12), QPointF(7, 20)])
            )
        elif mode == "pause":
            painter.drawRoundedRect(QRectF(6, 4, 4.5, 16), 1.6, 1.6)
            painter.drawRoundedRect(QRectF(13.5, 4, 4.5, 16), 1.6, 1.6)
        elif mode == "next":
            painter.drawPolygon(
                QPolygonF([QPointF(5, 4), QPointF(15, 12), QPointF(5, 20)])
            )
            painter.drawRoundedRect(QRectF(16.5, 4, 3, 16), 1.5, 1.5)
        elif mode == "prev":
            painter.drawPolygon(
                QPolygonF([QPointF(19, 4), QPointF(9, 12), QPointF(19, 20)])
            )
            painter.drawRoundedRect(QRectF(4.5, 4, 3, 16), 1.5, 1.5)
        elif mode == "back":
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.setPen(
                QPen(
                    color,
                    2.2,
                    Qt.PenStyle.SolidLine,
                    Qt.PenCapStyle.RoundCap,
                    Qt.PenJoinStyle.RoundJoin,
                )
            )
            painter.drawLine(QPointF(19.0, 12.0), QPointF(6.0, 12.0))
            painter.drawLine(QPointF(6.0, 12.0), QPointF(12.0, 6.0))
            painter.drawLine(QPointF(6.0, 12.0), QPointF(12.0, 18.0))
        elif mode == "close":
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.setPen(
                QPen(
                    color,
                    2.2,
                    Qt.PenStyle.SolidLine,
                    Qt.PenCapStyle.RoundCap,
                    Qt.PenJoinStyle.RoundJoin,
                )
            )
            painter.drawLine(QPointF(6.0, 6.0), QPointF(18.0, 18.0))
            painter.drawLine(QPointF(18.0, 6.0), QPointF(6.0, 18.0))
        elif mode == "like":
            path = self._heart_path()
            pen = QPen(
                color,
                2.2,
                Qt.PenStyle.SolidLine,
                Qt.PenCapStyle.RoundCap,
                Qt.PenJoinStyle.RoundJoin,
            )
            if self._active:
                # Заливка с той же обводкой: размер сердца не меняется.
                painter.setBrush(color)
                painter.setPen(pen)
                painter.drawPath(path)
            else:
                painter.setBrush(Qt.BrushStyle.NoBrush)
                painter.setPen(pen)
                painter.drawPath(path)
        elif mode == "dislike":
            path = self._heart_path()
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.setPen(
                QPen(
                    color,
                    2.0,
                    Qt.PenStyle.SolidLine,
                    Qt.PenCapStyle.RoundCap,
                    Qt.PenJoinStyle.RoundJoin,
                )
            )
            painter.drawPath(path)
            painter.drawLine(QPointF(5.2, 5.2), QPointF(18.8, 18.8))
        elif mode == "loading":
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.setPen(
                QPen(
                    color,
                    2.2,
                    Qt.PenStyle.SolidLine,
                    Qt.PenCapStyle.RoundCap,
                )
            )
            painter.drawArc(QRectF(5, 5, 14, 14), 30 * 16, 280 * 16)
        elif mode == "speaker":
            painter.setBrush(color)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.drawRoundedRect(QRectF(3.4, 9.4, 4.4, 5.2), 1.1, 1.1)
            painter.drawPolygon(
                QPolygonF(
                    [
                        QPointF(7.6, 9.4),
                        QPointF(12.4, 5.6),
                        QPointF(12.4, 18.4),
                        QPointF(7.6, 14.6),
                    ]
                )
            )
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.setPen(
                QPen(
                    color,
                    1.9,
                    Qt.PenStyle.SolidLine,
                    Qt.PenCapStyle.RoundCap,
                )
            )
            painter.drawArc(QRectF(11.0, 8.4, 4.6, 7.2), -55 * 16, 110 * 16)
            painter.drawArc(QRectF(10.6, 5.4, 9.2, 13.2), -50 * 16, 100 * 16)
        elif mode == "eq":
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.setPen(
                QPen(
                    color,
                    2.0,
                    Qt.PenStyle.SolidLine,
                    Qt.PenCapStyle.RoundCap,
                )
            )
            for x in (6.0, 12.0, 18.0):
                painter.drawLine(QPointF(x, 4.2), QPointF(x, 19.8))
            painter.setBrush(color)
            painter.setPen(Qt.PenStyle.NoPen)
            for x, y in ((6.0, 15.0), (12.0, 8.4), (18.0, 12.6)):
                painter.drawEllipse(QPointF(x, y), 2.4, 2.4)
        elif mode == "quality":
            painter.setBrush(color)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.drawRoundedRect(QRectF(4.0, 14.0, 4.0, 6.0), 1.2, 1.2)
            painter.drawRoundedRect(QRectF(10.0, 10.0, 4.0, 10.0), 1.2, 1.2)
            painter.drawRoundedRect(QRectF(16.0, 5.5, 4.0, 14.5), 1.2, 1.2)
        elif mode == "bookmark":
            path = QPainterPath()
            path.moveTo(5.5, 3.8)
            path.lineTo(18.5, 3.8)
            path.lineTo(18.5, 20.5)
            path.lineTo(12.0, 15.4)
            path.lineTo(5.5, 20.5)
            path.closeSubpath()
            pen = QPen(
                color,
                2.0,
                Qt.PenStyle.SolidLine,
                Qt.PenCapStyle.RoundCap,
                Qt.PenJoinStyle.RoundJoin,
            )
            if getattr(self, "_active", False):
                # Заливка с той же обводкой: размер иконки не меняется.
                painter.setBrush(color)
                painter.setPen(pen)
                painter.drawPath(path)
            else:
                painter.setBrush(Qt.BrushStyle.NoBrush)
                painter.setPen(pen)
                painter.drawPath(path)
        elif mode == "more":
            painter.setBrush(color)
            painter.setPen(Qt.PenStyle.NoPen)
            for x in (5.6, 12.0, 18.4):
                painter.drawEllipse(QPointF(x, 12.0), 1.9, 1.9)
        elif mode == "search":
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.setPen(
                QPen(
                    color,
                    2.1,
                    Qt.PenStyle.SolidLine,
                    Qt.PenCapStyle.RoundCap,
                    Qt.PenJoinStyle.RoundJoin,
                )
            )
            painter.drawEllipse(QRectF(4.8, 4.8, 11.6, 11.6))
            painter.drawLine(QPointF(15.2, 15.2), QPointF(20.0, 20.0))
        elif mode == "folder":
            painter.setBrush(color)
            painter.setPen(Qt.PenStyle.NoPen)
            path = QPainterPath()
            path.moveTo(3.2, 7.0)
            path.lineTo(9.0, 7.0)
            path.lineTo(11.0, 9.4)
            path.lineTo(20.8, 9.4)
            path.lineTo(20.8, 19.0)
            path.lineTo(3.2, 19.0)
            path.closeSubpath()
            painter.drawPath(path)
        elif mode == "refresh":
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.setPen(
                QPen(
                    color,
                    2.1,
                    Qt.PenStyle.SolidLine,
                    Qt.PenCapStyle.RoundCap,
                    Qt.PenJoinStyle.RoundJoin,
                )
            )
            painter.drawArc(
                QRectF(4.5, 4.5, 15.0, 15.0), 35 * 16, 285 * 16
            )
            painter.setBrush(color)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.drawPolygon(
                QPolygonF(
                    [
                        QPointF(16.6, 3.2),
                        QPointF(21.1, 6.2),
                        QPointF(15.9, 8.2),
                    ]
                )
            )
        elif mode in {"speed_down", "speed_up"}:
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.setPen(
                QPen(
                    color,
                    1.2,
                    Qt.PenStyle.SolidLine,
                    Qt.PenCapStyle.RoundCap,
                    Qt.PenJoinStyle.RoundJoin,
                )
            )
            painter.drawEllipse(QRectF(3.8, 3.8, 16.4, 16.4))
            painter.setPen(
                QPen(
                    color,
                    2.2,
                    Qt.PenStyle.SolidLine,
                    Qt.PenCapStyle.RoundCap,
                )
            )
            painter.drawLine(QPointF(8.0, 12.0), QPointF(16.0, 12.0))
            if mode == "speed_up":
                painter.drawLine(QPointF(12.0, 8.0), QPointF(12.0, 16.0))
        elif mode == "speed_reset":
            text = self._caption or "1x"
            font = painter.font()
            font.setBold(True)
            font.setPixelSize(11)
            painter.setFont(font)
            painter.setPen(color)
            painter.drawText(
                QRectF(0.0, 0.0, 24.0, 24.0),
                int(Qt.AlignmentFlag.AlignCenter)
                | int(Qt.TextFlag.TextDontClip),
                text,
            )
        elif mode == "timer":
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.setPen(
                QPen(
                    color,
                    1.3,
                    Qt.PenStyle.SolidLine,
                    Qt.PenCapStyle.RoundCap,
                    Qt.PenJoinStyle.RoundJoin,
                )
            )
            painter.drawEllipse(QRectF(3.8, 3.8, 16.4, 16.4))
            painter.setPen(
                QPen(
                    color,
                    1.7,
                    Qt.PenStyle.SolidLine,
                    Qt.PenCapStyle.RoundCap,
                )
            )
            painter.drawLine(QPointF(12.0, 12.0), QPointF(12.0, 6.9))
            painter.drawLine(QPointF(12.0, 12.0), QPointF(16.1, 13.3))
            painter.setBrush(color)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.drawEllipse(QPointF(12.0, 12.0), 1.15, 1.15)
        elif mode in {"repeat", "repeat_track", "repeat_folder"}:
            self._paint_repeat_loop(painter, color)
            if mode == "repeat_folder":
                painter.setBrush(Qt.BrushStyle.NoBrush)
                painter.setPen(
                    QPen(
                        color,
                        1.2,
                        Qt.PenStyle.SolidLine,
                        Qt.PenCapStyle.RoundCap,
                        Qt.PenJoinStyle.RoundJoin,
                    )
                )
                painter.drawRoundedRect(QRectF(8.0, 9.2, 8.0, 6.0), 1.2, 1.2)
                painter.drawLine(
                    QPointF(8.0, 9.2), QPointF(10.0, 7.4)
                )
                painter.drawLine(
                    QPointF(10.0, 7.4), QPointF(14.0, 7.4)
                )
                painter.drawLine(
                    QPointF(14.0, 7.4), QPointF(16.0, 9.2)
                )
            elif mode == "repeat_track" or self._active:
                font = painter.font()
                font.setBold(True)
                font.setPixelSize(9)
                painter.setFont(font)
                painter.setPen(color)
                metrics = painter.fontMetrics()
                bounds = metrics.boundingRect("1")
                x = 12.0 - bounds.width() / 2.0 - bounds.left()
                y = (
                    12.0
                    - bounds.height() / 2.0
                    - bounds.top()
                    - 1.3
                )
                painter.drawText(QPointF(x, y), "1")
        elif mode == "shuffle":
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.setPen(
                QPen(
                    color,
                    1.5,
                    Qt.PenStyle.SolidLine,
                    Qt.PenCapStyle.RoundCap,
                    Qt.PenJoinStyle.RoundJoin,
                )
            )
            painter.drawPolyline(
                QPolygonF(
                    [
                        QPointF(4.5, 7.5),
                        QPointF(9.0, 7.5),
                        QPointF(15.0, 16.5),
                        QPointF(18.2, 16.5),
                    ]
                )
            )
            painter.drawPolyline(
                QPolygonF(
                    [
                        QPointF(4.5, 16.5),
                        QPointF(9.0, 16.5),
                        QPointF(15.0, 7.5),
                        QPointF(18.2, 7.5),
                    ]
                )
            )
            painter.setBrush(color)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.drawPolygon(
                QPolygonF(
                    [
                        QPointF(18.2, 16.5),
                        QPointF(15.6, 14.9),
                        QPointF(15.6, 18.1),
                    ]
                )
            )
            painter.drawPolygon(
                QPolygonF(
                    [
                        QPointF(18.2, 7.5),
                        QPointF(15.6, 5.9),
                        QPointF(15.6, 9.1),
                    ]
                )
            )
        elif mode == "sun":
            painter.setBrush(color)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.drawEllipse(QRectF(8, 8, 8, 8))
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.setPen(
                QPen(
                    color,
                    2.0,
                    Qt.PenStyle.SolidLine,
                    Qt.PenCapStyle.RoundCap,
                )
            )
            for x1, y1, x2, y2 in (
                (12, 2.5, 12, 5.5),
                (12, 18.5, 12, 21.5),
                (2.5, 12, 5.5, 12),
                (18.5, 12, 21.5, 12),
                (5.3, 5.3, 7.4, 7.4),
                (16.6, 16.6, 18.7, 18.7),
                (5.3, 18.7, 7.4, 16.6),
                (16.6, 7.4, 18.7, 5.3),
            ):
                painter.drawLine(QPointF(x1, y1), QPointF(x2, y2))
        elif mode == "moon":
            outer = QPainterPath()
            outer.addEllipse(QRectF(2.5, 2.5, 19, 19))
            inner = QPainterPath()
            inner.addEllipse(QRectF(9.5, 1.5, 15, 15))
            crescent = outer.subtracted(inner)
            painter.fillPath(crescent, color)

    @staticmethod
    def _heart_path():
        path = QPainterPath()
        path.moveTo(12, 20.5)
        path.cubicTo(3.5, 14.5, 1.8, 9.2, 4.6, 6.2)
        path.cubicTo(7.0, 3.6, 10.6, 4.8, 12, 7.6)
        path.cubicTo(13.4, 4.8, 17.0, 3.6, 19.4, 6.2)
        path.cubicTo(22.2, 9.2, 20.5, 14.5, 12, 20.5)
        path.closeSubpath()
        return path


class AvatarButton(QToolButton):
    """Круглая аватарка: фото пользователя или первая буква."""

    def __init__(self, size: int = 36, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._letter = ""
        self._pixmap: QPixmap | None = None
        self._offline = False
        self.setFixedSize(size, size)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setAttribute(Qt.WidgetAttribute.WA_Hover, True)

    def set_offline(self, offline: bool) -> None:
        offline = bool(offline)
        if offline == self._offline:
            return
        self._offline = offline
        self.setToolTip(
            "Офлайн-режим: нет подключения к сети" if offline else ""
        )
        self.update()

    def set_letter(self, letter: str) -> None:
        self._letter = letter
        self.update()

    def set_pixmap(self, pixmap: QPixmap | None) -> None:
        self._pixmap = pixmap
        self.update()

    def enterEvent(self, event) -> None:  # noqa: N802, ANN001
        super().enterEvent(event)
        self.update()

    def leaveEvent(self, event) -> None:  # noqa: N802, ANN001
        super().leaveEvent(event)
        self.update()

    def paintEvent(self, event) -> None:  # noqa: N802, ANN001
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
        light = is_light()
        rect = QRectF(0.8, 0.8, self.width() - 1.6, self.height() - 1.6)

        if self._offline:
            gear_color = (
                QColor("#5A5A64") if light else QColor("#8C8C96")
            )
            self._paint_gear(painter, rect, gear_color)
            painter.end()
            return

        if light:
            background = QColor("#FFE066")
            border = QColor("#E2C24A")
            text_color = QColor("#3A3000")
        else:
            background = QColor("#2A2716")
            border = QColor("#3A3520")
            text_color = QColor("#FFDB4D")

        painter.setBrush(background)
        painter.setPen(QPen(border, 1))
        painter.drawEllipse(rect)

        if self._pixmap is not None and not self._pixmap.isNull():
            side = self.width()
            scaled = self._pixmap.scaled(
                side,
                side,
                Qt.AspectRatioMode.KeepAspectRatioByExpanding,
                Qt.TransformationMode.SmoothTransformation,
            )
            x = max(0, (scaled.width() - side) // 2)
            y = max(0, (scaled.height() - side) // 2)
            path = QPainterPath()
            path.addEllipse(rect)
            painter.setClipPath(path)
            painter.drawPixmap(0, 0, scaled.copy(x, y, side, side))
            painter.setClipping(False)
        else:
            font = QFont("Segoe UI")
            font.setPixelSize(max(14, int(self.width() * 0.36)))
            font.setBold(True)
            painter.setFont(font)
            painter.setPen(text_color)
            painter.drawText(rect, Qt.AlignmentFlag.AlignCenter, self._letter or "♪")
        painter.end()

    @staticmethod
    def _paint_gear(
        painter: QPainter, rect: QRectF, color: QColor
    ) -> None:
        center = rect.center()
        side = min(rect.width(), rect.height())
        outer = side * 0.36
        inner = side * 0.27
        hole = side * 0.115
        teeth = 8
        points = teeth * 4
        path = QPainterPath()
        for index in range(points):
            angle = -math.pi / 2 + index * 2 * math.pi / points
            radius = outer if index % 4 in (1, 2) else inner
            point = QPointF(
                center.x() + math.cos(angle) * radius,
                center.y() + math.sin(angle) * radius,
            )
            if index == 0:
                path.moveTo(point)
            else:
                path.lineTo(point)
        path.closeSubpath()
        hole_path = QPainterPath()
        hole_path.addEllipse(center, hole, hole)
        gear = path.subtracted(hole_path)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(color)
        painter.drawPath(gear)


class ClickableLabel(QLabel):
    """Подпись, которая сообщает о клике левой кнопкой мыши."""

    clicked = Signal()

    def mousePressEvent(self, event: QMouseEvent) -> None:  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton:
            event.accept()
            self.clicked.emit()
            return
        super().mousePressEvent(event)


class NavPill(QWidget):
    """Круглая иконка-вкладка, которая раскрывается с подписью при наведении."""

    clicked = Signal()
    closeClicked = Signal()
    widthChanged = Signal()

    MAX_CUSTOM_TEXT = 320

    def __init__(
        self,
        icon_mode: str,
        text: str,
        direction: str = "right",
        parent: QWidget | None = None,
        icon_side: str = "left",
    ) -> None:
        super().__init__(parent)
        self._icon_mode = icon_mode
        self._text = text
        self._direction = direction
        self._icon_side = "right" if icon_side == "right" else "left"
        self._active = False
        self._hover = False
        self._hover_suppressed = False
        self._available = True
        self._locked = False
        self._lock_icon_visible = True
        self._icon_visible = True
        self._framed = False
        self._progress = 0.0
        self._custom_text: str | None = None
        self._closable = False
        self._close_hover = False
        font = QFont(self.font())
        font.setPixelSize(14)
        font.setBold(True)
        self.setFont(font)
        self._expanded = 44
        self._recalc_expanded()
        self.setFixedSize(44, 44)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setAttribute(Qt.WidgetAttribute.WA_Hover, True)
        self.setMouseTracking(True)
        self._anim = FrameAnimation(self)
        self._anim.setDuration(170)
        self._anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        self._anim.valueChanged.connect(self._on_value)

    @property
    def max_width(self) -> int:
        return self._expanded

    def is_animating(self) -> bool:
        return self._anim.state() == QAbstractAnimation.State.Running

    @property
    def _shown_text(self) -> str:
        if self._custom_text is not None:
            return self._custom_text
        return self._text

    def _recalc_expanded(self) -> None:
        width = self.fontMetrics().horizontalAdvance(self._shown_text)
        if self._custom_text is not None:
            width = min(width, self.MAX_CUSTOM_TEXT)
            reserved = 20 if not self._icon_visible else 50
            if self._closable and self._active:
                # Справа вместо края: 6 px зазор, 22 px крестик
                # и 8 px край, чтобы текст не заезжал на кнопку.
                reserved += 26
            self._expanded = max(44, width + reserved)
        else:
            # Симметричные 10 px справа/слева плюс 24px иконка и 6px интервал:
            # в раскрытом состоянии группа «иконка + текст» по центру пилюли.
            self._expanded = max(44, 50 + width)

    def _apply_width(self) -> None:
        width = max(
            44, int(round(44 + (self._expanded - 44) * self._progress))
        )
        if width == self.width():
            return
        self.setFixedWidth(width)
        self.widthChanged.emit()

    def set_custom_text(self, text: str | None) -> None:
        self._custom_text = text or None
        self._recalc_expanded()
        self._apply_width()
        self.update()

    def set_icon_visible(self, visible: bool) -> None:
        visible = bool(visible)
        if visible == self._icon_visible:
            return
        self._icon_visible = visible
        self._recalc_expanded()
        self._apply_width()
        self.update()

    def set_closable(self, closable: bool) -> None:
        if closable == self._closable:
            return
        self._closable = closable
        self._recalc_expanded()
        if closable:
            self._close_hover = False
            self._animate(1.0 if self._active else 0.0)
            self.update()
        else:
            self._close_hover = False
            self._animate(
                1.0 if (self._active or self._hover) else 0.0
            )
        self._sync_cursor()

    def set_active(self, active: bool) -> None:
        if active == self._active:
            return
        self._active = active
        if self._custom_text is not None:
            self._recalc_expanded()
            if not active:
                self._close_hover = False
        self._animate(
            1.0
            if (active or self._hover)
            else 0.0
        )
        self._sync_cursor()

    def clear_hover(self) -> None:
        """Сбрасывает наведение, например когда окно потеряло фокус."""
        if not self._hover and not self._close_hover:
            return
        self._hover = False
        self._close_hover = False
        self._sync_cursor()
        if not self._active:
            self._animate(0.0)
        self.update()

    @property
    def hover_suppressed(self) -> bool:
        return self._hover_suppressed

    def set_hover_suppressed(self, suppressed: bool) -> None:
        """Игнорирует курсор на время переключения вкладок."""
        suppressed = bool(suppressed)
        if suppressed == self._hover_suppressed:
            return
        self._hover_suppressed = suppressed
        if suppressed:
            had_hover = self._hover or self._close_hover
            self._hover = False
            self._close_hover = False
            if had_hover and not self._active:
                self._animate(0.0)
            if had_hover:
                self.update()
        self._sync_cursor()

    def _sync_cursor(self) -> None:
        if self._locked or not self._available:
            self.setCursor(Qt.CursorShape.ArrowCursor)
            return
        if (
            self._closable
            and self._active
            and not self._close_hover
        ):
            self.setCursor(Qt.CursorShape.ArrowCursor)
        else:
            self.setCursor(Qt.CursorShape.PointingHandCursor)

    def _close_rect(self) -> QRectF:
        return QRectF(self.width() - 30, 11, 22, 22)

    def set_hovered(self, hovered: bool) -> None:
        """Синхронизирует наведение с фактическим положением курсора."""
        hovered = (
            bool(hovered)
            and self._available
            and not self._hover_suppressed
        )
        if self._hover == hovered and (hovered or not self._close_hover):
            return
        self._hover = hovered
        self._close_hover = False
        self._sync_cursor()
        if hovered:
            self._animate(1.0)
        elif not self._active:
            self._animate(0.0)
        self.update()

    def set_locked(self, locked: bool, show_icon: bool = True) -> None:
        """Пункт виден, но требует входа в аккаунт."""
        locked = bool(locked)
        show_icon = bool(show_icon)
        if locked == self._locked and show_icon == self._lock_icon_visible:
            return
        self._locked = locked
        self._lock_icon_visible = show_icon
        if locked:
            self._hover = False
            self._close_hover = False
            self._animate(0.0)
        self._sync_cursor()
        self.update()

    def set_available(self, available: bool) -> None:
        """Недоступные вкладки не раскрываются и не реагируют на клик."""
        available = bool(available)
        if available == self._available:
            return
        self._available = available
        if not available:
            self._hover = False
            self._close_hover = False
            self._animate(0.0)
        self._sync_cursor()
        self.update()

    def set_framed(self, framed: bool) -> None:
        """Постоянная подложка-обводка без кнопки закрытия."""
        framed = bool(framed)
        if framed == self._framed:
            return
        self._framed = framed
        self._recalc_expanded()
        self._apply_width()
        self._animate(
            1.0 if (self._active or self._hover) else 0.0
        )
        self.update()

    @property
    def available(self) -> bool:
        return self._available

    def enterEvent(self, event) -> None:  # noqa: N802, ANN001
        super().enterEvent(event)
        if self._locked or not self._available:
            return
        if self._hover_suppressed:
            return
        if (
            QApplication.applicationState()
            != Qt.ApplicationState.ApplicationActive
        ):
            return
        self.set_hovered(True)

    def leaveEvent(self, event) -> None:  # noqa: N802, ANN001
        super().leaveEvent(event)
        # При изменении геометрии пилюли Qt может прислать ложный leave,
        # хотя курсор всё ещё внутри. Это вызывало рывки анимации.
        if self.isVisible() and self.rect().contains(
            self.mapFromGlobal(QCursor.pos())
        ):
            return
        self.set_hovered(False)

    def mouseMoveEvent(self, event) -> None:  # noqa: N802, ANN001
        if self._hover_suppressed:
            if self._close_hover:
                self._close_hover = False
                self._sync_cursor()
                self.update()
            super().mouseMoveEvent(event)
            return
        if self._closable and self._active:
            inside = self._close_rect().contains(event.position())
            if inside != self._close_hover:
                self._close_hover = inside
                self._sync_cursor()
                self.update()
        elif self._close_hover:
            self._close_hover = False
            self._sync_cursor()
            self.update()
        super().mouseMoveEvent(event)

    def mousePressEvent(self, event) -> None:  # noqa: N802, ANN001
        if event.button() == Qt.MouseButton.LeftButton:
            event.accept()
            if self._locked or not self._available:
                return
            if self._hover_suppressed and not self._active:
                return
            if self._closable:
                if self._active and self._close_rect().contains(
                    event.position()
                ):
                    self.closeClicked.emit()
                elif not self._active:
                    self.clicked.emit()
                return
            self.clicked.emit()
            return
        super().mousePressEvent(event)

    def _animate(self, target: float) -> None:
        # Не перезапускаем уже идущую анимацию к той же цели: иначе
        # колебания наведения (пилюля сдвигается под курсором) дают
        # заметные рывки и «тормоза».
        if (
            self._anim.state() == QAbstractAnimation.State.Running
            and abs(float(self._anim.endValue()) - target) < 0.001
        ):
            return
        # Даже при неизменной текущей позиции нужно остановить анимацию
        # к противоположной цели, запущенную предыдущим событием наведения.
        self._anim.stop()
        if abs(target - self._progress) < 0.001:
            self._progress = target
            self._apply_width()
            self.update()
            return
        self._anim.setStartValue(self._progress)
        self._anim.setEndValue(target)
        self._anim.start()

    def _on_value(self, value) -> None:  # noqa: ANN001
        self._progress = float(value)
        width = max(
            44, int(round(44 + (self._expanded - 44) * self._progress))
        )
        if width != self.width():
            self.setFixedWidth(width)
            self.widthChanged.emit()
        self.update()

    def paintEvent(self, event) -> None:  # noqa: N802, ANN001
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        light = is_light()
        rect = QRectF(0, 0, self.width(), self.height())
        if self._hover or self._active or self._closable or self._framed:
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(
                QColor(0, 0, 0, 16) if light else QColor(255, 255, 255, 18)
            )
            painter.drawRoundedRect(rect, 22, 22)
        if light:
            icon_color = QColor("#232329") if (self._active or self._hover) else QColor("#6E6E78")
        else:
            icon_color = QColor("#FFDB4D") if (self._active or self._hover) else QColor("#C9C9D2")
        label_color = QColor("#16161A") if light else QColor("#F2F2F5")
        custom = self._custom_text is not None
        if self._progress > 0.01 and not custom:
            label_color.setAlpha(int(255 * min(1.0, self._progress * 1.4)))

        icon_box = 24.0
        icon_y = (44 - icon_box) / 2
        # Единый отступ: иконка всегда 10 px от края, надпись — через 6 px
        # от иконки. При раскрытии иконка не двигается: выдвигается только
        # текст, а в раскрытом состоянии группа остаётся по центру пилюли.
        # `_direction` сохранён для совместимости конструктора, но не меняет
        # интервалы.
        label_width = self.fontMetrics().horizontalAdvance(self._shown_text)
        if self._icon_side == "right":
            icon_x = self.width() - 10.0 - icon_box
        else:
            icon_x = 10.0
        if not self._available or self._locked:
            painter.setOpacity(0.38 if self._locked else 0.32)
        if self._icon_visible:
            painter.save()
            painter.translate(icon_x, icon_y)
            painter.scale(icon_box / 24.0, icon_box / 24.0)
            self._paint_icon(painter, icon_color)
            painter.restore()
        if not self._available or self._locked:
            painter.setOpacity(1.0)
        if self._locked and self._lock_icon_visible:
            lock_color = (
                QColor("#4A4A55") if light else QColor("#C9C9D2")
            )
            lock_x = icon_x + 13.0
            lock_y = icon_y + 12.0
            lock_size = 10.0
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(lock_color)
            painter.drawRoundedRect(
                QRectF(
                    lock_x + 1.5,
                    lock_y + 4.0,
                    lock_size - 3.0,
                    lock_size - 4.0,
                ),
                1.5,
                1.5,
            )
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.setPen(QPen(lock_color, 1.3))
            painter.drawArc(
                QRectF(
                    lock_x + 3.0,
                    lock_y,
                    lock_size - 6.0,
                    lock_size - 3.0,
                ),
                0,
                180 * 16,
            )

        if self._progress > 0.01 and (
            not custom or self._active or self._hover or self._framed
        ):
            painter.setPen(label_color)
            painter.setFont(self.font())
            if custom:
                if not self._icon_visible:
                    right_pad = (
                        30 if self._closable and self._active else 10
                    )
                    text_rect = QRectF(
                        10,
                        0,
                        min(
                            label_width,
                            max(0.0, self.width() - 10 - right_pad),
                        ),
                        self.height(),
                    )
                else:
                    # Иконка всегда слева; текст начинается сразу за ней и
                    # занимает ровно свою ширину, поэтому вся группа
                    # «иконка + подпись» стоит по центру пилюли.
                    text_rect = QRectF(
                        10 + icon_box + 6,
                        0,
                        min(
                            label_width,
                            max(
                                0.0,
                                self.width()
                                - (10 + icon_box + 6)
                                - (30 if self._closable and self._active else 10),
                            ),
                        ),
                        self.height(),
                    )
            else:
                if self._icon_side == "right":
                    slide = (1.0 - self._progress) * (label_width + 6)
                    text_x = icon_x - 6 - label_width + slide
                else:
                    text_x = icon_x + icon_box + 6
                text_rect = QRectF(
                    text_x,
                    0,
                    label_width,
                    self.height(),
                )
            if self._icon_side == "right":
                painter.save()
                painter.setClipRect(
                    QRectF(
                        0,
                        0,
                        max(0.0, icon_x - 6.0),
                        self.height(),
                    )
                )
            painter.drawText(
                text_rect,
                Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignHCenter,
                self._shown_text,
            )
            if self._icon_side == "right":
                painter.restore()
        if self._closable and self._active:
            self._paint_close(painter, light)
        painter.end()

    def _paint_close(self, painter: QPainter, light: bool) -> None:
        close = self._close_rect()
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(
            QColor(0, 0, 0, 42 if self._close_hover else 12)
            if light
            else QColor(255, 255, 255, 62 if self._close_hover else 20)
        )
        painter.drawEllipse(close)
        if self._close_hover:
            color = QColor("#000000") if light else QColor("#FFFFFF")
        else:
            color = QColor("#17171C") if light else QColor("#F2F2F5")
        painter.setPen(
            QPen(
                color,
                1.5,
                Qt.PenStyle.SolidLine,
                Qt.PenCapStyle.RoundCap,
            )
        )
        left = close.left()
        top = close.top()
        painter.drawLine(
            QPointF(left + 7.5, top + 7.5),
            QPointF(left + 14.5, top + 14.5),
        )
        painter.drawLine(
            QPointF(left + 14.5, top + 7.5),
            QPointF(left + 7.5, top + 14.5),
        )

    def _paint_icon(self, painter: QPainter, color: QColor) -> None:
        painter.setBrush(color)
        painter.setPen(Qt.PenStyle.NoPen)
        if self._icon_mode == "wave":
            # Орбита: планета с кольцом и спутником.
            painter.drawEllipse(QPointF(12, 12), 2.9, 2.9)
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.setPen(
                QPen(
                    color,
                    1.6,
                    Qt.PenStyle.SolidLine,
                    Qt.PenCapStyle.RoundCap,
                    Qt.PenJoinStyle.RoundJoin,
                )
            )
            painter.save()
            painter.translate(12, 12)
            painter.rotate(-22)
            painter.drawEllipse(QRectF(-9.5, -3.8, 19, 7.6))
            painter.restore()
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(color)
            painter.drawEllipse(QPointF(19.2, 9.8), 1.8, 1.8)
        elif self._icon_mode == "star":
            # Звёзды: большая космическая звёздочка и маленькая рядом.

            def sparkle(cx: float, cy: float, radius: float) -> None:
                inner = radius * 0.32
                path = QPainterPath()
                path.moveTo(cx, cy - radius)
                path.quadTo(cx + inner, cy - inner, cx + radius, cy)
                path.quadTo(cx + inner, cy + inner, cx, cy + radius)
                path.quadTo(cx - inner, cy + inner, cx - radius, cy)
                path.quadTo(cx - inner, cy - inner, cx, cy - radius)
                path.closeSubpath()
                painter.drawPath(path)

            painter.save()
            painter.translate(10.0, 13.0)
            painter.rotate(-8)
            sparkle(0.0, 0.0, 7.0)
            painter.restore()
            sparkle(19.0, 5.4, 3.0)
        elif self._icon_mode == "heart":
            path = QPainterPath()
            path.moveTo(12, 20)
            path.cubicTo(3.5, 14.5, 1.8, 9.2, 4.6, 6.2)
            path.cubicTo(7.0, 3.6, 10.6, 4.8, 12, 7.6)
            path.cubicTo(13.4, 4.8, 17.0, 3.6, 19.4, 6.2)
            path.cubicTo(22.2, 9.2, 20.5, 14.5, 12, 20)
            painter.fillPath(path, color)
        elif self._icon_mode == "spark":
            path = QPainterPath()
            path.moveTo(12, 3)
            path.lineTo(14.4, 9.6)
            path.lineTo(21, 12)
            path.lineTo(14.4, 14.4)
            path.lineTo(12, 21)
            path.lineTo(9.6, 14.4)
            path.lineTo(3, 12)
            path.lineTo(9.6, 9.6)
            path.closeSubpath()
            painter.drawPath(path)
            painter.drawEllipse(QPointF(19, 5), 1.6, 1.6)
        elif self._icon_mode == "disk":
            # Проводник: винчестер с музыкальной нотой.
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.setPen(
                QPen(
                    color,
                    1.7,
                    Qt.PenStyle.SolidLine,
                    Qt.PenCapStyle.RoundCap,
                    Qt.PenJoinStyle.RoundJoin,
                )
            )
            painter.drawRoundedRect(QRectF(3.2, 5.6, 17.6, 12.8), 2.6, 2.6)
            painter.drawLine(QPointF(3.2, 15.2), QPointF(20.8, 15.2))
            painter.setBrush(color)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.drawEllipse(QPointF(7.2, 18.0), 1.1, 1.1)
            painter.drawEllipse(QPointF(10.4, 18.0), 1.1, 1.1)
            painter.drawRoundedRect(QRectF(14.2, 7.8, 1.3, 5.4), 0.6, 0.6)
            painter.drawEllipse(QPointF(12.9, 13.4), 1.8, 1.3)
        elif self._icon_mode == "search":
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.setPen(QPen(color, 2.2))
            painter.drawEllipse(QRectF(4.5, 4.5, 11, 11))
            painter.drawLine(QPointF(14.6, 14.6), QPointF(20, 20))


def folder_icon(size: int = 18) -> QIcon:
    """Простая жёлтая иконка папки для меню."""
    pixmap = QPixmap(size, size)
    pixmap.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(QColor("#FFDB4D"))
    painter.drawRoundedRect(
        QRectF(1.5, size * 0.32, size - 3, size * 0.52), 2.5, 2.5
    )
    painter.drawRoundedRect(
        QRectF(2.5, size * 0.22, size * 0.46, size * 0.24), 2.0, 2.0
    )
    painter.end()
    return QIcon(pixmap)


def speaker_pixmap(size: int = 16, color: str = "#8C8C96") -> QPixmap:
    """Маленькая иконка динамика, нарисованная кодом."""
    pixmap = QPixmap(size, size)
    pixmap.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(QColor(color))
    painter.drawRect(QRectF(1.5, size * 0.38, size * 0.2, size * 0.24))
    painter.drawPolygon(
        QPolygonF(
            [
                QPointF(size * 0.36, size * 0.38),
                QPointF(size * 0.64, size * 0.18),
                QPointF(size * 0.64, size * 0.82),
                QPointF(size * 0.36, size * 0.62),
            ]
        )
    )
    painter.setBrush(Qt.BrushStyle.NoBrush)
    painter.setPen(QPen(QColor(color), max(1.0, size * 0.08)))
    painter.drawArc(
        QRectF(size * 0.52, size * 0.3, size * 0.3, size * 0.4),
        -60 * 16,
        120 * 16,
    )
    painter.drawArc(
        QRectF(size * 0.52, size * 0.18, size * 0.46, size * 0.64),
        -55 * 16,
        110 * 16,
    )
    painter.end()
    return pixmap


def equalizer_pixmap(size: int = 16, color: str = "#C9C9D2") -> QPixmap:
    """Иконка эквалайзера из трёх столбиков."""
    pixmap = QPixmap(size, size)
    pixmap.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(QColor(color))
    bar_width = max(2, size // 6)
    gap = max(1, size // 8)
    heights = (0.44, 0.9, 0.6)
    total = 3 * bar_width + 2 * gap
    start_x = (size - total) / 2
    for index, ratio in enumerate(heights):
        height = size * ratio
        painter.drawRoundedRect(
            QRectF(
                start_x + index * (bar_width + gap),
                size - height,
                bar_width,
                height,
            ),
            bar_width / 2,
            bar_width / 2,
        )
    painter.end()
    return pixmap


def format_speed(rate: float) -> str:
    """Скорость в коротком виде: 1.0 → «1x», 0.8 → «0.8x», 1.05 → «1.05x»."""
    text = f"{float(rate):.2f}".rstrip("0").rstrip(".")
    return f"{text}x"


class RowActionButton(QToolButton):
    """Плоская иконка (сердце/стрелка) без рамки и подсказок."""

    def __init__(
        self,
        mode: str = "heart",
        size: int = 40,
        parent: QWidget | None = None,
        cover: bool = False,
    ) -> None:
        super().__init__(parent)
        self._mode = mode
        self._on = False
        self._cover = bool(cover)
        self.setFixedSize(size, size)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setAttribute(Qt.WidgetAttribute.WA_Hover, True)
        self.setToolTip("")

    def set_on(self, value: bool) -> None:
        if value != self._on:
            self._on = value
            self.update()

    def paintEvent(self, event) -> None:  # noqa: N802, ANN001
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        light = is_light()
        hover = self.underMouse()
        if self._cover and self._mode == "heart":
            color = QColor("#FFFFFF")
        elif self._mode == "heart" and self._on:
            color = QColor("#121216") if light else QColor("#FFFFFF")
        elif self._mode == "download" and self._on:
            color = QColor("#35C56B")
        elif self._mode == "bookmark" and self._cover:
            color = QColor("#FFFFFF")
        elif self._mode == "bookmark" and self._on:
            color = QColor("#17171C") if light else QColor("#FFDB4D")
        elif hover:
            color = QColor("#16161A") if light else QColor("#FFFFFF")
        else:
            if self._cover:
                color = QColor("#FFFFFF")
            else:
                color = QColor("#4A4A55") if light else QColor("#C9C9D2")
        side = min(self.width(), self.height())
        if self._cover and self._mode in {"bookmark", "heart", "download"}:
            circle = QRectF(1.0, 1.0, side - 2.0, side - 2.0)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(
                QColor(0, 0, 0, 150 if hover else 120)
            )
            painter.drawEllipse(circle)
        box = side * 0.62
        painter.translate((self.width() - box) / 2, (self.height() - box) / 2)
        painter.scale(box / 24.0, box / 24.0)
        painter.setBrush(color)
        painter.setPen(Qt.PenStyle.NoPen)
        if self._mode == "heart":
            path = QPainterPath()
            path.moveTo(12, 20.5)
            path.cubicTo(3.5, 14.5, 1.8, 9.2, 4.6, 6.2)
            path.cubicTo(7.0, 3.6, 10.6, 4.8, 12, 7.6)
            path.cubicTo(13.4, 4.8, 17.0, 3.6, 19.4, 6.2)
            path.cubicTo(22.2, 9.2, 20.5, 14.5, 12, 20.5)
            pen = QPen(
                color,
                2.2,
                Qt.PenStyle.SolidLine,
                Qt.PenCapStyle.RoundCap,
                Qt.PenJoinStyle.RoundJoin,
            )
            if self._on:
                # Заливка с той же обводкой, чтобы активное сердце
                # не уменьшалось относительно контурного.
                painter.setBrush(color)
                painter.setPen(pen)
                painter.drawPath(path)
            else:
                painter.setBrush(Qt.BrushStyle.NoBrush)
                painter.setPen(pen)
                painter.drawPath(path)
        elif self._mode == "bookmark":
            path = QPainterPath()
            path.moveTo(5.5, 3.8)
            path.lineTo(18.5, 3.8)
            path.lineTo(18.5, 20.5)
            path.lineTo(12.0, 15.4)
            path.lineTo(5.5, 20.5)
            path.closeSubpath()
            pen_width = 2.0 if self._cover else 2.2
            pen = QPen(
                color,
                pen_width,
                Qt.PenStyle.SolidLine,
                Qt.PenCapStyle.RoundCap,
                Qt.PenJoinStyle.RoundJoin,
            )
            if self._on:
                # Заливка с той же обводкой, что и у контура: активная
                # закладка не должна выглядеть меньше неактивной.
                painter.setBrush(color)
                painter.setPen(pen)
                painter.drawPath(path)
            else:
                painter.setBrush(Qt.BrushStyle.NoBrush)
                painter.setPen(pen)
                painter.drawPath(path)
        else:
            painter.setPen(
                QPen(
                    color,
                    2.6,
                    Qt.PenStyle.SolidLine,
                    Qt.PenCapStyle.RoundCap,
                    Qt.PenJoinStyle.RoundJoin,
                )
            )
            painter.drawLine(QPointF(12, 3.5), QPointF(12, 15.5))
            painter.drawLine(QPointF(6.5, 10), QPointF(12, 15.5))
            painter.drawLine(QPointF(17.5, 10), QPointF(12, 15.5))
            painter.drawLine(QPointF(5, 20), QPointF(19, 20))
        painter.end()


class RowPlayGlyph(QWidget):
    """Кнопка play/pause поверх обложки строки трека."""

    def __init__(self, parent: QWidget) -> None:
        super().__init__(parent)
        self._playing = False
        self.setFixedSize(34, 34)
        self.setAttribute(
            Qt.WidgetAttribute.WA_TransparentForMouseEvents, True
        )
        self.hide()

    def set_playing(self, playing: bool) -> None:
        if self._playing == playing:
            return
        self._playing = playing
        self.update()

    def paintEvent(self, event) -> None:  # noqa: N802, ANN001
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(0, 0, 0, 155))
        painter.drawEllipse(QRectF(0, 0, 34, 34))
        painter.setBrush(QColor("#FFFFFF"))
        if self._playing:
            painter.drawRoundedRect(QRectF(12, 10, 4, 14), 1.5, 1.5)
            painter.drawRoundedRect(QRectF(19, 10, 4, 14), 1.5, 1.5)
        else:
            painter.drawPolygon(
                QPolygonF(
                    [
                        QPointF(13, 10),
                        QPointF(25, 17),
                        QPointF(13, 24),
                    ]
                )
            )
        painter.end()


class PlayingBars(QWidget):
    """Некликабельный индикатор игры: три полоски в кружке."""

    def __init__(self, parent: QWidget) -> None:
        super().__init__(parent)
        self._phase = 0.0
        self._active = False
        self._current = False
        self._playing = False
        self._timer = QTimer(self)
        self._timer.setInterval(80)
        self._timer.timeout.connect(self._advance)
        self.setFixedSize(34, 34)
        self.setAttribute(
            Qt.WidgetAttribute.WA_TransparentForMouseEvents, True
        )
        self.hide()

    def set_active(self, active: bool) -> None:
        self.set_state(active, active)

    def set_state(self, current: bool, playing: bool) -> None:
        """Показывает кружок для текущего трека, замораживая анимацию на паузе."""
        current = bool(current)
        playing = bool(playing)
        if current == self._current and playing == self._playing:
            return
        self._current = current
        self._playing = playing
        self._active = bool(current and playing)
        if not self._active:
            # На паузе оставляем только выделение плитки, без кружка.
            self._timer.stop()
            self.hide()
            return
        self.show()
        self.raise_()
        self._timer.start()
        self.update()

    def _advance(self) -> None:
        self._phase = (self._phase + 0.16) % 1.0
        self.update()

    def showEvent(self, event) -> None:  # noqa: N802, ANN001
        if self._current and self._playing:
            self._timer.start()
        super().showEvent(event)

    def hideEvent(self, event) -> None:  # noqa: N802
        self._timer.stop()
        super().hideEvent(event)

    def paintEvent(self, event) -> None:  # noqa: N802, ANN001
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(0, 0, 0, 155))
        painter.drawEllipse(QRectF(0, 0, 34, 34))
        painter.setBrush(QColor("#FFFFFF"))
        phase = self._phase * math.pi * 2.0
        for index in range(3):
            wave = (math.sin(phase + index * 2.1) + 1.0) / 2.0
            height = 6.0 + wave * 10.0
            x = 8.75 + index * 6.5
            painter.drawRoundedRect(
                QRectF(x, 17.0 - height / 2.0, 3.5, height),
                1.75,
                1.75,
            )
        painter.end()


class TrackNumber(QWidget):
    """Номер трека; у текущего трека вместо номера — play/pause."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._number = 0
        self._current = False
        self._playing = False
        self._hover = False
        self.setFixedSize(28, 28)
        self.setAttribute(
            Qt.WidgetAttribute.WA_TransparentForMouseEvents, True
        )

    def set_number(self, number: int) -> None:
        self._number = int(number)
        self.update()

    def set_hover(self, hover: bool) -> None:
        if self._hover == hover:
            return
        self._hover = hover
        self.update()

    def set_state(self, current: bool, playing: bool) -> None:
        if self._current == current and self._playing == playing:
            return
        self._current = current
        self._playing = playing
        self.update()

    def paintEvent(self, event) -> None:  # noqa: N802, ANN001
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        light = is_light()
        if self._current:
            color = QColor("#B57E00") if light else QColor("#FFDB4D")
        elif self._hover:
            color = QColor("#17171C") if light else QColor("#FFFFFF")
        else:
            color = QColor("#6E6E78") if light else QColor("#8C8C96")
        font = QFont(self.font())
        font.setPixelSize(12)
        font.setWeight(QFont.Weight.DemiBold)
        painter.setFont(font)
        painter.setPen(color)
        painter.drawText(
            QRectF(0, 0, 28, 28),
            Qt.AlignmentFlag.AlignCenter,
            str(self._number),
        )
        painter.end()


class TrackRow(QWidget):
    playRequested = Signal()
    likeRequested = Signal(bool)
    bookmarkRequested = Signal(bool)
    downloadRequested = Signal()

    HEIGHT = 64

    def __init__(
        self,
        track: Track,
        loader: CoverLoader,
        liked: bool,
        number: int = 0,
        large: bool = False,
        parent: QWidget | None = None,
        show_cover: bool = True,
        show_meta: bool = True,
        show_number: bool = False,
        show_bookmark: bool = False,
        bookmarked: bool = False,
        left_margin: int = 12,
        show_actions: bool = True,
    ) -> None:
        super().__init__(parent)
        self.track = track
        self._liked = liked
        self._bookmarked = bool(bookmarked)
        self._show_actions = bool(show_actions)
        self._current = False
        self._playing = False
        self._downloaded = False
        self._downloading = False
        self._loading = False
        self._likes_enabled = True
        self._likes_visible = True
        self.HEIGHT = 80 if large else 64

        self.setObjectName("trackRow")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_Hover, True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFixedHeight(self.HEIGHT)
        if show_number:
            self.setProperty("flat", "true")

        layout = QHBoxLayout(self)
        margin = 6
        layout.setContentsMargins(max(0, int(left_margin)), margin, 12, margin)
        layout.setSpacing(10 if large else 12)

        self.number_widget: TrackNumber | None = None
        if show_number:
            self.number_widget = TrackNumber(self)
            self.number_widget.set_number(number)
            layout.addWidget(
                self.number_widget, 0, Qt.AlignmentFlag.AlignVCenter
            )

        cover_side = 56 if large else 46
        self._cover_size = "400x400" if large else "200x200"
        self.cover = CoverView(loader, cover_side, 10 if large else 9, self)
        self.cover.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        if not show_cover:
            self.cover.hide()
        layout.addWidget(self.cover)
        self.play_glyph = RowPlayGlyph(self.cover)
        self.play_glyph.move(
            (cover_side - self.play_glyph.width()) // 2,
            (cover_side - self.play_glyph.height()) // 2,
        )
        self.play_glyph.raise_()

        text_box = QVBoxLayout()
        text_box.setContentsMargins(0, 0, 0, 0)
        text_box.setSpacing(3 if large else 2)

        self.title_label = ElidedLabel(track_title(track), self)
        self.title_label.setObjectName("trackTitle")
        self.title_label.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self.title_label.setTextInteractionFlags(Qt.TextInteractionFlag.NoTextInteraction)
        if show_number:
            self.title_label.setProperty("flat", "true")

        self.meta_label = ElidedLabel(track_meta(track), self)
        self.meta_label.setObjectName("trackMeta")
        self.meta_label.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        if not show_meta:
            self.meta_label.hide()

        if large:
            self.title_label.setStyleSheet("font-size: 16px; font-weight: 700;")
            self.meta_label.setStyleSheet("font-size: 11px;")

        text_box.addStretch(1)
        text_box.addWidget(self.title_label)
        text_box.addWidget(self.meta_label)
        text_box.addStretch(1)
        layout.addLayout(text_box, 1)

        self.duration_label = QLabel(format_duration(track.duration_ms), self)
        self.duration_label.setObjectName("trackDuration")
        self.duration_label.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self.duration_label.setFixedWidth(44 if large else 40)
        self.duration_label.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        if large:
            self.duration_label.setStyleSheet("font-size: 11px;")
        layout.addWidget(self.duration_label)

        button_size = 38 if large else 30
        self.like_button: RowActionButton | None = None
        self.bookmark_button: RowActionButton | None = None
        self.download_button: RowActionButton | None = None
        if show_bookmark:
            self.bookmark_button = RowActionButton(
                "bookmark", button_size, self
            )
            self.bookmark_button.set_on(self._bookmarked)
            self.bookmark_button.setToolTip(
                "Убрать из закладок" if self._bookmarked else "В закладки"
            )
            self.bookmark_button.clicked.connect(self._on_bookmark)
            layout.addWidget(self.bookmark_button)
        if show_actions:
            self.like_button = RowActionButton("heart", button_size, self)
            self.like_button.set_on(liked)
            self.like_button.clicked.connect(self._on_like)
            layout.addWidget(self.like_button)
            self.download_button = RowActionButton(
                "download", button_size, self
            )
            self.download_button.clicked.connect(self.downloadRequested.emit)
            layout.addWidget(self.download_button)

        self.cover.set_url(cover_url(track, self._cover_size))

    def set_number(self, number: int) -> None:
        if self.number_widget is not None:
            self.number_widget.set_number(number)

    # ------------------------------------------------------------------ API

    @property
    def liked(self) -> bool:
        return self._liked

    def set_liked(self, liked: bool) -> None:
        if self._liked == liked:
            return
        self._liked = liked
        if self.like_button is not None:
            self.like_button.set_on(liked)

    @property
    def bookmarked(self) -> bool:
        return self._bookmarked

    def set_bookmarked(self, bookmarked: bool) -> None:
        self._bookmarked = bool(bookmarked)
        if self.bookmark_button is not None:
            self.bookmark_button.set_on(self._bookmarked)
            self.bookmark_button.setToolTip(
                "Убрать из закладок" if self._bookmarked else "В закладки"
            )

    def set_likes_enabled(self, enabled: bool) -> None:
        self._likes_enabled = bool(enabled)
        if self.like_button is None:
            return
        self.like_button.setEnabled(self._likes_enabled)
        self.like_button.setCursor(
            Qt.CursorShape.PointingHandCursor
            if self._likes_enabled
            else Qt.CursorShape.ArrowCursor
        )

    def set_likes_visible(self, visible: bool) -> None:
        self._likes_visible = bool(visible)
        if self.like_button is not None:
            self.like_button.setVisible(self._likes_visible)

    def set_current(self, current: bool) -> None:
        if self._current == current:
            return
        self._current = current
        self.setProperty("current", "true" if current else "false")
        self.title_label.setProperty(
            "current", "true" if current else "false"
        )
        restyle(self)
        restyle(self.title_label)
        if self.number_widget is not None:
            self.number_widget.set_state(current, self._playing)
        self._sync_play_glyph()

    def set_playing(self, playing: bool) -> None:
        if self._playing == playing:
            return
        self._playing = playing
        self.play_glyph.set_playing(playing)
        self._sync_play_glyph()
        if self.number_widget is not None:
            self.number_widget.set_state(self._current, playing)

    def _sync_play_glyph(self) -> None:
        """Плей/пауза на обложке: у текущего трека видна постоянно."""
        if self._current or self.underMouse():
            self.play_glyph.set_playing(self._playing)
            self.play_glyph.show()
            self.play_glyph.raise_()
        else:
            self.play_glyph.hide()

    def enterEvent(self, event) -> None:  # noqa: N802, ANN001
        if self.number_widget is not None:
            self.number_widget.set_hover(True)
        self._sync_play_glyph()
        super().enterEvent(event)

    def leaveEvent(self, event) -> None:  # noqa: N802, ANN001
        if self.number_widget is not None:
            self.number_widget.set_hover(False)
        self._sync_play_glyph()
        super().leaveEvent(event)

    def _refresh_download_state(self) -> None:
        if self.download_button is None:
            return
        enabled = (
            not self._loading
            and not self._downloading
            and not self._downloaded
        )
        self.download_button.setEnabled(enabled)
        self.download_button.setCursor(
            Qt.CursorShape.PointingHandCursor
            if enabled
            else Qt.CursorShape.ArrowCursor
        )

    @property
    def is_loading(self) -> bool:
        return self._loading

    def set_loading(self, loading: bool) -> None:
        if self._loading == loading:
            return
        self._loading = loading
        self._refresh_download_state()

    def set_downloading(self, downloading: bool, progress: int | None = None) -> None:
        self._downloading = downloading
        self._refresh_download_state()
        if self.download_button is not None and (
            downloading or not self._downloaded
        ):
            self.download_button.set_on(False)

    def set_download_progress(self, percent: int) -> None:
        return

    def mark_downloaded(self) -> None:
        self._downloaded = True
        self._downloading = False
        self._refresh_download_state()
        if self.download_button is not None:
            self.download_button.set_on(True)

    def set_downloaded(self, downloaded: bool) -> None:
        if downloaded:
            self._downloaded = True
            self._downloading = False
        else:
            self._downloaded = False
        self._refresh_download_state()
        if self.download_button is not None:
            self.download_button.set_on(self._downloaded)

    @property
    def is_downloaded(self) -> bool:
        return self._downloaded

    def reset_download(self) -> None:
        self._downloading = False
        self._refresh_download_state()
        if self.download_button is not None:
            self.download_button.set_on(self._downloaded)

    # --------------------------------------------------------------- events

    def mousePressEvent(self, event: QMouseEvent) -> None:  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton:
            self.playRequested.emit()
        super().mousePressEvent(event)

    def _on_like(self) -> None:
        self.likeRequested.emit(not self._liked)

    def _on_bookmark(self) -> None:
        value = not self._bookmarked
        self.set_bookmarked(value)
        self.bookmarkRequested.emit(value)


class RoundedScrollBar(QScrollBar):
    """Вертикальный скроллбар со скруглённым ползунком (QSS его не берёт)."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(Qt.Orientation.Vertical, parent)
        self.setFixedWidth(10)

    def paintEvent(self, event) -> None:  # noqa: N802, ANN001
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        span = self.maximum() - self.minimum()
        if span <= 0:
            painter.end()
            return
        light = is_light()
        page = max(1, self.pageStep())
        height = max(44, int(self.height() * page / (span + page)))
        position = int(
            (self.height() - height)
            * (self.value() - self.minimum())
            / span
        )
        rect = QRectF(2, position + 1, self.width() - 4, height - 2)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(
            QColor("#3A3A44") if not light else QColor("#C6C6D0")
        )
        radius = rect.width() / 2
        painter.drawRoundedRect(rect, radius, radius)
        painter.end()


class TrackList(QListWidget):
    playRequested = Signal(object)
    likeRequested = Signal(object, bool)
    bookmarkRequested = Signal(object, bool)
    downloadRequested = Signal(object, object)
    loadMoreRequested = Signal()

    MATERIALIZE_BUDGET_MS = 6.0
    MATERIALIZE_MAX_ROWS = 3

    def __init__(
        self,
        loader: CoverLoader,
        parent: QWidget | None = None,
        large: bool = False,
        columns: int = 1,
        show_cover: bool = True,
        show_meta: bool = True,
        show_number: bool = False,
        show_bookmark: bool = False,
        number_from_start: bool = False,
        content_left: int = 12,
        show_actions: bool = True,
    ) -> None:
        super().__init__(parent)
        self._loader = loader
        self._large = large
        self._show_cover = show_cover
        self._show_meta = show_meta
        self._show_number = show_number
        self._show_bookmark = show_bookmark
        self._show_actions = bool(show_actions)
        self._content_left = max(0, int(content_left))
        self._number_from_start = number_from_start
        self._min_columns = max(1, int(columns))
        self._max_columns = 5
        self._columns = self._min_columns
        self._row_height = 64 if self._min_columns > 1 else (80 if large else 64)
        self._rows: dict[int, TrackRow] = {}
        self._tracks: list[Track] = []
        self._track_by_id: dict[int, Track] = {}
        self._items: dict[int, QListWidgetItem] = {}
        self._index: dict[int, int] = {}
        self._liked_callback: Callable[[int], bool] | None = None
        self._liked_state: dict[int, bool] = {}
        self._loading_ids: set[int] = set()
        self._downloading: dict[int, tuple[bool, int | None]] = {}
        self._cover_tracks: dict[int, Track] = {}
        self._likes_enabled = True
        self._likes_visible = True
        self._downloaded_ids: set[int] = set()
        self._bookmarked_ids: set[int] = set()
        self._current_id: int | None = None
        self._playing = False
        self._external_view: tuple[int, int] | None = None
        self._scroll_anim = FrameAnimation(self)
        self._scroll_anim.setDuration(280)
        self._scroll_anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        self._scroll_anim.valueChanged.connect(self._apply_scroll_anim)
        self._materialize_timer = QTimer(self)
        self._materialize_timer.setSingleShot(True)
        self._materialize_timer.setInterval(8)
        self._materialize_timer.timeout.connect(self._materialize_visible)
        self._resize_idle_timer = QTimer(self)
        self._resize_idle_timer.setSingleShot(True)
        self._resize_idle_timer.setInterval(100)
        self._resize_idle_timer.timeout.connect(self._finish_resize)
        self._resizing = False
        self._resize_anchor: tuple[int, float] | None = None
        self._last_grid_size = QSize()
        self._wheel_scroller = SmoothWheelScroller(self, 96)

        self.setSelectionMode(QListWidget.SelectionMode.NoSelection)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setVerticalScrollMode(QListWidget.ScrollMode.ScrollPerPixel)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setVerticalScrollBar(RoundedScrollBar(self))
        self.setSpacing(0)
        self.setUniformItemSizes(True)
        # Непрозрачный viewport позволяет Qt сдвигать готовый список и
        # перерисовывать только открывшуюся полосу при прокрутке.
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, False)
        self._apply_viewport_background()

        if self._min_columns > 1:
            self.setViewMode(QListWidget.ViewMode.IconMode)
            self.setFlow(QListWidget.Flow.LeftToRight)
            self.setWrapping(True)
            self.setResizeMode(QListWidget.ResizeMode.Adjust)
            self.setMovement(QListWidget.Movement.Static)
            self._update_columns()
            self.setGridSize(
                QSize(self._cell_width(), self._row_height)
            )

        self.verticalScrollBar().valueChanged.connect(
            self._maybe_load_more
        )
        self.verticalScrollBar().valueChanged.connect(
            lambda _value: self._schedule_materialize()
        )
        self.verticalScrollBar().rangeChanged.connect(
            lambda _minimum, _maximum: self._maybe_load_more(
                self.verticalScrollBar().value()
            )
        )

    def _update_columns(self) -> None:
        if self._min_columns <= 1:
            self._columns = 1
            return
        bar = max(10, self.verticalScrollBar().sizeHint().width())
        available = max(0, self.width() - bar - 8)
        self._columns = max(
            self._min_columns,
            min(self._max_columns, available // 360),
        )

    def _cell_width(self) -> int:
        if self._columns <= 1:
            return 0
        bar = max(10, self.verticalScrollBar().sizeHint().width())
        available = max(0, self.width() - bar - 4)
        return max(240, available // self._columns)

    def _item_size(self, height: int) -> QSize:
        if self._columns <= 1:
            return QSize(0, height)
        return QSize(self._cell_width(), height)

    def _sync_grid(self) -> None:
        if self._columns <= 1:
            return
        size = QSize(self._cell_width(), self._row_height)
        if size == self._last_grid_size:
            return
        self._last_grid_size = size
        self.setUpdatesEnabled(False)
        try:
            self.setGridSize(size)
            for index in range(self.count()):
                item = self.item(index)
                if item.sizeHint() != size:
                    item.setSizeHint(size)
            self.doItemsLayout()
        finally:
            self.setUpdatesEnabled(True)
        self.update()

    def _maybe_load_more(self, value: int) -> None:
        bar = self.verticalScrollBar()
        if bar.maximum() <= 0:
            # В полный экран первая порция треков может целиком поместиться
            # без скролла — всё равно просим следующую.
            self.loadMoreRequested.emit()
            return
        threshold = max(240, self.viewport().height() // 2)
        if bar.maximum() - value <= threshold:
            self.loadMoreRequested.emit()

    def _apply_viewport_background(self) -> None:
        """QSS сбрасывает autoFill у viewport после полировки стиля."""
        viewport = self.viewport()
        viewport.setAutoFillBackground(True)
        viewport.setBackgroundRole(QPalette.ColorRole.Window)
        viewport.setAttribute(
            Qt.WidgetAttribute.WA_OpaquePaintEvent, False
        )

    def changeEvent(self, event) -> None:  # noqa: N802, ANN001
        super().changeEvent(event)
        if event.type() == QEvent.Type.StyleChange:
            QTimer.singleShot(0, self._apply_viewport_background)

    def _capture_resize_anchor(self) -> tuple[int, float] | None:
        if not self._items:
            return None
        viewport_height = max(1, self.viewport().height())
        item = self.itemAt(self.viewport().rect().center())
        if item is None:
            item = self.itemAt(QPoint(4, 4))
        if item is None:
            return None
        track_id = item.data(Qt.ItemDataRole.UserRole)
        if track_id is None:
            return None
        rect = self.visualItemRect(item)
        if not rect.isValid():
            return None
        return (
            int(track_id),
            rect.center().y() - viewport_height / 2.0,
        )

    def _restore_resize_anchor(
        self, anchor: tuple[int, float]
    ) -> None:
        track_id, offset = anchor
        item = self._items.get(track_id)
        if item is None:
            return
        rect = self.visualItemRect(item)
        if not rect.isValid():
            return
        viewport_height = max(1, self.viewport().height())
        new_offset = rect.center().y() - viewport_height / 2.0
        bar = self.verticalScrollBar()
        target = int(round(bar.value() + new_offset - offset))
        target = max(bar.minimum(), min(bar.maximum(), target))
        bar.setValue(target)

    def resizeEvent(self, event) -> None:  # noqa: N802, ANN001
        if not self._resizing:
            self._resize_anchor = self._capture_resize_anchor()
        super().resizeEvent(event)
        self._resizing = True
        if self._min_columns > 1:
            # Не даём Qt перекладывать элементы на каждом пикселе ресайза.
            self.setResizeMode(QListWidget.ResizeMode.Fixed)
        self._resize_idle_timer.start()

    def refresh_visible(self) -> None:
        """Принудительно пересчитывает видимые строки после смены вида."""
        self._resizing = False
        self._finish_resize()

    def _finish_resize(self) -> None:
        self._resizing = False
        anchor = self._resize_anchor
        self._resize_anchor = None
        if self._min_columns > 1:
            self.setResizeMode(QListWidget.ResizeMode.Adjust)
            self._update_columns()
            self._last_grid_size = QSize()
            self._sync_grid()
        if anchor is not None:
            self._restore_resize_anchor(anchor)
        self._materialize_visible()

    def showEvent(self, event) -> None:  # noqa: N802, ANN001
        super().showEvent(event)
        self._apply_viewport_background()
        self._resizing = False
        self._finish_resize()
        self._schedule_materialize()
        QTimer.singleShot(0, self._after_show)

    def _after_show(self) -> None:
        if not self.isVisible():
            return
        self._finish_resize()
        self._maybe_load_more(self.verticalScrollBar().value())

    @property
    def tracks(self) -> list[Track]:
        return self._tracks

    def index_of(self, track_id: int) -> int:
        for index, track in enumerate(self._tracks):
            try:
                if int(track.id) == int(track_id):
                    return index
            except (TypeError, ValueError):
                continue
        return -1

    def set_tracks(
        self, tracks: Iterable[Track], liked: Callable[[int], bool]
    ) -> None:
        self.clear()
        self._reset_state()
        self.append_tracks(tracks, liked)

    def _reset_state(self) -> None:
        self._rows.clear()
        self._tracks = []
        self._track_by_id.clear()
        self._items.clear()
        self._index.clear()
        self._liked_state.clear()
        self._loading_ids.clear()
        self._downloading.clear()
        self._cover_tracks.clear()

    def set_external_view(self, top: int, height: int) -> None:
        """Виртуализация списка внутри внешней прокрутки (альбом)."""
        view = (int(top), max(1, int(height)))
        if view == self._external_view:
            return
        self._external_view = view
        self._schedule_materialize()

    def _schedule_materialize(self) -> None:
        if not self._materialize_timer.isActive():
            self._materialize_timer.start()

    def _number_for(self, track_id: int) -> int:
        index = self._index.get(track_id, 0)
        total = len(self._tracks)
        return index + 1 if self._number_from_start else total - index

    def _build_row(self, track_id: int) -> TrackRow | None:
        item = self._items.get(track_id)
        track = self._track_by_id.get(track_id)
        if item is None or track is None or track_id in self._rows:
            return self._rows.get(track_id)
        liked = self._liked_state.get(track_id)
        if liked is None and self._liked_callback is not None:
            liked = self._liked_callback(track_id)
        row = TrackRow(
            track,
            self._loader,
            bool(liked),
            self._number_for(track_id),
            self._large and self._columns == 1,
            show_cover=self._show_cover,
            show_meta=self._show_meta,
            show_number=self._show_number,
            show_bookmark=self._show_bookmark,
            bookmarked=track_id in self._bookmarked_ids,
            left_margin=self._content_left,
            show_actions=self._show_actions,
        )
        row.playRequested.connect(
            lambda row=row: self.playRequested.emit(row.track)
        )
        row.likeRequested.connect(
            lambda value, row=row: self.likeRequested.emit(
                row.track, value
            )
        )
        row.bookmarkRequested.connect(
            lambda value, row=row: self.bookmarkRequested.emit(
                row.track, value
            )
        )
        row.downloadRequested.connect(
            lambda row=row: self.downloadRequested.emit(
                row.track, row
            )
        )
        row.duration_label.setVisible(self._columns <= 1)
        row.set_likes_enabled(self._likes_enabled)
        row.set_likes_visible(self._likes_visible)
        if track_id in self._downloaded_ids:
            row.set_downloaded(True)
        download_state = self._downloading.get(track_id)
        if download_state is not None and track_id not in self._downloaded_ids:
            row.set_downloading(download_state[0], download_state[1])
        if track_id in self._loading_ids:
            row.set_loading(True)
        row.set_current(track_id == self._current_id)
        row.set_playing(track_id == self._current_id and self._playing)
        source = self._cover_tracks.get(track_id)
        if source is not None:
            url = cover_url(source, row._cover_size)
            if url:
                row.cover.set_url(url, row._cover_size)
        self.setItemWidget(item, row)
        self._rows[track_id] = row
        return row

    def _release_row(self, track_id: int) -> None:
        row = self._rows.pop(track_id, None)
        item = self._items.get(track_id)
        if item is not None:
            self.setItemWidget(item, None)
        if row is not None:
            row.hide()
            row.deleteLater()

    def _materialize_visible(self) -> None:
        if self._resizing or self.count() == 0:
            return
        columns = max(1, self._columns)
        row_height = self.gridSize().height() or self._row_height
        if row_height <= 0:
            return
        bar = self.verticalScrollBar()
        if self._external_view is None:
            scroll_top = bar.value()
            viewport_height = max(
                1, self.viewport().height() or self.height()
            )
        else:
            scroll_top, viewport_height = self._external_view
        margin = max(240, viewport_height // 2)
        top = scroll_top - margin
        bottom = scroll_top + viewport_height + margin
        first_row = max(0, top // row_height - 1)
        total_rows = (self.count() + columns - 1) // columns
        last_row = min(
            total_rows - 1, bottom // row_height + 1
        )
        first = first_row * columns
        last = min(self.count() - 1, (last_row + 1) * columns - 1)
        needed: set[int] = set()
        for index in range(first, last + 1):
            item = self.item(index)
            if item is None:
                continue
            track_id = item.data(Qt.ItemDataRole.UserRole)
            if track_id is not None:
                needed.add(int(track_id))
        if not needed:
            for index in range(min(self.count(), 60)):
                track_id = self.item(index).data(Qt.ItemDataRole.UserRole)
                if track_id is not None:
                    needed.add(int(track_id))
        if not self._resizing:
            for track_id in list(self._rows):
                if track_id not in needed:
                    self._release_row(track_id)

        missing = [
            track_id for track_id in needed
            if track_id not in self._rows
        ]
        if not missing:
            return

        center_index = (
            (scroll_top + viewport_height / 2.0)
            / row_height
            * columns
        )
        visible_first = (
            (max(0, scroll_top) // row_height) * columns
        )
        visible_last = (
            (
                (max(0, scroll_top) + viewport_height - 1)
                // row_height
                + 1
            )
            * columns
            - 1
        )

        def priority(track_id: int) -> tuple[int, float, int]:
            index = self._index.get(track_id, 0)
            visible = visible_first <= index <= visible_last
            return (
                0 if visible else 1,
                abs(index - center_index),
                index,
            )

        missing.sort(key=priority)
        deadline = (
            time.perf_counter() + self.MATERIALIZE_BUDGET_MS / 1000.0
        )
        built = 0
        for track_id in missing:
            if track_id in self._rows:
                continue
            self._build_row(track_id)
            built += 1
            if (
                built >= self.MATERIALIZE_MAX_ROWS
                or time.perf_counter() >= deadline
            ):
                break
        if any(
            track_id not in self._rows for track_id in needed
        ):
            if not self._materialize_timer.isActive():
                self._materialize_timer.start()

    def _add_item(self, track: Track, first: bool = False) -> None:
        track_id = int(track.id)
        if track_id in self._track_by_id:
            return
        item = QListWidgetItem()
        item.setData(Qt.ItemDataRole.UserRole, track_id)
        item.setSizeHint(self._item_size(self._row_height))
        if first:
            self.insertItem(0, item)
            self._tracks.insert(0, track)
        else:
            self.addItem(item)
            self._tracks.append(track)
        self._items[track_id] = item
        self._track_by_id[track_id] = track

    def append_tracks(
        self, tracks: Iterable[Track], liked: Callable[[int], bool]
    ) -> None:
        self._liked_callback = liked
        for track in tracks:
            try:
                int(track.id)
            except (TypeError, ValueError):
                continue
            self._add_item(track)
        self._renumber()
        self._refresh_playback()
        self._sync_grid()
        self._materialize_visible()
        QTimer.singleShot(
            0,
            lambda: self._maybe_load_more(
                self.verticalScrollBar().value()
            ),
        )

    def prepend_track(self, track: Track, liked: Callable[[int], bool]) -> None:
        try:
            track_id = int(track.id)
        except (TypeError, ValueError):
            return
        if track_id in self._track_by_id:
            return
        self._liked_callback = liked
        self._add_item(track, first=True)
        self._renumber()
        self._refresh_playback()
        self._sync_grid()
        self._materialize_visible()

    def contains(self, track_id: int) -> bool:
        return int(track_id) in self._track_by_id

    def remove_track(self, track_id: int) -> None:
        track_id = int(track_id)
        item = self._items.pop(track_id, None)
        row = self._rows.pop(track_id, None)
        self._track_by_id.pop(track_id, None)
        if item is not None:
            self.setItemWidget(item, None)
            index = self.row(item)
            if index >= 0:
                self.takeItem(index)
        if row is not None:
            row.hide()
            row.deleteLater()
        self._tracks = [
            track for track in self._tracks if int(track.id) != track_id
        ]
        self._liked_state.pop(track_id, None)
        self._loading_ids.discard(track_id)
        self._downloading.pop(track_id, None)
        self._cover_tracks.pop(track_id, None)
        self._renumber()
        self._schedule_materialize()

        self._renumber()

    def _renumber(self) -> None:
        total = len(self._tracks)
        self._index = {
            int(track.id): index
            for index, track in enumerate(self._tracks)
        }
        for track_id, row in self._rows.items():
            index = self._index.get(int(track_id), 0)
            number = (
                index + 1 if self._number_from_start else total - index
            )
            row.set_number(number)

    def row_for(self, track_id: int) -> TrackRow | None:
        track_id = int(track_id)
        row = self._rows.get(track_id)
        if row is not None:
            return row
        return self._build_row(track_id)

    def set_liked(self, track_id: int, liked: bool) -> None:
        track_id = int(track_id)
        self._liked_state[track_id] = bool(liked)
        row = self._rows.get(track_id)
        if row is not None:
            row.set_liked(liked)
            # Принудительно перерисовываем кнопку: set_liked может
            # ничего не изменить, если состояние строки уже совпадает.
            if row.like_button is not None:
                row.like_button.set_on(liked)
                row.like_button.update()

    def set_bookmarked_ids(self, ids: Iterable[int]) -> None:
        self._bookmarked_ids = {int(value) for value in (ids or [])}
        for track_id, row in self._rows.items():
            row.set_bookmarked(track_id in self._bookmarked_ids)

    def set_bookmarked(self, track_id: int, bookmarked: bool) -> None:
        track_id = int(track_id)
        if bookmarked:
            self._bookmarked_ids.add(track_id)
        else:
            self._bookmarked_ids.discard(track_id)
        row = self._rows.get(track_id)
        if row is not None:
            row.set_bookmarked(bookmarked)

    def set_likes_enabled(self, enabled: bool) -> None:
        self._likes_enabled = bool(enabled)
        for row in self._rows.values():
            row.set_likes_enabled(self._likes_enabled)

    def set_likes_visible(self, visible: bool) -> None:
        self._likes_visible = bool(visible)
        for row in self._rows.values():
            row.set_likes_visible(self._likes_visible)

    def set_playing(self, track_id: int | None) -> None:
        self._current_id = None if track_id is None else int(track_id)
        self._refresh_playback()

    def set_play_state(self, playing: bool) -> None:
        self._playing = bool(playing)
        self._refresh_playback()

    def fit_to_content(self) -> None:
        """Высота списка по числу рядов — для внешней прокрутки."""
        columns = max(1, self._columns)
        rows = (self.count() + columns - 1) // columns
        height = rows * self._row_height + 4
        self.setFixedHeight(max(0, height))

    def _refresh_playback(self) -> None:
        for track_id, row in self._rows.items():
            current = track_id == self._current_id
            row.set_current(current)
            row.set_playing(current and self._playing)

    def _apply_scroll_anim(self, value) -> None:  # noqa: ANN001
        self.verticalScrollBar().setValue(int(value))

    def prepare_for_focus(self) -> None:
        """Фиксирует раскладку списка перед центрированием трека."""
        self._resize_idle_timer.stop()
        self._resize_anchor = None
        self._resizing = False
        self._finish_resize()

    def prepare_visible(self) -> None:
        """Достраивает все видимые строки списка до показа."""
        self._materialize_timer.stop()
        for _ in range(128):
            before = len(self._rows)
            self._materialize_visible()
            self._materialize_timer.stop()
            if len(self._rows) == before:
                break

    def scroll_to_track(
        self, track_id: int, animated: bool | None = True
    ) -> bool:
        item = self._items.get(int(track_id))
        if item is None:
            return False
        # Программный фокус важнее отложенного восстановления якоря
        # после ресайза/показа окна.
        self._resize_anchor = None
        bar = self.verticalScrollBar()
        if bar.maximum() <= 0:
            return True
        rect = self.visualItemRect(item)
        target = bar.value() + rect.center().y() - self.viewport().height() // 2
        target = max(bar.minimum(), min(bar.maximum(), target))
        if animated is None:
            # Рядом (одна строка) — плавно, далеко — сразу.
            row = max(1, int(self._row_height))
            animated = abs(target - bar.value()) <= row * 1.5
        if (
            self._scroll_anim.state() == QAbstractAnimation.State.Running
            and abs(float(self._scroll_anim.endValue()) - target) < 2
        ):
            return True
        self._scroll_anim.stop()
        if hasattr(self, "_wheel_scroller"):
            self._wheel_scroller.stop()
        if not animated or abs(target - bar.value()) < 2:
            bar.setValue(target)
            return True
        self._scroll_anim.setStartValue(bar.value())
        self._scroll_anim.setEndValue(target)
        self._scroll_anim.start()
        return True

    def set_loading(self, track_id: int | None, loading: bool) -> None:
        if track_id is None:
            return
        track_id = int(track_id)
        if loading:
            self._loading_ids.add(track_id)
        else:
            self._loading_ids.discard(track_id)
        row = self._rows.get(track_id)
        if row is not None:
            row.set_loading(loading)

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
            self._downloading[track_id] = (True, progress)
        else:
            self._downloading.pop(track_id, None)
        row = self._rows.get(track_id)
        if row is not None:
            row.set_downloading(downloading, progress)

    def set_download_progress(self, track_id: int, percent: int) -> None:
        track_id = int(track_id)
        self._downloading[track_id] = (True, int(percent))
        row = self._rows.get(track_id)
        if row is not None:
            row.set_download_progress(percent)

    def mark_downloaded(self, track_id: int) -> None:
        track_id = int(track_id)
        self._downloaded_ids.add(track_id)
        self._downloading.pop(track_id, None)
        row = self._rows.get(track_id)
        if row is not None:
            row.mark_downloaded()
            if row.download_button is not None:
                row.download_button.set_on(True)
                row.download_button.update()

    def set_downloaded_ids(self, ids: Iterable[int]) -> None:
        self._downloaded_ids = {int(value) for value in ids}
        for track_id in self._downloaded_ids:
            self._downloading.pop(track_id, None)
        for track_id, row in self._rows.items():
            row.set_downloaded(track_id in self._downloaded_ids)

    def is_downloaded(self, track_id: int) -> bool:
        return int(track_id) in self._downloaded_ids

    def refresh_covers(self, tracks: Iterable[Track]) -> None:
        """Обновляет обложки существующих строк, например офлайн-версиями."""
        for track in tracks:
            try:
                track_id = int(track.id)
            except (TypeError, ValueError):
                continue
            self._cover_tracks[track_id] = track
            row = self._rows.get(track_id)
            if row is None:
                continue
            url = cover_url(track, row._cover_size)
            if url:
                row.cover.set_url(url, row._cover_size)

    def reset_download(self, track_id: int) -> None:
        track_id = int(track_id)
        self._downloading.pop(track_id, None)
        row = self._rows.get(track_id)
        if row is not None:
            row.reset_download()

    def clear_tracks(self) -> None:
        self.clear()
        self._reset_state()
        self._liked_callback = None


class FlowLayout(QLayout):
    """Раскладывает карточки в строки и переносит их по ширине."""

    def __init__(
        self,
        parent: QWidget | None = None,
        margin: int = 0,
        spacing: int = 8,
    ) -> None:
        super().__init__(parent)
        self._items: list[QLayoutItem] = []
        self._spacing = int(spacing)
        self.setContentsMargins(margin, margin, margin, margin)

    def addItem(self, item: QLayoutItem) -> None:  # noqa: N802
        self._items.append(item)

    def count(self) -> int:
        return len(self._items)

    def itemAt(self, index: int) -> QLayoutItem | None:  # noqa: N802
        if 0 <= index < len(self._items):
            return self._items[index]
        return None

    def takeAt(self, index: int) -> QLayoutItem | None:  # noqa: N802
        if 0 <= index < len(self._items):
            return self._items.pop(index)
        return None

    def expandingDirections(self) -> Qt.Orientations:  # noqa: N802
        return Qt.Orientations()

    def hasHeightForWidth(self) -> bool:  # noqa: N802
        return True

    def heightForWidth(self, width: int) -> int:  # noqa: N802
        return self._do_layout(QRect(0, 0, width, 0), test_only=True)

    def setGeometry(self, rect: QRect) -> None:  # noqa: N802
        super().setGeometry(rect)
        self._do_layout(rect, test_only=False)

    def sizeHint(self) -> QSize:  # noqa: N802
        return self.minimumSize()

    def minimumSize(self) -> QSize:  # noqa: N802
        size = QSize()
        for item in self._items:
            size = size.expandedTo(item.minimumSize())
        margins = self.contentsMargins()
        size += QSize(
            margins.left() + margins.right(),
            margins.top() + margins.bottom(),
        )
        return size

    def _do_layout(self, rect: QRect, test_only: bool) -> int:
        margins = self.contentsMargins()
        effective = rect.adjusted(
            margins.left(), margins.top(), -margins.right(), -margins.bottom()
        )
        x = effective.x()
        y = effective.y()
        line_height = 0
        for item in self._items:
            hint = item.sizeHint()
            next_x = x + hint.width() + self._spacing
            if next_x - self._spacing > effective.right() + 1 and line_height > 0:
                x = effective.x()
                y = y + line_height + self._spacing
                next_x = x + hint.width() + self._spacing
                line_height = 0
            if not test_only:
                item.setGeometry(QRect(QPoint(x, y), hint))
            x = next_x
            line_height = max(line_height, hint.height())
        return y + line_height - rect.y() + margins.bottom()


LAZY_TILE_MIN = 150
LAZY_TILE_TARGET = 220
LAZY_OVERSCAN_ROWS = 2
LAZY_MATERIALIZE_BUDGET_MS = 7.0
LAZY_MATERIALIZE_MAX_CARDS = 8
LAZY_TILE_MAX = 420

TILE_SIZE_PRESETS = (160, 190, 220, 280, 360)
TILE_LAYOUT_MIN = 120


def resolved_tile_metrics(
    width: int,
    target: int = LAZY_TILE_TARGET,
    *,
    gap: int = 14,
    min_tile: int = TILE_LAYOUT_MIN,
) -> tuple[int, int]:
    """Раскладывает ряд так, чтобы все пресеты были разными.

    Плитки снова заполняют ширину и оставляют только обычные боковые
    отступы. Размер пресета влияет на число колонок, но соседние
    пресеты принудительно получают разное число колонок — поэтому
    «Очень маленькие» и «Маленькие» больше не выглядят одинаково.
    """
    width = max(0, int(width))
    target = max(
        TILE_SIZE_PRESETS[0],
        min(TILE_SIZE_PRESETS[-1], int(target)),
    )
    if width <= 0:
        return 1, target
    rank = min(
        range(len(TILE_SIZE_PRESETS)),
        key=lambda index: abs(TILE_SIZE_PRESETS[index] - target),
    )
    available_columns = max(
        1, (width + gap) // (min_tile + gap)
    )
    ideals = [
        max(1, int(round((width + gap) / (preset + gap))))
        for preset in TILE_SIZE_PRESETS
    ]
    # Пяти пресетам нужно пять разных чисел колонок. Идём от самого
    # крупного пресета к мелкому, оставляя каждому предыдущему хотя бы
    # на одну колонку больше — иначе соседние размеры снова совпадут.
    count = len(TILE_SIZE_PRESETS)
    columns_for_preset = [1] * count
    last = count - 1
    columns_for_preset[last] = max(
        1,
        min(ideals[last], max(1, available_columns - last)),
    )
    for index in range(last - 1, -1, -1):
        upper = max(1, available_columns - index)
        preferred = max(
            columns_for_preset[index + 1] + 1,
            min(ideals[index], upper),
        )
        columns_for_preset[index] = max(1, min(preferred, upper))
    columns = max(1, columns_for_preset[rank])
    tile_width = max(
        1, (width - gap * (columns - 1)) // columns
    )
    return columns, tile_width


def lazy_tile_metrics(
    width: int, target: int = LAZY_TILE_TARGET
) -> tuple[int, int]:
    """Сетка плиток «Звёзд» и «Проводника»."""
    return resolved_tile_metrics(width, target, gap=14)


class LazyTileGrid(QWidget):
    """Сетка плиток, которая создаёт только видимые карточки."""

    def __init__(
        self,
        parent: QWidget | None = None,
        *,
        left_inset: int = 12,
        right_inset: int = 8,
        gap: int = 14,
        top_inset: int = 0,
        bottom_inset: int = 8,
        scroll_name: str = "lazyScroll",
        content_name: str = "lazyScrollContent",
        always_on: bool = True,
        columns_override: int | None = None,
        fixed_tile_height: int | None = None,
    ) -> None:
        super().__init__(parent)
        self._left = int(left_inset)
        self._right = int(right_inset)
        self._gap = int(gap)
        self._top = int(top_inset)
        self._bottom = int(bottom_inset)
        self._items: list[object] = []
        self._factory: Callable[[object, QWidget], QWidget] | None = None
        self._cards: dict[int, QWidget] = {}
        self._columns = 1
        self._tile_target = LAZY_TILE_TARGET
        self._tile_width = LAZY_TILE_TARGET
        self._tile_height = LAZY_TILE_TARGET + 74
        self._columns_override = columns_override
        self._fixed_tile_height = fixed_tile_height
        self._anchor_token = 0
        self._content_token = 0
        self._scroll_anim = FrameAnimation(self)
        self._scroll_anim.setDuration(280)
        self._scroll_anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        self._scroll_anim.valueChanged.connect(self._apply_scroll_anim)
        self._layout_timer = QTimer(self)
        self._layout_timer.setSingleShot(True)
        self._layout_timer.setInterval(30)
        self._layout_timer.timeout.connect(self._relayout)
        self._materialize_timer = QTimer(self)
        self._materialize_timer.setSingleShot(True)
        self._materialize_timer.setInterval(8)
        self._materialize_timer.timeout.connect(self._materialize)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        self.scroll = QScrollArea(self)
        self.scroll.setObjectName(scroll_name)
        self.scroll.setWidgetResizable(True)
        self.scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.scroll.setHorizontalScrollBarPolicy(
            Qt.ScrollBarPolicy.ScrollBarAlwaysOff
        )
        self.scroll.setVerticalScrollBarPolicy(
            Qt.ScrollBarPolicy.ScrollBarAlwaysOn
            if always_on
            else Qt.ScrollBarPolicy.ScrollBarAsNeeded
        )
        self.scroll.setVerticalScrollBar(RoundedScrollBar(self.scroll))
        # Непрозрачный viewport позволяет Qt сдвигать уже нарисованную
        # область и перерисовывать только открывшуюся полосу.
        self.scroll.setAttribute(
            Qt.WidgetAttribute.WA_TranslucentBackground, False
        )
        self.scroll.viewport().setAutoFillBackground(True)
        self.scroll.viewport().setBackgroundRole(
            QPalette.ColorRole.Window
        )
        self.scroll.viewport().setAttribute(
            Qt.WidgetAttribute.WA_OpaquePaintEvent, True
        )
        self.content = QWidget(self.scroll)
        self.content.setObjectName(content_name)
        self.content.setAttribute(
            Qt.WidgetAttribute.WA_TranslucentBackground, False
        )
        self.content.setAutoFillBackground(True)
        self.content.setBackgroundRole(QPalette.ColorRole.Window)
        self.scroll.setWidget(self.content)
        self._wheel_scroller = SmoothWheelScroller(self.scroll, 96)
        self.scroll.viewport().installEventFilter(self)
        layout.addWidget(self.scroll, 1)
        self.scroll.verticalScrollBar().valueChanged.connect(
            self._schedule_materialize
        )

    @property
    def count(self) -> int:
        return len(self._items)

    @property
    def cards(self) -> dict[int, QWidget]:
        return self._cards

    def materialized_cards(self) -> list[QWidget]:
        return list(self._cards.values())

    def set_items(
        self,
        items: Iterable[object],
        factory: Callable[[object, QWidget], QWidget] | None = None,
        *,
        reset_scroll: bool = True,
    ) -> None:
        self._content_token += 1
        token = self._content_token
        self.setUpdatesEnabled(False)
        try:
            self._release_all()
            self._items = list(items)
            if factory is not None:
                self._factory = factory
            if reset_scroll:
                self.scroll.verticalScrollBar().setValue(0)
            self._relayout(force=True)
            self._materialize()
        finally:
            QTimer.singleShot(
                0, lambda token=token: self._finish_content_update(token)
            )
        QTimer.singleShot(0, self._materialize)

    def _finish_content_update(self, token: int) -> None:
        if token != self._content_token:
            return
        self.setUpdatesEnabled(True)
        self.content.update()
        self.scroll.viewport().update()
        self.update()

    def clear(self) -> None:
        self.set_items([], None)

    def set_tile_target(self, target: int) -> None:
        target = max(LAZY_TILE_MIN, min(LAZY_TILE_MAX, int(target)))
        if target == self._tile_target:
            return
        self._tile_target = target
        self._relayout(force=True)

    def set_columns_override(
        self, columns: int | None
    ) -> None:
        columns = None if columns is None else max(1, int(columns))
        if columns == self._columns_override:
            return
        self._columns_override = columns
        self._relayout(force=True)

    def set_fixed_tile_height(self, height: int | None) -> None:
        height = None if height is None else max(1, int(height))
        if height == self._fixed_tile_height:
            return
        self._fixed_tile_height = height
        self._relayout(force=True)

    def _apply_scroll_anim(self, value) -> None:  # noqa: ANN001
        self.scroll.verticalScrollBar().setValue(int(value))

    def scroll_to_index(
        self, index: int, animated: bool | None = True
    ) -> None:
        if not self._items:
            return
        # Программная прокрутка отменяет отложенное восстановление
        # якоря: иначе relayout после showEvent вернёт старую позицию.
        self._anchor_token += 1
        index = max(0, min(len(self._items) - 1, int(index)))
        row = index // max(1, self._columns)
        bar = self.scroll.verticalScrollBar()
        viewport = self.scroll.viewport().height()
        target = (
            self._top
            + row * (self._tile_height + self._gap)
            - max(0, (viewport - self._tile_height) // 2)
        )
        target = max(bar.minimum(), min(bar.maximum(), target))
        if animated is None:
            pitch = max(1, self._tile_height + self._gap)
            animated = abs(target - bar.value()) <= pitch * 1.5
        self._scroll_anim.stop()
        self._wheel_scroller.stop()
        if not animated or abs(target - bar.value()) < 2:
            bar.setValue(target)
        else:
            self._scroll_anim.setStartValue(bar.value())
            self._scroll_anim.setEndValue(target)
            self._scroll_anim.start()
        self._schedule_materialize()

    def _release_all(self) -> None:
        for index in list(self._cards):
            self._release_card(index)

    def _release_card(self, index: int) -> None:
        card = self._cards.pop(index, None)
        if card is None:
            return
        card.hide()
        card.deleteLater()

    def _capture_anchor(self) -> tuple[int, float] | None:
        """Запоминает плитку в центре экрана перед пересборкой сетки."""
        if not self._items or self._columns <= 0:
            return None
        viewport_height = max(
            1, self.scroll.viewport().height() or self.height()
        )
        pitch = self._tile_height + self._gap
        if pitch <= 0:
            return None
        bar = self.scroll.verticalScrollBar()
        center = bar.value() + viewport_height / 2.0
        total_rows = (
            len(self._items) + self._columns - 1
        ) // self._columns
        row = max(
            0,
            min(
                total_rows - 1,
                int((center - self._top) // pitch),
            ),
        )
        index = min(
            len(self._items) - 1,
            row * self._columns + self._columns // 2,
        )
        anchor_top = (
            self._top + (index // self._columns) * pitch
        )
        return index, anchor_top - center

    def _restore_anchor(self, anchor: tuple[int, float]) -> None:
        index, offset = anchor
        token = self._anchor_token

        def apply() -> None:
            if token != self._anchor_token:
                return
            if index >= len(self._items):
                return
            viewport_height = max(
                1, self.scroll.viewport().height() or self.height()
            )
            pitch = self._tile_height + self._gap
            row = index // max(1, self._columns)
            anchor_top = self._top + row * pitch
            target = int(
                round(anchor_top - offset - viewport_height / 2.0)
            )
            bar = self.scroll.verticalScrollBar()
            target = max(bar.minimum(), min(bar.maximum(), target))
            bar.setValue(target)

        QTimer.singleShot(0, apply)

    def _relayout(self, force: bool = False) -> None:
        viewport = self.scroll.viewport().width() or self.width()
        available = max(0, viewport - self._left - self._right)
        if self._columns_override is not None:
            columns = max(1, self._columns_override)
            tile_width = max(
                1,
                (available - self._gap * (columns - 1)) // columns,
            )
        else:
            columns, tile_width = lazy_tile_metrics(
                available, self._tile_target
            )
        tile_height = self._fixed_tile_height or (tile_width + 74)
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
                self._size_card(card)
                self._place_card(index, card)
        rows = (
            0
            if not self._items
            else (len(self._items) + columns - 1) // columns
        )
        height = 0
        if rows:
            height = (
                self._top
                + rows * tile_height
                + max(0, rows - 1) * self._gap
                + self._bottom
            )
        self.content.setMinimumHeight(height)
        self.content.updateGeometry()
        if anchor is not None:
            self._restore_anchor(anchor)
        self._materialize()

    def _size_card(self, card: QWidget) -> None:
        setter = getattr(card, "set_tile_width", None)
        if callable(setter):
            setter(self._tile_width)
        card.setFixedHeight(self._tile_height)

    def _place_card(self, index: int, card: QWidget) -> None:
        row = index // self._columns
        column = index % self._columns
        card.move(
            self._left + column * (self._tile_width + self._gap),
            self._top + row * (self._tile_height + self._gap),
        )
        card.show()

    def _schedule_materialize(self, _value: int = 0) -> None:
        if not self._materialize_timer.isActive():
            self._materialize_timer.start()

    def _materialize(self) -> None:
        if not self._items or self._factory is None:
            self._release_all()
            return
        bar = self.scroll.verticalScrollBar()
        viewport_height = max(
            1, self.scroll.viewport().height() or self.height()
        )
        pitch = max(1, self._tile_height + self._gap)
        top = max(0, bar.value())
        bottom = top + viewport_height
        columns = max(1, self._columns)
        total_rows = (len(self._items) + columns - 1) // columns
        first_visible = min(
            total_rows - 1, max(0, (top - self._top) // pitch)
        )
        last_visible = min(
            total_rows - 1,
            max(first_visible, (bottom - 1 - self._top) // pitch),
        )
        first_row = max(0, first_visible - LAZY_OVERSCAN_ROWS)
        last_row = min(
            total_rows - 1, last_visible + LAZY_OVERSCAN_ROWS
        )
        first = first_row * columns
        last = min(
            len(self._items) - 1,
            (last_row + 1) * columns - 1,
        )
        needed = set(range(first, last + 1))
        if not needed:
            needed = set(range(min(len(self._items), 36)))
        for index in list(self._cards):
            if index not in needed:
                self._release_card(index)

        missing = [index for index in needed if index not in self._cards]
        if not missing:
            return
        center_row = (first_visible + last_visible) / 2.0

        def priority(index: int) -> tuple[int, float, int]:
            row = index // columns
            visible = first_visible <= row <= last_visible
            return (0 if visible else 1, abs(row - center_row), index)

        missing.sort(key=priority)
        deadline = (
            time.perf_counter() + LAZY_MATERIALIZE_BUDGET_MS / 1000.0
        )
        built = 0
        for index in missing:
            if index in self._cards:
                continue
            self._build_card(index)
            built += 1
            if (
                built >= LAZY_MATERIALIZE_MAX_CARDS
                or time.perf_counter() >= deadline
            ):
                break
        if any(index not in self._cards for index in needed):
            if not self._materialize_timer.isActive():
                self._materialize_timer.start()

    def _build_card(self, index: int) -> None:
        assert self._factory is not None
        card = self._factory(self._items[index], self.content)
        if card is None:
            return
        self._size_card(card)
        self._place_card(index, card)
        self._cards[index] = card

    def showEvent(self, event) -> None:  # noqa: N802, ANN001
        super().showEvent(event)
        self._relayout(force=True)
        QTimer.singleShot(0, self._materialize)

    def eventFilter(self, obj, event) -> bool:  # noqa: N802, ANN001
        if (
            obj is self.scroll.viewport()
            and event.type() == QEvent.Type.Resize
        ):
            self._layout_timer.start()
        return super().eventFilter(obj, event)

    def resizeEvent(self, event) -> None:  # noqa: N802, ANN001
        super().resizeEvent(event)
        self._layout_timer.start()


class SearchLineEdit(QLineEdit):
    """Поле поиска с крупной аккуратной кнопкой очистки."""

    def __init__(
        self,
        parent: QWidget | None = None,
        clear_size: int = 32,
        placeholder_left: bool = False,
    ) -> None:
        super().__init__(parent)
        self._placeholder = ""
        self._placeholder_left = bool(placeholder_left)
        self._text_bottom = 3 if self._placeholder_left else 4
        self._clear_size = max(12, int(clear_size))
        self.clear_button = RoundButton(
            "close",
            self._clear_size,
            "Очистить поиск",
            style="search_clear",
            parent=self,
        )
        self.clear_button.clicked.connect(self.clear)
        self.clear_button.hide()
        self.textChanged.connect(self._sync_clear)
        self.setTextMargins(0, 0, 0, self._text_bottom)
        self.setAlignment(
            Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter
        )

    def setPlaceholderText(self, text: str) -> None:  # noqa: N802
        self._placeholder = str(text or "")
        super().setPlaceholderText("")
        self.update()

    def _sync_clear(self, text: str) -> None:
        margin = self._clear_size + 12 if text else 0
        self.setTextMargins(0, 0, margin, self._text_bottom)
        self.clear_button.setVisible(bool(text))
        if text:
            self.clear_button.raise_()

    def paintEvent(self, event) -> None:  # noqa: N802, ANN001
        super().paintEvent(event)
        if self.text() or not self._placeholder:
            return
        painter = QPainter(self)
        painter.setFont(self.font())
        color = self.palette().color(QPalette.ColorRole.PlaceholderText)
        painter.setPen(color)
        metrics = painter.fontMetrics()
        rect = self.contentsRect()
        if self._placeholder_left:
            rect = rect.adjusted(26, 0, -14, 0)
            x = rect.left()
        else:
            rect = rect.adjusted(22, 0, -22, 0)
            x = rect.left() + (
                rect.width() - metrics.horizontalAdvance(self._placeholder)
            ) // 2
        # Та же базовая линия, что у введённого текста QLineEdit:
        # подсказка и реальный запрос должны стоять на одной высоте.
        y = rect.top() + (rect.height() - metrics.height() + 1) // 2
        y += metrics.ascent()
        y -= self.textMargins().bottom() // 2
        painter.drawText(QPointF(x, y), self._placeholder)
        painter.end()

    def resizeEvent(self, event) -> None:  # noqa: N802, ANN001
        super().resizeEvent(event)
        size = self.clear_button.width()
        self.clear_button.move(
            max(0, self.width() - size - 8),
            max(0, (self.height() - size) // 2),
        )
        self.clear_button.raise_()


class _LeftSubmenuPlacer(QObject):
    """Открывает подменю слева от родительского меню, не выходя за окно."""

    def __init__(
        self,
        submenu: QMenu,
        parent_menu: QMenu,
        action,
    ) -> None:
        super().__init__(submenu)
        self._submenu = submenu
        self._parent_menu = parent_menu
        self._action = action

    def eventFilter(self, watched, event) -> bool:  # noqa: ANN001, N802
        if watched is self._submenu and event.type() == QEvent.Type.Show:
            self._place()
        return False

    def _place(self) -> None:
        parent = self._parent_menu
        if not parent.isVisible():
            return
        origin = parent.mapToGlobal(QPoint(0, 0))
        action_rect = parent.actionGeometry(self._action)
        size = self._submenu.sizeHint()
        owner = parent.parentWidget()
        if owner is not None:
            window = owner.window()
            bounds = QRect(
                window.mapToGlobal(QPoint(0, 0)), window.size()
            ).adjusted(8, 8, -8, -8)
        else:
            screen = QApplication.primaryScreen()
            bounds = (
                screen.availableGeometry()
                if screen is not None
                else QRect(origin, parent.size())
            )
        x = origin.x() - size.width() + 2
        y = origin.y() + action_rect.top()
        x = max(
            bounds.left(),
            min(bounds.left() + bounds.width() - size.width(), x),
        )
        y = max(
            bounds.top(),
            min(bounds.top() + bounds.height() - size.height(), y),
        )
        self._submenu.move(x, y)


def make_popup_menu(parent: QWidget | None = None) -> QMenu:
    """Меню без системной рамки и квадратного фона по углам."""
    menu = QMenu(parent)
    menu.setWindowFlags(
        menu.windowFlags()
        | Qt.WindowType.FramelessWindowHint
        | Qt.WindowType.NoDropShadowWindowHint
    )
    menu.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
    return menu


TILE_SIZE_LABELS = {
    160: "Очень маленькие",
    190: "Маленькие",
    220: "Средние",
    280: "Крупные",
    360: "Очень крупные",
}


def add_tile_size_submenu(
    menu: QMenu,
    current: int,
    on_selected,  # noqa: ANN001
    *,
    title: str = "Размер обложки",
    open_left: bool = False,
) -> QMenu:
    """Подменю размера обложек с пятью фиксированными вариантами."""
    submenu = make_popup_menu(menu)
    submenu.setTitle(title)
    for size in TILE_SIZE_PRESETS:
        action = submenu.addAction(TILE_SIZE_LABELS[size])
        action.setCheckable(True)
        action.setChecked(int(current) == size)
        action.triggered.connect(
            lambda _checked=False, value=size: on_selected(value)
        )
    menu_action = menu.addMenu(submenu)
    if open_left:
        placer = _LeftSubmenuPlacer(submenu, menu, menu_action)
        submenu._left_placer = placer  # noqa: SLF001
        submenu.installEventFilter(placer)
    return submenu


class LocalSearchBar(QWidget):
    """Кнопка-лупа, раскрывающая строку локального поиска вправо."""

    textChanged = Signal(str)

    def __init__(
        self,
        parent: QWidget | None = None,
        placeholder: str = "Поиск...",
        width: int = 200,
    ) -> None:
        super().__init__(parent)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self._expanded = False
        self._progress = 0.0
        self._edit_width = max(0, int(width))
        self._edit_height = 36
        self._edit_gap = 6
        self.button = RoundButton(
            "search",
            42,
            "Поиск",
            style="bare",
            active_color="#FFDB4D",
            parent=self,
        )
        self.edit = SearchLineEdit(
            self, clear_size=16, placeholder_left=True
        )
        self.edit.setObjectName("localSearch")
        self.edit.setPlaceholderText(placeholder)
        self.edit.setFixedHeight(self._edit_height)
        self.edit.ensurePolished()
        self.edit.hide()
        self._sync_theme()
        self.edit.installEventFilter(self)
        app = QApplication.instance()
        if app is not None:
            app.installEventFilter(self)
        self.button.clicked.connect(self.toggle)
        self.edit.textChanged.connect(self.textChanged.emit)
        self._anim = FrameAnimation(self)
        self._anim.setDuration(180)
        self._anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        self._anim.valueChanged.connect(self._apply_progress)
        self._anim.finished.connect(self._on_anim_finished)
        self.setFixedSize(self.button.width(), self.button.height())

    def _sync_theme(self) -> None:
        light = is_light()
        self.button.set_active_color(
            "#E58A1F" if light else "#FFDB4D"
        )
        palette = self.edit.palette()
        color = QColor("#9A9AA4" if light else "#8C8C96")
        if palette.color(QPalette.ColorRole.PlaceholderText) != color:
            palette.setColor(QPalette.ColorRole.PlaceholderText, color)
            self.edit.setPalette(palette)

    @property
    def chrome_width(self) -> int:
        return self.button.width() + self._edit_gap

    def set_max_width(self, width: int) -> None:
        width = max(0, min(2000, int(width)))
        if width == self._edit_width:
            return
        self._edit_width = width
        if self._expanded:
            self._apply_progress(self._progress)

    def toggle(self) -> None:
        self.set_expanded(not self._expanded)

    def set_expanded(self, expanded: bool) -> None:
        expanded = bool(expanded)
        self._expanded = expanded
        self.button.set_active(expanded)
        if not expanded:
            self.edit.clear()
        self._anim.stop()
        self._anim.setStartValue(self._progress)
        self._anim.setEndValue(1.0 if expanded else 0.0)
        self._anim.start()

    def _on_anim_finished(self) -> None:
        if self._expanded:
            self.edit.setFocus()

    def _apply_progress(self, value) -> None:  # noqa: ANN001
        self._progress = max(0.0, min(1.0, float(value)))
        width = int(round(self._edit_width * self._progress))
        if width <= 0:
            self.edit.hide()
            self.setFixedWidth(self.button.width())
            return
        self.setFixedWidth(
            self.button.width() + self._edit_gap + width
        )
        # Слишком узкое поле Qt рисует квадратным: показываем его,
        # когда ширина уже позволяет скругление в половину высоты.
        if width < self._edit_height:
            self.edit.hide()
            return
        self.edit.setFixedWidth(width)
        self.edit.move(
            self.button.width() + self._edit_gap,
            max(0, (self.height() - self._edit_height) // 2),
        )
        self.edit.show()

    def showEvent(self, event) -> None:  # noqa: N802, ANN001
        self._sync_theme()
        super().showEvent(event)

    def changeEvent(self, event) -> None:  # noqa: N802, ANN001
        if event.type() in {
            QEvent.Type.PaletteChange,
            QEvent.Type.StyleChange,
        }:
            self._sync_theme()
        super().changeEvent(event)

    def eventFilter(self, obj, event) -> bool:  # noqa: N802, ANN001
        if (
            obj is self.edit
            and event.type() == QEvent.Type.KeyPress
            and event.key() == Qt.Key.Key_Escape
        ):
            self.set_expanded(False)
            return True
        if (
            self._expanded
            and event.type() == QEvent.Type.MouseButtonRelease
            and hasattr(event, "globalPosition")
        ):
            point = event.globalPosition().toPoint()
            if not self.rect().contains(self.mapFromGlobal(point)):
                if self.edit.text().strip():
                    # Пока в строке есть запрос, поиск не закрываем:
                    # очистить его можно только крестиком.
                    return super().eventFilter(obj, event)
                target = QApplication.widgetAt(point)
                if target is not None and (
                    isinstance(target, QScrollBar)
                    or (
                        target.parent() is not None
                        and isinstance(target.parent(), QScrollBar)
                    )
                ):
                    # Прокрутка не должна закрывать пустую строку.
                    return super().eventFilter(obj, event)
                # Сначала даём плитке/строке обработать клик, и только
                # затем плавно закрываем поиск.
                QTimer.singleShot(0, self._collapse_from_outside)
        return super().eventFilter(obj, event)

    def _collapse_from_outside(self) -> None:
        if self._expanded:
            self.set_expanded(False)


class EmptyState(QWidget):
    def __init__(
        self,
        glyph: str = "♪",
        title: str = "Пока пусто",
        subtitle: str = "",
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(24, 24, 24, 24)
        layout.setSpacing(8)
        layout.addStretch(1)

        glyph_label = QLabel(glyph, self)
        glyph_label.setObjectName("emptyGlyph")
        glyph_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.addWidget(glyph_label)

        self.title_label = QLabel(title, self)
        self.title_label.setObjectName("emptyTitle")
        self.title_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.addWidget(self.title_label)

        self.subtitle_label = QLabel(subtitle, self)
        self.subtitle_label.setObjectName("emptySubtitle")
        self.subtitle_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.subtitle_label.setWordWrap(True)
        layout.addWidget(self.subtitle_label)
        layout.addStretch(1)

    def update_text(self, title: str, subtitle: str = "") -> None:
        self.title_label.setText(title)
        self.subtitle_label.setText(subtitle)


class IndicatorIconButton(QAbstractButton):
    """Маленькая иконка внутри плашки прогресса скачивания."""

    def __init__(
        self, mode: str = "pause", parent: QWidget | None = None
    ) -> None:
        super().__init__(parent)
        self._mode = mode
        self._hover = False
        self.setFixedSize(24, 24)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setAttribute(Qt.WidgetAttribute.WA_Hover, True)

    def set_mode(self, mode: str) -> None:
        if mode != self._mode:
            self._mode = mode
            self.update()

    def enterEvent(self, event) -> None:  # noqa: N802, ANN001
        self._hover = True
        self.update()
        super().enterEvent(event)

    def leaveEvent(self, event) -> None:  # noqa: N802, ANN001
        self._hover = False
        self.update()
        super().leaveEvent(event)

    def paintEvent(self, event) -> None:  # noqa: N802, ANN001
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        light = is_light()
        if self._mode == "close":
            if self._hover:
                fill = QColor("#FFDB4D")
                border = QColor("#FFDB4D")
                glyph = QColor("#17171C")
            else:
                fill = (
                    QColor(0, 0, 0, 18)
                    if light
                    else QColor(255, 255, 255, 18)
                )
                border = (
                    QColor(0, 0, 0, 28)
                    if light
                    else QColor(255, 255, 255, 30)
                )
                glyph = QColor("#3A3A44") if light else QColor("#D4D4DC")
            painter.setPen(QPen(border, 1))
            painter.setBrush(fill)
            painter.drawEllipse(QRectF(2.0, 2.0, 20.0, 20.0))
            pen = QPen(glyph, 1.6)
            pen.setCapStyle(Qt.PenCapStyle.RoundCap)
            painter.setPen(pen)
            painter.drawLine(QPointF(9.0, 9.0), QPointF(15.0, 15.0))
            painter.drawLine(QPointF(15.0, 9.0), QPointF(9.0, 15.0))
            painter.end()
            return
        if self._hover:
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(
                QColor(0, 0, 0, 14)
                if light
                else QColor(255, 255, 255, 20)
            )
            painter.drawEllipse(QRectF(1.0, 1.0, 22.0, 22.0))
        color = QColor("#17171C") if light else QColor("#F2F2F5")
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(color)
        if self._mode == "pause":
            painter.drawRoundedRect(QRectF(8.0, 7.0, 3.2, 10.0), 1.4, 1.4)
            painter.drawRoundedRect(QRectF(12.8, 7.0, 3.2, 10.0), 1.4, 1.4)
        else:
            painter.drawPolygon(
                QPolygonF(
                    [
                        QPointF(9.0, 6.8),
                        QPointF(17.4, 12.0),
                        QPointF(9.0, 17.2),
                    ]
                )
            )
        painter.end()


class DownloadIndicator(QWidget):
    """Плашка прогресса «Скачивание N из M» с паузой и отменой."""

    pauseToggled = Signal()
    cancelRequested = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("downloadIndicator")
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_NoSystemBackground, True)
        self._paused = False
        layout = QHBoxLayout(self)
        layout.setContentsMargins(10, 2, 7, 2)
        layout.setSpacing(7)
        self.pause_button = IndicatorIconButton("pause", self)
        self.cancel_button = IndicatorIconButton("close", self)
        self.label = QLabel("", self)
        self.label.setObjectName("downloadIndicatorLabel")
        layout.addWidget(
            self.pause_button, 0, Qt.AlignmentFlag.AlignVCenter
        )
        layout.addWidget(self.label, 1, Qt.AlignmentFlag.AlignVCenter)
        layout.addWidget(
            self.cancel_button, 0, Qt.AlignmentFlag.AlignVCenter
        )
        self.pause_button.clicked.connect(self.pauseToggled.emit)
        self.cancel_button.clicked.connect(self.cancelRequested.emit)
        self.hide()

    def set_progress(
        self, current: int, total: int, paused: bool = False
    ) -> None:
        self._paused = bool(paused)
        self.label.setText(f"Скачивание {current} из {total}")
        self.pause_button.set_mode("play" if paused else "pause")
        self.adjustSize()

    def paintEvent(self, event) -> None:  # noqa: N802, ANN001
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        light = is_light()
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(
            QColor(0, 0, 0, 12)
            if light
            else QColor(255, 255, 255, 18)
        )
        painter.drawRoundedRect(
            QRectF(0, 0, self.width(), self.height()), 15, 15
        )
        painter.end()


class Toast(QLabel):
    dismissed = Signal()

    def __init__(self, parent: QWidget) -> None:
        super().__init__(parent)
        self.setObjectName("toast")
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_NoSystemBackground, True)
        self.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.setWordWrap(False)
        self.hide()
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.timeout.connect(self.hide)

    def paintEvent(self, event) -> None:  # noqa: N802, ANN001
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        light = is_light()
        error = self.property("error") == "true"
        if error:
            color = (
                QColor(220, 70, 85, 24)
                if light
                else QColor(255, 100, 110, 30)
            )
        else:
            color = (
                QColor(0, 0, 0, 12)
                if light
                else QColor(255, 255, 255, 18)
            )
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(color)
        painter.drawRoundedRect(
            QRectF(0, 0, self.width(), self.height()), 15, 15
        )
        painter.end()
        super().paintEvent(event)

    def show_message(self, text: str, error: bool = False, timeout_ms: int = 4200) -> None:
        self.setText(text)
        self.setProperty("error", "true" if error else "false")
        restyle(self)
        self.adjustSize()
        self._reposition()
        self.show()
        self.raise_()
        self._timer.start(timeout_ms)

    def hideEvent(self, event) -> None:  # noqa: N802, ANN001
        super().hideEvent(event)
        self.dismissed.emit()

    def _reposition(self) -> None:
        parent = self.parentWidget()
        if parent is None:
            return
        x = max(16, parent.width() - self.width() - 28)
        y = max(16, parent.height() - self.height() - 118)
        self.move(x, y)


class TopToast(Toast):
    """Верхнее уведомление, которое можно закрыть нажатием."""

    def __init__(self, parent: QWidget) -> None:
        super().__init__(parent)
        self.setAttribute(
            Qt.WidgetAttribute.WA_TransparentForMouseEvents, False
        )
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setToolTip("Нажмите, чтобы скрыть")

    def _reposition(self) -> None:
        parent = self.parentWidget()
        if parent is None:
            return
        x = max(16, (parent.width() - self.width()) // 2)
        self.move(x, 14)

    def mousePressEvent(self, event) -> None:  # noqa: N802, ANN001
        if event.button() == Qt.MouseButton.LeftButton:
            self.hide()
            event.accept()
            return
        super().mousePressEvent(event)


class DownloadAllButton(QWidget):
    """Пилюля «Скачать всё» с заливкой окантовки по прогрессу."""

    clicked = Signal()

    def __init__(self, text: str = "Скачать всё", parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._text = text
        self._state = "idle"
        self._progress = 0.0
        self.setFixedSize(150, 32)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setAttribute(Qt.WidgetAttribute.WA_Hover, True)

    def set_state(self, state: str) -> None:
        self._state = state
        if state == "running":
            self._text = "Пауза"
        elif state == "paused":
            self._text = "Продолжить"
        else:
            self._text = "Скачать всё"
        self.update()

    def set_progress(self, value: float) -> None:
        self._progress = max(0.0, min(1.0, float(value)))
        self.update()

    def mousePressEvent(self, event) -> None:  # noqa: N802, ANN001
        if event.button() == Qt.MouseButton.LeftButton:
            event.accept()
            self.clicked.emit()
            return
        super().mousePressEvent(event)

    def paintEvent(self, event) -> None:  # noqa: N802, ANN001
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        light = is_light()
        rect = QRectF(1, 1, self.width() - 2, self.height() - 2)
        path = QPainterPath()
        path.addRoundedRect(rect, 15, 15)
        border = QColor("#32323E") if not light else QColor("#DCDCE4")
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.setPen(QPen(border, 1.4))
        painter.drawPath(path)
        if self._progress > 0.001:
            steps = 160
            upto = int(steps * self._progress)
            points = [
                path.pointAtPercent(index / steps)
                for index in range(upto + 1)
            ]
            if len(points) > 1:
                painter.setPen(
                    QPen(
                        QColor("#FFDB4D"),
                        2.2,
                        Qt.PenStyle.SolidLine,
                        Qt.PenCapStyle.RoundCap,
                        Qt.PenJoinStyle.RoundJoin,
                    )
                )
                painter.drawPolyline(points)
        painter.setPen(
            QColor("#EDEDF2") if not light else QColor("#2A2A32")
        )
        font = self.font()
        font.setPixelSize(12)
        font.setBold(True)
        painter.setFont(font)
        painter.drawText(rect, Qt.AlignmentFlag.AlignCenter, self._text)
        painter.end()


class ScreenFreeze(QWidget):
    """Неподвижный снимок экрана на время перестроения интерфейса.

    Пока страница собирается в фоне, пользователь видит уже готовый
    прежний кадр, а не пустоту, мигание и появляющиеся по одной плитки.
    """

    def __init__(self, parent: QWidget) -> None:
        super().__init__(parent)
        self._pixmap: QPixmap | None = None
        self.setObjectName("screenFreeze")
        self.setAttribute(Qt.WidgetAttribute.WA_OpaquePaintEvent, True)
        self.setAttribute(Qt.WidgetAttribute.WA_NoSystemBackground, True)
        self.setAutoFillBackground(False)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setCursor(Qt.CursorShape.ArrowCursor)
        self.hide()

    def cover(self, widget: QWidget) -> bool:
        """Запоминает текущий кадр виджета и показывает его поверх."""
        if self.isVisible():
            return True
        widget.repaint()
        pixmap = widget.grab()
        if pixmap.isNull():
            return False
        self._pixmap = pixmap
        self.setGeometry(widget.rect())
        self.show()
        self.raise_()
        return True

    def paintEvent(self, event) -> None:  # noqa: N802, ANN001
        if self._pixmap is None:
            return
        painter = QPainter(self)
        painter.drawPixmap(self.rect(), self._pixmap)
        painter.end()

    # Пока показан снимок, клики и колесо не должны попадать в
    # перестраиваемый интерфейс.
    def mousePressEvent(self, event) -> None:  # noqa: N802, ANN001
        event.accept()

    def mouseReleaseEvent(self, event) -> None:  # noqa: N802, ANN001
        event.accept()

    def mouseMoveEvent(self, event) -> None:  # noqa: N802, ANN001
        event.accept()

    def wheelEvent(self, event) -> None:  # noqa: N802, ANN001
        event.accept()


class Divider(QFrame):
    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("divider")
        self.setFixedHeight(1)


def text_button(text: str, obj_name: str = "ghostButton") -> QPushButton:
    button = QPushButton(text)
    button.setObjectName(obj_name)
    button.setCursor(Qt.CursorShape.PointingHandCursor)
    return button
