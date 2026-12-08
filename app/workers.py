"""Простые фоновые задачи на QThreadPool.

Результаты всегда доставляются в GUI-поток: между Task и колбэками стоит
объект-диспетчер, живущий в главном потоке.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from PySide6.QtCore import QObject, QRunnable, QThreadPool, Signal, Slot

_running: set[Task] = set()


class TaskSignals(QObject):
    done = Signal(object)
    failed = Signal(str)
    progress = Signal(int)


class _Dispatcher(QObject):
    """Принимает сигналы рабочего потока и вызывает колбэки в GUI-потоке."""

    def __init__(
        self,
        task: Task,
        on_done: Callable[[Any], None] | None,
        on_error: Callable[[str], None] | None,
        on_progress: Callable[[int], None] | None,
    ) -> None:
        super().__init__()
        self._task = task
        self._on_done = on_done
        self._on_error = on_error
        self._on_progress = on_progress
        task.signals.done.connect(self._deliver_done)
        task.signals.failed.connect(self._deliver_error)
        task.signals.progress.connect(self._deliver_progress)

    def _cleanup(self) -> None:
        _running.discard(self._task)
        self.deleteLater()

    @Slot(object)
    def _deliver_done(self, result: Any) -> None:
        try:
            if self._on_done is not None:
                self._on_done(result)
        finally:
            self._cleanup()

    @Slot(str)
    def _deliver_error(self, message: str) -> None:
        try:
            if self._on_error is not None:
                self._on_error(message)
        finally:
            self._cleanup()

    @Slot(int)
    def _deliver_progress(self, value: int) -> None:
        if self._on_progress is not None:
            try:
                self._on_progress(value)
            except RuntimeError:
                pass


class Task(QRunnable):
    def __init__(
        self,
        fn: Callable[..., Any],
        *args: Any,
        with_progress: bool = False,
        **kwargs: Any,
    ) -> None:
        super().__init__()
        self.signals = TaskSignals()
        self._fn = fn
        self._args = args
        self._kwargs = kwargs
        self._with_progress = with_progress

    def run(self) -> None:  # noqa: D102
        try:
            kwargs = dict(self._kwargs)
            if self._with_progress:
                kwargs["progress"] = self.signals.progress.emit
            result = self._fn(*self._args, **kwargs)
        except Exception as exc:  # noqa: BLE001
            try:
                self.signals.failed.emit(str(exc) or exc.__class__.__name__)
            except RuntimeError:
                pass
            return
        try:
            self.signals.done.emit(result)
        except RuntimeError:
            pass


def run_task(
    fn: Callable[..., Any],
    *args: Any,
    on_done: Callable[[Any], None] | None = None,
    on_error: Callable[[str], None] | None = None,
    on_progress: Callable[[int], None] | None = None,
    with_progress: bool = False,
    **kwargs: Any,
) -> Task:
    task = Task(fn, *args, with_progress=with_progress, **kwargs)
    dispatcher = _Dispatcher(task, on_done, on_error, on_progress)
    task.dispatcher = dispatcher  # type: ignore[attr-defined]
    _running.add(task)
    QThreadPool.globalInstance().start(task)
    return task


def shutdown_tasks() -> None:
    """Ждёт завершения фоновых задач при выходе (максимум несколько секунд)."""
    QThreadPool.globalInstance().waitForDone(2000)
