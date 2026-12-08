"""Плеер на BASS: DirectSound, WASAPI и ASIO."""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import QObject, QTimer, Signal

from app import bass_audio


class BassPlayer(QObject):
    """Повторяет интерфейс Qt-плеера, но выводит звук через BASS."""

    positionChanged = Signal(int)
    durationChanged = Signal(int)
    playingChanged = Signal(bool)
    finished = Signal()
    failed = Signal(str)

    def __init__(self, volume: int = 70, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._engine = bass_audio.engine()
        self._volume = max(0, min(100, int(volume)))
        self._rate = 1.0
        self._device_id = ""
        self._source = ""
        self._is_url = False
        self._active = False
        self._tempo_engine = "auto"
        self._qt_player = None
        self._qt_active = False
        self._last_position = 0
        self._known_duration = 0
        self._reported_duration = 0
        self._finish_emitted = False
        self._last_engine_error = ""
        self._timer = QTimer(self)
        self._timer.setInterval(100)
        self._timer.timeout.connect(self._tick)
        if self._engine is not None:
            self._engine.set_volume(self._volume / 100)

    @classmethod
    def supported(cls) -> bool:
        return bass_audio.available()

    # ------------------------------------------------------------- свойства

    @property
    def has_source(self) -> bool:
        if self._qt_active and self._qt_player is not None:
            return bool(self._source and self._qt_player.has_source)
        return bool(
            self._source
            and self._engine is not None
            and self._engine.has_stream
        )

    @property
    def is_playing(self) -> bool:
        if self._qt_active and self._qt_player is not None:
            return self._qt_player.is_playing
        return bool(self._engine is not None and self._engine.playing)

    @property
    def is_streaming(self) -> bool:
        if self._qt_active and self._qt_player is not None:
            return self._qt_player.is_streaming
        return False

    def _emit_engine_error(self, exc: Exception) -> None:
        message = str(exc) or "Ошибка аудиодвижка"
        if message == self._last_engine_error:
            return
        self._last_engine_error = message
        self.failed.emit(message)

    @property
    def position(self) -> int:
        if self._qt_active and self._qt_player is not None:
            return self._qt_player.position
        if self._engine is None or not self._engine.has_stream:
            return self._last_position
        try:
            return int(self._engine.position() * 1000)
        except bass_audio.BassError as exc:
            self._emit_engine_error(exc)
            return self._last_position

    @property
    def duration(self) -> int:
        if self._qt_active and self._qt_player is not None:
            return self._qt_player.duration
        if self._engine is None or not self._engine.has_stream:
            return self._known_duration
        try:
            return int(self._engine.duration() * 1000)
        except bass_audio.BassError as exc:
            if self._is_url and exc.code == 37:
                # У живого потока нет длины — это не ошибка.
                return self._known_duration
            self._emit_engine_error(exc)
            return self._known_duration

    @property
    def rate(self) -> float:
        return self._rate

    @property
    def output_device_id(self) -> str:
        return self._device_id

    # --------------------------------------------------------- Qt-обработка

    def _qt_supported(self) -> bool:
        return not self._device_id or self._device_id.startswith("wasapi:")

    def _prefer_qt(self) -> bool:
        return bool(
            self._tempo_engine in {"auto", "qt"}
            and self._qt_supported()
            and abs(self._rate - 1.0) > 0.001
        )

    def _qt_device_token(self) -> str:
        if self._device_id.startswith("wasapi:"):
            return self._device_id.split(":", 1)[1]
        return ""

    def _ensure_qt_player(self):  # noqa: ANN202
        if self._qt_player is not None:
            return self._qt_player
        from app.player import Player

        player = Player(self._volume, self)
        player.positionChanged.connect(self._on_qt_position)
        player.durationChanged.connect(self._on_qt_duration)
        player.playingChanged.connect(self._on_qt_playing)
        player.finished.connect(self._on_qt_finished)
        player.failed.connect(self._on_qt_failed)
        self._qt_player = player
        return player

    def _on_qt_position(self, value: int) -> None:
        if not self._qt_active:
            return
        self._last_position = max(0, int(value))
        self.positionChanged.emit(self._last_position)

    def _on_qt_duration(self, value: int) -> None:
        if self._qt_active:
            self.durationChanged.emit(int(value))

    def _on_qt_playing(self, playing: bool) -> None:
        if self._qt_active:
            self.playingChanged.emit(bool(playing))

    def _on_qt_finished(self) -> None:
        if not self._qt_active:
            return
        self._finish_emitted = True
        self._active = False
        self.playingChanged.emit(False)
        self.finished.emit()

    def _on_qt_failed(self, message: str) -> None:
        if self._qt_active:
            self.failed.emit(message)

    def _enter_qt_mode(self, position: float, playing: bool) -> None:
        player = self._ensure_qt_player()
        self._qt_active = True
        self._active = True
        self._finish_emitted = False
        self._timer.stop()
        if self._engine is not None:
            self._engine.stop()
        player.set_volume(self._volume)
        player.set_output_device(self._qt_device_token())
        player.set_rate(self._rate)
        start_at = max(0, int(position * 1000))
        self._last_position = start_at
        if self._is_url:
            player.play_url(self._source, start_at)
        else:
            player.play_file(Path(self._source), start_at)
        if not playing:
            player.pause()

    def _leave_qt_mode(self) -> None:
        player = self._qt_player
        if player is None:
            self._qt_active = False
            return
        position = player.position
        playing = player.is_playing
        self._qt_active = False
        player.clear()
        self._last_position = position
        if not self._active or not self._source or self._engine is None:
            return
        if not self._open(position / 1000):
            self._active = False
            self._timer.stop()
            self.playingChanged.emit(False)
            return
        self._active = True
        self._finish_emitted = False
        self._timer.start()
        duration = self.duration
        self._reported_duration = duration
        self.durationChanged.emit(duration)
        if not playing:
            self._engine.pause()
            self.playingChanged.emit(False)
        else:
            self.playingChanged.emit(True)
        self.positionChanged.emit(self.position)

    def _switch_to_qt(self) -> None:
        if self._qt_active or not self._source:
            return
        position = self.position
        playing = self.is_playing
        self._enter_qt_mode(position / 1000, playing)

    def _sync_speed_engine(self) -> None:
        if not self._active or not self._source:
            return
        if self._prefer_qt():
            if not self._qt_active:
                self._switch_to_qt()
        elif self._qt_active:
            self._leave_qt_mode()

    # -------------------------------------------------------------- команды

    def play_file(self, path: Path, start_at: int = 0) -> None:
        self._play(str(path), start_at, is_url=False)

    def play_url(self, url: str, start_at: int = 0) -> None:
        self._play(str(url), start_at, is_url=True)

    def _play(self, source: str, start_at: int, is_url: bool) -> None:
        if self._engine is None:
            self.failed.emit("BASS не загружен")
            return
        self._source = source
        self._is_url = is_url
        self._finish_emitted = False
        self._last_position = max(0, int(start_at))
        if self._prefer_qt():
            self._enter_qt_mode(max(0, int(start_at)) / 1000, True)
            return
        if self._qt_active:
            self._qt_active = False
            if self._qt_player is not None:
                self._qt_player.clear()
        if not self._open(max(0, int(start_at)) / 1000):
            return
        self._last_engine_error = ""
        self._active = True
        self._timer.start()
        self.durationChanged.emit(self.duration)
        self.positionChanged.emit(self.position)
        self.playingChanged.emit(True)
        self._reported_duration = self.duration

    def _open(self, position: float) -> bool:
        engine = self._engine
        if engine is None:
            return False
        try:
            engine.set_device(self._device_id)
            self._rate = max(0.5, min(1.5, self._rate))
            engine.set_rate(self._rate)
            engine.open(self._source, position, self._is_url)
            self._last_engine_error = ""
            return True
        except bass_audio.BassError as exc:
            if self._device_id:
                self._device_id = ""
                try:
                    engine.set_device("")
                    engine.set_rate(self._rate)
                    engine.open(self._source, position, self._is_url)
                    self.failed.emit(
                        "Выбранное устройство недоступно — "
                        "звук через систему"
                    )
                    return True
                except bass_audio.BassError:
                    pass
            self.failed.emit(str(exc))
            return False

    def toggle(self) -> None:
        if self._qt_active and self._qt_player is not None:
            self._qt_player.toggle()
            return
        if self._engine is None or not self._engine.has_stream:
            return
        if self._engine.playing:
            self.pause()
        else:
            try:
                resumed = self._engine.resume()
            except bass_audio.BassError as exc:
                self._emit_engine_error(exc)
                self.playingChanged.emit(False)
                return
            if not resumed:
                self.playingChanged.emit(False)
                return
            self.playingChanged.emit(True)

    def pause(self) -> None:
        if self._qt_active and self._qt_player is not None:
            self._qt_player.pause()
            return
        if self._engine is None:
            return
        try:
            self._engine.pause()
        except bass_audio.BassError as exc:
            self._emit_engine_error(exc)
            self.playingChanged.emit(self.is_playing)
            return
        self.playingChanged.emit(False)

    def stop(self) -> None:
        if self._qt_player is not None:
            self._qt_active = False
            self._qt_player.clear()
        if self._engine is not None:
            self._engine.stop()
        self._active = False
        self._timer.stop()
        self.playingChanged.emit(False)

    def clear(self) -> None:
        self.stop()
        self._source = ""
        self._is_url = False
        self._last_position = 0
        self._known_duration = 0

    def seek(self, ms: int) -> None:
        target = max(0, int(ms))
        if self._qt_active and self._qt_player is not None:
            self._qt_player.seek(target)
            self._last_position = target
            self.positionChanged.emit(target)
            return
        if self._is_url:
            # У интернет-потока нет перемотки.
            return
        if self._engine is None or not self._engine.has_stream:
            return
        try:
            self._engine.seek(target / 1000)
        except bass_audio.BassError as exc:
            self._emit_engine_error(exc)
            return
        self._last_position = target
        self.positionChanged.emit(target)

    def set_volume(self, percent: int) -> None:
        self._volume = max(0, min(100, int(percent)))
        if self._engine is not None:
            self._engine.set_volume(self._volume / 100)
        if self._qt_player is not None:
            self._qt_player.set_volume(self._volume)

    def set_rate(self, rate: float) -> None:
        self._rate = max(0.5, min(1.5, round(float(rate), 2)))
        if self._engine is not None:
            self._engine.set_rate(self._rate)
        if self._qt_player is not None:
            self._qt_player.set_rate(self._rate)
        self._sync_speed_engine()

    def set_tempo_engine(self, engine: str) -> None:
        """Выбирает BASS SoundTouch, Qt Signalsmith или автоматический режим."""
        self._tempo_engine = (
            engine if engine in {"auto", "bass", "qt"} else "auto"
        )
        self._sync_speed_engine()

    def set_output_device(self, device_id: str) -> None:
        new_id = str(device_id or "")
        if new_id and not new_id.startswith(
            ("ds:", "wasapi:", "wasapi-ex:", "asio:")
        ):
            new_id = ""
        if new_id == self._device_id:
            return
        previous = self._device_id
        self._device_id = new_id
        if not self._active or not self._source or self._engine is None:
            return
        if self._qt_active:
            self._engine.set_device(new_id)
            if self._qt_supported() and self._qt_player is not None:
                self._qt_player.set_output_device(self._qt_device_token())
                return
            self._leave_qt_mode()
            return
        try:
            position = self._engine.position()
        except bass_audio.BassError as exc:
            self._emit_engine_error(exc)
            position = self._last_position / 1000
        playing = self._engine.playing or self._engine.ended
        self._engine.stop()
        if self._open(position):
            self._active = True
            self._finish_emitted = False
            self._timer.start()
            self.durationChanged.emit(self.duration)
            if not playing:
                self._engine.pause()
                self.playingChanged.emit(False)
            else:
                self.playingChanged.emit(True)
            self._sync_speed_engine()
        else:
            self._device_id = previous
            if not self._open(position):
                self._active = False
                self._timer.stop()
                self.playingChanged.emit(False)

    # --------------------------------------------------------------- таймер

    def _tick(self) -> None:
        if self._qt_active or self._engine is None:
            return
        if not self._active:
            # Страховка: движок ещё играет, но таймер остановлен.
            if self._engine.has_stream and self._engine.playing:
                self._active = True
            else:
                return
        position = self.position
        self._last_position = position
        self.positionChanged.emit(position)
        duration = self.duration
        if duration > 0 and duration != self._reported_duration:
            self._reported_duration = duration
            self.durationChanged.emit(duration)
        if self._finish_emitted:
            return
        if duration > 0:
            # Для известной длительности конец определяем по позиции,
            # а не по синку BASS: синк может сработать от старого потока
            # после переключения устройства.
            if position >= duration - 50:
                self._finish_playback()
            elif self._engine.ended:
                self._engine.clear_ended()
            return
        if self._engine.ended:
            self._finish_playback()

    def _finish_playback(self) -> None:
        self._finish_emitted = True
        self._active = False
        self._timer.stop()
        self.playingChanged.emit(False)
        self.finished.emit()
