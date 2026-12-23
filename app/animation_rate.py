"""Адаптивная частота обновления анимаций под герцовку монитора."""

from __future__ import annotations

import math

from PySide6.QtCore import (
    QAbstractAnimation,
    QEasingCurve,
    QElapsedTimer,
    QEvent,
    QObject,
    QPoint,
    QPointF,
    Qt,
    QTimer,
    Signal,
)
from PySide6.QtGui import QGuiApplication, QScreen
from PySide6.QtWidgets import QWidget

LEGACY_ANIMATION_INTERVAL_MS = 16
MIN_REFRESH_RATE = 24.0
MAX_REFRESH_RATE = 360.0

_high_refresh_enabled = False


class _RefreshBus(QObject):
    """Сигнал об изменении настройки или герцовки экранов."""

    changed = Signal()

    def __init__(self) -> None:
        super().__init__()
        self._screens: list[QScreen] = []
        app = QGuiApplication.instance()
        if app is not None:
            app.screenAdded.connect(self._watch_screen)
            app.primaryScreenChanged.connect(self._notify)
            for screen in app.screens():
                self._watch_screen(screen)

    def _watch_screen(self, screen: QScreen) -> None:
        if screen in self._screens:
            return
        self._screens.append(screen)
        try:
            screen.refreshRateChanged.connect(self._notify)
            screen.destroyed.connect(
                lambda *_args, watched=screen: self._forget_screen(watched)
            )
        except (RuntimeError, TypeError):
            pass

    def _forget_screen(self, screen: QScreen) -> None:
        try:
            self._screens.remove(screen)
        except ValueError:
            pass

    def _notify(self, *_args) -> None:  # noqa: ANN002
        self.changed.emit()


_bus: _RefreshBus | None = None


def animation_rate_bus() -> _RefreshBus:
    global _bus
    if _bus is None:
        _bus = _RefreshBus()
    return _bus


def high_refresh_enabled() -> bool:
    return _high_refresh_enabled


def set_high_refresh_enabled(enabled: bool) -> None:
    global _high_refresh_enabled
    enabled = bool(enabled)
    if enabled == _high_refresh_enabled:
        return
    _high_refresh_enabled = enabled
    animation_rate_bus().changed.emit()


def screen_refresh_rate(screen: QScreen | None = None) -> float:
    if screen is None:
        app = QGuiApplication.instance()
        screen = QGuiApplication.primaryScreen() if app is not None else None
    if screen is None:
        return 60.0
    try:
        rate = float(screen.refreshRate())
    except (RuntimeError, TypeError, ValueError):
        return 60.0
    if not math.isfinite(rate) or rate <= 0.0:
        return 60.0
    return max(MIN_REFRESH_RATE, min(MAX_REFRESH_RATE, rate))


def animation_interval_ms(
    screen: QScreen | None = None,
    legacy_ms: int = LEGACY_ANIMATION_INTERVAL_MS,
) -> int:
    """Интервал кадра: прежние 16 мс или частота текущего экрана.

    При включённой настройке берём чуть более частый таймер, чем герцовка
    монитора (floor), чтобы к каждому обновлению экрана был готов свежий
    кадр, а не пропуск из-за округления.
    """
    legacy = max(1, int(legacy_ms))
    if not _high_refresh_enabled:
        return legacy
    rate = screen_refresh_rate(screen)
    return max(1, int(math.floor(1000.0 / rate)))


def animation_timer_type() -> Qt.TimerType:
    if _high_refresh_enabled:
        return Qt.TimerType.PreciseTimer
    return Qt.TimerType.CoarseTimer


def configure_animation_timer(
    timer: QTimer,
    screen: QScreen | None = None,
    legacy_ms: int = LEGACY_ANIMATION_INTERVAL_MS,
) -> int:
    interval = animation_interval_ms(screen, legacy_ms)
    timer_type = animation_timer_type()
    type_changed = timer.timerType() != timer_type
    interval_changed = timer.interval() != interval
    if type_changed:
        timer.setTimerType(timer_type)
    if interval_changed:
        timer.setInterval(interval)
    if timer.isActive() and (type_changed or interval_changed):
        # Qt применяет смену типа таймера только при новом запуске.
        timer.start()
    return interval


def widget_screen(widget: QObject | None) -> QScreen | None:
    current = widget
    while current is not None:
        if isinstance(current, QWidget):
            try:
                screen = current.screen()
            except RuntimeError:
                screen = None
            if screen is not None:
                return screen
            break
        try:
            current = current.parent()
        except RuntimeError:
            break
    app = QGuiApplication.instance()
    return QGuiApplication.primaryScreen() if app is not None else None


