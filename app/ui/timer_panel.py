"""Окошко таймера сна/паузы на месте обложки."""

from __future__ import annotations

import math

from PySide6.QtCore import (
    QEasingCurve,
    QPointF,
    QRectF,
    Qt,
    QTimer,
    Signal,
)
from PySide6.QtGui import QColor, QFont, QFontMetrics, QPainter, QPen
from PySide6.QtWidgets import (
    QButtonGroup,
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QScrollArea,
    QScrollBar,
    QStackedWidget,
    QStyle,
    QStyleOptionSlider,
    QVBoxLayout,
    QWidget,
)

from app.animation_rate import FrameAnimation
from app.ui.theme import is_light
from app.ui.widgets import SmoothWheelScroller, restyle

SCROLL_RESERVE = 11

ACTIONS: tuple[tuple[str, str], ...] = (
    ("pause", "Поставить на паузу"),
    ("close", "Закрыть приложение"),
    ("sleep", "Спящий режим"),
    ("shutdown", "Выключить компьютер"),
)


class CloseButton(QPushButton):
    """Крестик, нарисованный ровно по центру круглой кнопки."""

    def __init__(self, parent: QWidget) -> None:
        super().__init__("", parent)
        self.setObjectName("timerClose")
        self.setFixedSize(26, 26)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)

    def paintEvent(self, event) -> None:  # noqa: N802, ANN001
        super().paintEvent(event)
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        light = is_light()
        if self.underMouse():
            color = QColor("#17171C") if light else QColor("#FFFFFF")
        else:
            color = QColor("#4E4E5A") if light else QColor("#C9C9D2")
        painter.setPen(
            QPen(
                color,
                1.8,
                Qt.PenStyle.SolidLine,
                Qt.PenCapStyle.RoundCap,
            )
        )
        painter.drawLine(QPointF(9.0, 9.0), QPointF(17.0, 17.0))
        painter.drawLine(QPointF(17.0, 9.0), QPointF(9.0, 17.0))
        painter.end()


class TimerScrollBar(QScrollBar):
    """Тонкий ползунок с круглыми торцами."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(Qt.Orientation.Vertical, parent)
        self.setObjectName("timerScrollBar")
        self.setAttribute(Qt.WidgetAttribute.WA_Hover, True)

    def enterEvent(self, event) -> None:  # noqa: N802, ANN001
        self.update()
        super().enterEvent(event)

    def leaveEvent(self, event) -> None:  # noqa: N802, ANN001
        self.update()
        super().leaveEvent(event)

    def mousePressEvent(self, event) -> None:  # noqa: N802, ANN001
        self.update()
        super().mousePressEvent(event)

    def mouseReleaseEvent(self, event) -> None:  # noqa: N802, ANN001
        self.update()
        super().mouseReleaseEvent(event)

    def paintEvent(self, event) -> None:  # noqa: N802, ANN001
        if self.maximum() <= self.minimum():
            return
        option = QStyleOptionSlider()
        option.initFrom(self)
        option.orientation = Qt.Orientation.Vertical
        option.minimum = self.minimum()
        option.maximum = self.maximum()
        option.pageStep = self.pageStep()
        option.sliderPosition = self.sliderPosition()
        option.sliderValue = self.value()
        option.rect = self.rect()
        slider = self.style().subControlRect(
            QStyle.ComplexControl.CC_ScrollBar,
            option,
            QStyle.SubControl.SC_ScrollBarSlider,
            self,
        )
        if slider.isEmpty():
            return
        light = is_light()
        if self.isSliderDown():
            color = QColor("#AEAEBA") if light else QColor("#414150")
        elif self.underMouse():
            color = QColor("#BEBEC8") if light else QColor("#353541")
        else:
            color = QColor("#C6C6D0") if light else QColor("#2E2E38")
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(color)
        rect = QRectF(slider)
        radius = rect.width() / 2.0
        painter.drawRoundedRect(rect, radius, radius)
        painter.end()


class WheelPicker(QWidget):
    """Барабан с цифрами: крутится колесом мыши и перетаскиванием."""

    ROW = 28.0

    def __init__(
        self,
        minimum: int,
        maximum: int,
        value: int,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._min = minimum
        self._max = maximum
        self._pos = float(value)
        self._anim = FrameAnimation(self)
        self._anim.setDuration(150)
        self._anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        self._anim.valueChanged.connect(self._set_pos)
        self._anim.finished.connect(self._snap)
        self._dragging = False
        self._drag_y = 0.0
        self._drag_start = 0.0
        self.setFixedSize(90, 140)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)

    def value(self) -> int:
        span = self._max - self._min + 1
        index = int(round(self._pos))
        return self._min + (index - self._min) % span

    def set_value(self, value: int) -> None:
        self._anim.stop()
        self._pos = float(value)
        self.update()

    def _set_pos(self, value) -> None:  # noqa: ANN001
        if value is None:
            return
        self._pos = float(value)
        self.update()

    def _snap(self) -> None:
        self._pos = float(round(self._pos))
        self.update()

    def _animate_to(self, target: float) -> None:
        self._anim.stop()
        self._anim.setStartValue(float(self._pos))
        self._anim.setEndValue(float(target))
        self._anim.start()

    def wheelEvent(self, event) -> None:  # noqa: N802
        delta = event.angleDelta().y()
        if not delta:
            return
        step = -delta / 120.0
        self._animate_to(round(self._pos) + step)
        event.accept()

    def mousePressEvent(self, event) -> None:  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton:
            self._anim.stop()
            self._dragging = True
            self._drag_y = event.position().y()
            self._drag_start = self._pos
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event) -> None:  # noqa: N802
        if self._dragging:
            self._pos = self._drag_start - (
                event.position().y() - self._drag_y
            ) / self.ROW
            self.update()
            event.accept()
            return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event) -> None:  # noqa: N802
        if self._dragging and event.button() == Qt.MouseButton.LeftButton:
            self._dragging = False
            self._animate_to(round(self._pos))
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def paintEvent(self, event) -> None:  # noqa: N802, ANN001
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        light = is_light()
        enabled = self.isEnabled()
        center = self.height() / 2
        painter.setPen(Qt.PenStyle.NoPen)
        band = (
            QColor(255, 255, 255, 16)
            if not light
            else QColor(0, 0, 0, 10)
        )
        if not enabled:
            band = QColor(255, 255, 255, 6) if not light else QColor(0, 0, 0, 5)
        painter.setBrush(band)
        band_width = 62
        painter.drawRoundedRect(
            QRectF(
                (self.width() - band_width) / 2,
                center - 16,
                band_width,
                32,
            ),
            9,
            9,
        )

        span = self._max - self._min + 1
        base = int(math.floor(self._pos))
        text_color = QColor("#F2F2F5") if not light else QColor("#17171C")
        for index in range(base - 2, base + 3):
            value = self._min + (index - self._min) % span
            y = center + (index - self._pos) * self.ROW
            if y < -self.ROW or y > self.height() + self.ROW:
                continue
            distance = abs(index - self._pos)
            scale = max(0.55, 1.0 - 0.20 * distance)
            alpha = max(40, 255 - int(95 * distance))
            if not enabled:
                alpha = min(alpha, 90)
            font = QFont(self.font())
            font.setPixelSize(max(11, int(round(28 * scale))))
            font.setBold(distance < 0.5)
            painter.setFont(font)
            color = QColor(text_color)
            color.setAlpha(alpha)
            painter.setPen(color)
            text = str(value)
            bounds = painter.fontMetrics().boundingRect(text)
            text_x = (
                self.width() / 2.0 - bounds.width() / 2.0 - bounds.left()
            )
            text_y = y - bounds.height() / 2.0 - bounds.top() - 1.6
            painter.drawText(QPointF(text_x, text_y), text)
        painter.end()


class LabelWheel(QWidget):
    """Барабан с текстовыми пунктами (действия таймера)."""

    ROW = 26.0

    def __init__(
        self,
        items: tuple[tuple[str, str], ...],
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._items = list(items)
        self._pos = 0.0
        self._anim = FrameAnimation(self)
        self._anim.setDuration(150)
        self._anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        self._anim.valueChanged.connect(self._set_pos)
        self._anim.finished.connect(self._snap)
        self._dragging = False
        self._drag_y = 0.0
        self._drag_start = 0.0
        bold = QFont(self.font())
        bold.setPixelSize(15)
        bold.setBold(True)
        metrics = QFontMetrics(bold)
        width = (
            max(
                metrics.horizontalAdvance(label)
                for _key, label in self._items
            )
            + 42
        )
        self.setFixedSize(width, 140)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)

    def value(self) -> str:
        index = int(round(self._pos)) % len(self._items)
        return self._items[index][0]

    def _set_pos(self, value) -> None:  # noqa: ANN001
        if value is None:
            return
        self._pos = float(value)
        self.update()

    def _snap(self) -> None:
        self._pos = float(round(self._pos))
        self.update()

    def _animate_to(self, target: float) -> None:
        self._anim.stop()
        self._anim.setStartValue(float(self._pos))
        self._anim.setEndValue(float(target))
        self._anim.start()

    def wheelEvent(self, event) -> None:  # noqa: N802
        delta = event.angleDelta().y()
        if not delta:
            return
        step = -delta / 120.0
        self._animate_to(round(self._pos) + step)
        event.accept()

    def mousePressEvent(self, event) -> None:  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton:
            self._anim.stop()
            self._dragging = True
            self._drag_y = event.position().y()
            self._drag_start = self._pos
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event) -> None:  # noqa: N802
        if self._dragging:
            self._pos = self._drag_start - (
                event.position().y() - self._drag_y
            ) / self.ROW
            self.update()
            event.accept()
            return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event) -> None:  # noqa: N802
        if self._dragging and event.button() == Qt.MouseButton.LeftButton:
            self._dragging = False
            self._animate_to(round(self._pos))
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def paintEvent(self, event) -> None:  # noqa: N802, ANN001
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        light = is_light()
        enabled = self.isEnabled()
        center = self.height() / 2
        painter.setPen(Qt.PenStyle.NoPen)
        band = (
            QColor(255, 255, 255, 16)
            if not light
            else QColor(0, 0, 0, 10)
        )
        if not enabled:
            band = (
                QColor(255, 255, 255, 6)
                if not light
                else QColor(0, 0, 0, 5)
            )
        painter.setBrush(band)
        band_width = self.width() - 16
        painter.drawRoundedRect(
            QRectF(
                (self.width() - band_width) / 2,
                center - 15,
                band_width,
                30,
            ),
            10,
            10,
        )

        count = len(self._items)
        base = int(math.floor(self._pos))
        text_color = QColor("#F2F2F5") if not light else QColor("#17171C")
        for index in range(base - 2, base + 3):
            _key, label = self._items[index % count]
            y = center + (index - self._pos) * self.ROW
            if y < -self.ROW or y > self.height() + self.ROW:
                continue
            distance = abs(index - self._pos)
            scale = max(0.62, 1.0 - 0.18 * distance)
            alpha = max(40, 255 - int(95 * distance))
            if not enabled:
                alpha = min(alpha, 90)
            font = QFont(self.font())
            font.setPixelSize(max(10, int(round(15 * scale))))
            font.setBold(distance < 0.5)
            painter.setFont(font)
            color = QColor(text_color)
            color.setAlpha(alpha)
            painter.setPen(color)
            bounds = painter.fontMetrics().boundingRect(label)
            text_x = (
                self.width() / 2.0 - bounds.width() / 2.0 - bounds.left()
            )
            text_y = y - bounds.height() / 2.0 - bounds.top() - 1.0
            painter.drawText(QPointF(text_x, text_y), label)
        painter.end()


class TimerPanel(QFrame):
    startRequested = Signal(str, int, str)
    cancelRequested = Signal()
    closeRequested = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("timerPanel")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self._kind = "time"
        self.setFixedWidth(420)
        self.setMinimumHeight(240)
        self.setMaximumHeight(640)
        self.resize(420, 640)

        self.content = QWidget(self)
        self.content.setObjectName("timerScrollContent")
        layout = QVBoxLayout(self.content)
        layout.setContentsMargins(
            24 + SCROLL_RESERVE, 20, 24, 18
        )
        layout.setSpacing(10)

        head = QHBoxLayout()
        head.setSpacing(6)
        head.addStretch(1)
        title = QLabel("Таймер", self)
        title.setObjectName("timerTitle")
        title.setAlignment(Qt.AlignmentFlag.AlignCenter)
        head.addWidget(title, 0, Qt.AlignmentFlag.AlignCenter)
        head.addStretch(1)
        layout.addLayout(head)
        layout.addSpacing(24)

        self.close_button = CloseButton(self)
        self.close_button.clicked.connect(self.closeRequested.emit)
        self.close_button.move(
            self.width() - 14 - self.close_button.width(), 14
        )
        self.close_button.raise_()

        modes = QHBoxLayout()
        modes.setSpacing(6)
        modes.addStretch(1)
        self.mode_time = QPushButton("Время", self)
        self.mode_tracks = QPushButton("Треки", self)
        self._mode_group = QButtonGroup(self)
        for button in (self.mode_time, self.mode_tracks):
            button.setObjectName("timerMode")
            button.setCheckable(True)
            button.setCursor(Qt.CursorShape.PointingHandCursor)
            button.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            self._mode_group.addButton(button)
            modes.addWidget(button)
        modes.addStretch(1)
        self.mode_time.clicked.connect(lambda: self._set_kind("time"))
        self.mode_tracks.clicked.connect(lambda: self._set_kind("tracks"))
        layout.addLayout(modes)

        self.stack = QStackedWidget(self)
        time_page = QWidget(self)
        time_row = QHBoxLayout(time_page)
        time_row.setContentsMargins(0, 2, 0, 2)
        time_row.setSpacing(0)
        time_row.addStretch(1)
        self.hours = WheelPicker(0, 23, 0, time_page)
        self.minutes = WheelPicker(0, 59, 30, time_page)
        time_row.addWidget(self._wheel_column(self.hours, "ч", time_page))
        time_row.addSpacing(26)
        time_row.addWidget(
            self._wheel_column(self.minutes, "мин", time_page)
        )
        time_row.addStretch(1)
        self.stack.addWidget(time_page)

        tracks_page = QWidget(self)
        tracks_row = QHBoxLayout(tracks_page)
        tracks_row.setContentsMargins(0, 2, 0, 2)
        tracks_row.setSpacing(0)
        tracks_row.addStretch(1)
        self.track_count = WheelPicker(1, 100, 10, tracks_page)
        tracks_row.addWidget(
            self._wheel_column(self.track_count, "треков", tracks_page)
        )
        tracks_row.addStretch(1)
        self.stack.addWidget(tracks_page)
        layout.addWidget(self.stack)
        layout.addSpacing(26)

        hint = QLabel("В конце", self)
        hint.setObjectName("timerHint")
        hint.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.addWidget(hint)

        self.action_wheel = LabelWheel(ACTIONS, self)
        layout.addWidget(
            self.action_wheel, 0, Qt.AlignmentFlag.AlignHCenter
        )

        layout.addSpacing(1)

        self.status_holder = QWidget(self)
        self.status_holder.setFixedHeight(22)
        status_layout = QHBoxLayout(self.status_holder)
        status_layout.setContentsMargins(0, 0, 0, 0)
        self.status = QLabel("", self.status_holder)
        self.status.setObjectName("timerStatus")
        self.status.setAlignment(Qt.AlignmentFlag.AlignCenter)
        status_layout.addWidget(self.status)
        self.status.hide()
        layout.addWidget(self.status_holder)

        layout.addSpacing(11)

        buttons = QHBoxLayout()
        buttons.setSpacing(8)
        buttons.addStretch(1)
        self.start_button = QPushButton("Запустить", self)
        self.start_button.setObjectName("timerStart")
        self.start_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.start_button.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.start_button.clicked.connect(self._emit_start)
        self.cancel_button = QPushButton("Отменить", self)
        self.cancel_button.setObjectName("timerCancel")
        self.cancel_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.cancel_button.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.cancel_button.clicked.connect(self.cancelRequested.emit)
        self.cancel_button.hide()
        buttons.addWidget(self.start_button)
        buttons.addWidget(self.cancel_button)
        buttons.addStretch(1)
        layout.addLayout(buttons)
        layout.addStretch(1)

        self.scroll = QScrollArea(self)
        self.scroll.setObjectName("timerScroll")
        self.scroll.setWidgetResizable(True)
        self.scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.scroll.setHorizontalScrollBarPolicy(
            Qt.ScrollBarPolicy.ScrollBarAlwaysOff
        )
        self.scroll.setVerticalScrollBarPolicy(
            Qt.ScrollBarPolicy.ScrollBarAlwaysOn
        )
        self.scroll.setAttribute(
            Qt.WidgetAttribute.WA_TranslucentBackground, True
        )
        self.scroll.viewport().setAutoFillBackground(False)
        self.scroll.setWidget(self.content)
        self.scroll.setVerticalScrollBar(TimerScrollBar(self.scroll))
        self._wheel_scroller = SmoothWheelScroller(self.scroll, 70)

        panel_layout = QVBoxLayout(self)
        panel_layout.setContentsMargins(0, 0, 0, 0)
        panel_layout.setSpacing(0)
        panel_layout.addWidget(self.scroll)
        self.close_button.raise_()

        self._form_widgets: list[QWidget] = [
            self.mode_time,
            self.mode_tracks,
            self.stack,
            hint,
            self.action_wheel,
            self.start_button,
        ]
        self._set_kind("time")
        self.show_idle()

    def _sync_content_margins(self) -> None:
        layout = self.content.layout()
        if layout is None:
            return
        bar = self.scroll.verticalScrollBar()
        reserve = bar.width()
        if reserve <= 0:
            reserve = bar.sizeHint().width()
        if reserve <= 0:
            reserve = SCROLL_RESERVE
        layout.setContentsMargins(24 + reserve, 20, 24, 18)
        layout.activate()

    def _unit(self, text: str) -> QLabel:
        label = QLabel(text, self)
        label.setObjectName("timerUnit")
        label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        return label

    def _wheel_column(
        self, wheel: WheelPicker, unit: str, parent: QWidget
    ) -> QWidget:
        column = QWidget(parent)
        layout = QVBoxLayout(column)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(2)
        layout.addWidget(wheel, 0, Qt.AlignmentFlag.AlignHCenter)
        layout.addWidget(self._unit(unit))
        return column

    def _fit_buttons(self) -> None:
        for button in (self.start_button, self.cancel_button):
            button.ensurePolished()
            button.setFixedWidth(button.sizeHint().width())

    def showEvent(self, event) -> None:  # noqa: N802, ANN001
        super().showEvent(event)
        self._fit_buttons()
        if hasattr(self, "scroll"):
            self.scroll.horizontalScrollBar().setValue(0)
            self._sync_content_margins()
            QTimer.singleShot(0, self._sync_content_margins)
        if hasattr(self, "close_button"):
            self.close_button.move(
                self.width() - 14 - self.close_button.width(), 14
            )
            self.close_button.raise_()

    def resizeEvent(self, event) -> None:  # noqa: N802, ANN001
        super().resizeEvent(event)
        if hasattr(self, "close_button"):
            self.close_button.move(
                self.width() - 14 - self.close_button.width(), 14
            )
            self.close_button.raise_()
        if hasattr(self, "scroll"):
            self.scroll.horizontalScrollBar().setValue(0)
            self._sync_content_margins()

    def _set_kind(self, kind: str) -> None:
        self._kind = kind
        self.mode_time.setChecked(kind == "time")
        self.mode_tracks.setChecked(kind == "tracks")
        self.stack.setCurrentIndex(0 if kind == "time" else 1)
        for button, active in (
            (self.mode_time, kind == "time"),
            (self.mode_tracks, kind == "tracks"),
        ):
            button.setProperty("active", active)
            restyle(button)

    def _emit_start(self) -> None:
        if self._kind == "time":
            value = self.hours.value() * 60 + self.minutes.value()
            if self.hours.value() == 0 and self.minutes.value() == 0:
                value = 0
        else:
            value = self.track_count.value()
        if value <= 0:
            return
        self.startRequested.emit(
            self._kind, value, self.action_wheel.value()
        )

    def show_idle(self) -> None:
        for widget in self._form_widgets:
            widget.setEnabled(True)
            widget.show()
        self.start_button.show()
        self.cancel_button.hide()
        self.status.hide()
        self.content.updateGeometry()

    def set_running(self, text: str) -> None:
        for widget in self._form_widgets:
            widget.setEnabled(False)
        self.start_button.hide()
        self.status.setText(text)
        self.status.show()
        self.cancel_button.show()
        self.content.updateGeometry()

    def update_status(self, text: str) -> None:
        if self.status.isVisible():
            self.status.setText(text)