class FrameAnimation(QObject):
    """Аналог QVariantAnimation с частотой кадров под герцовку экрана.

    Поддерживает нужное приложению подмножество API: длительность,
    сглаживание, числовые значения и QPoint, сигналы valueChanged и
    finished. Когда настройка выключена, работает на прежних ~60 Гц.
    """

    valueChanged = Signal(object)
    finished = Signal()

    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._duration = 250
        self._easing = QEasingCurve(QEasingCurve.Type.Linear)
        self._start_value: object = 0.0
        self._end_value: object = 0.0
        self._state = QAbstractAnimation.State.Stopped
        self._elapsed = QElapsedTimer()
        self._timer = QTimer(self)
        self._timer.timeout.connect(self._tick)
        self._owner_widget = self._find_widget(parent)
        self._filter_targets: list[QObject] = []
        if self._owner_widget is not None:
            targets = [self._owner_widget]
            try:
                window = self._owner_widget.window()
            except RuntimeError:
                window = None
            if window is not None and window is not self._owner_widget:
                targets.append(window)
            for target in targets:
                try:
                    target.installEventFilter(self)
                    self._filter_targets.append(target)
                except RuntimeError:
                    pass
        animation_rate_bus().changed.connect(self._sync_timer)
        self._sync_timer()

    @staticmethod
    def _find_widget(parent: QObject | None) -> QWidget | None:
        current = parent
        while current is not None:
            if isinstance(current, QWidget):
                return current
            try:
                current = current.parent()
            except RuntimeError:
                return None
        return None

    def _sync_timer(self) -> None:
        screen = None
        if self._owner_widget is not None:
            try:
                screen = self._owner_widget.screen()
            except RuntimeError:
                screen = None
        configure_animation_timer(self._timer, screen)

    def eventFilter(self, watched, event) -> bool:  # noqa: N802, ANN001
        if event.type() == QEvent.Type.ScreenChangeInternal:
            self._sync_timer()
        return super().eventFilter(watched, event)

    def setDuration(self, msecs: int) -> None:  # noqa: N802
        self._duration = max(0, int(msecs))

    def duration(self) -> int:
        return self._duration

    def setEasingCurve(self, easing) -> None:  # noqa: N802, ANN001
        if isinstance(easing, QEasingCurve):
            self._easing = easing
        elif isinstance(easing, QEasingCurve.Type):
            self._easing = QEasingCurve(easing)
        else:
            self._easing = QEasingCurve(easing)

    def easingCurve(self) -> QEasingCurve:  # noqa: N802
        return self._easing

    def setStartValue(self, value) -> None:  # noqa: N802, ANN001
        self._start_value = value

    def setEndValue(self, value) -> None:  # noqa: N802, ANN001
        self._end_value = value

    def startValue(self):  # noqa: ANN201
        return self._start_value

    def endValue(self):  # noqa: ANN201
        return self._end_value

    def state(self):  # noqa: ANN201
        return self._state

    def start(self) -> None:
        self._timer.stop()
        self._state = QAbstractAnimation.State.Running
        self._elapsed.start()
        if self._duration <= 0:
            self._emit_progress(1.0)
            self._complete()
            return
        self._emit_progress(0.0)
        if self._state != QAbstractAnimation.State.Running:
            return
        self._sync_timer()
        self._timer.start()

    def stop(self) -> None:
        self._timer.stop()
        self._state = QAbstractAnimation.State.Stopped

    def _tick(self) -> None:
        if self._state != QAbstractAnimation.State.Running:
            self._timer.stop()
            return
        if self._duration <= 0:
            progress = 1.0
        else:
            elapsed_ms = self._elapsed.nsecsElapsed() / 1_000_000.0
            progress = max(0.0, min(1.0, elapsed_ms / self._duration))
        self._emit_progress(progress)
        if progress >= 1.0:
            self._complete()

    def _complete(self) -> None:
        self._timer.stop()
        self._state = QAbstractAnimation.State.Stopped
        self.finished.emit()

    def _emit_progress(self, progress: float) -> None:
        eased = float(self._easing.valueForProgress(progress))
        self.valueChanged.emit(self._interpolate(eased))

    def _interpolate(self, progress: float) -> object:
        start = self._start_value
        end = self._end_value
        if isinstance(start, QPoint):
            sx, sy = start.x(), start.y()
            ex, ey = end.x(), end.y()  # type: ignore[union-attr]
            return QPoint(
                int(round(sx + (ex - sx) * progress)),
                int(round(sy + (ey - sy) * progress)),
            )
        if isinstance(start, QPointF):
            sx, sy = start.x(), start.y()
            ex, ey = end.x(), end.y()  # type: ignore[union-attr]
            return QPointF(
                sx + (ex - sx) * progress,
                sy + (ey - sy) * progress,
            )
        try:
            value = start + (end - start) * progress  # type: ignore[operator]
        except TypeError:
            return end if progress >= 1.0 else start
        if (
            isinstance(start, int)
            and not isinstance(start, bool)
            and isinstance(end, int)
            and not isinstance(end, bool)
        ):
            return int(round(float(value)))
        return value
