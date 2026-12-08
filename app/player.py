"""Плеер на QMediaPlayer."""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import QObject, QTimer, QUrl, Signal
from PySide6.QtMultimedia import QAudioOutput, QMediaDevices, QMediaPlayer


class Player(QObject):
    positionChanged = Signal(int)
    durationChanged = Signal(int)
    playingChanged = Signal(bool)
    finished = Signal()
    failed = Signal(str)

    def __init__(self, volume: int = 70, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._output_device_id = ""
        self._volume_level = max(0.0, min(1.0, volume / 100))
        self._muted_for_seek = False
        self._fade_step = 0
        self._fade_steps = 6
        self._audio = QAudioOutput(self)
        self._player = QMediaPlayer(self)
        self._player.setAudioOutput(self._audio)
        self._audio.setVolume(self._volume_level)

        # Плавное возвращение громкости после перемотки.
        self._fade_timer = QTimer(self)
        self._fade_timer.setInterval(20)
        self._fade_timer.timeout.connect(self._advance_fade)
        self._unmute_timer = QTimer(self)
        self._unmute_timer.setSingleShot(True)
        self._unmute_timer.timeout.connect(self._start_fade)

        # Следим за системным устройством вывода: при смене в Windows
        # переключаем звук на новое устройство без перезапуска.
        self._devices = QMediaDevices(self)
        self._devices.audioOutputsChanged.connect(
            self._follow_default_device
        )
        self._device_timer = QTimer(self)
        self._device_timer.setInterval(1200)
        self._device_timer.timeout.connect(self._follow_default_device)
        self._device_timer.start()
        self._follow_default_device()

        self._player.positionChanged.connect(self._on_position_changed)
        self._player.durationChanged.connect(
            lambda value: self.durationChanged.emit(int(value))
        )
        self._player.playbackStateChanged.connect(self._on_state)
        self._player.mediaStatusChanged.connect(self._on_status)
        self._player.errorOccurred.connect(self._on_error)
        self._current_path: Path | None = None
        self._start_at = 0
        self._rate = 1.0
        self._seek_hold = False
        self._seek_stage = 0
        self._seek_target = 0
        self._seek_step = QTimer(self)
        self._seek_step.setSingleShot(True)
        self._seek_step.timeout.connect(self._advance_seek)
        try:
            self._player.setPitchCompensation(True)
        except AttributeError:
            pass

    @property
    def has_source(self) -> bool:
        return not self._player.source().isEmpty()

    @property
    def is_playing(self) -> bool:
        return (
            self._player.playbackState()
            == QMediaPlayer.PlaybackState.PlayingState
        )

    @property
    def position(self) -> int:
        return int(self._player.position())

    @property
    def is_streaming(self) -> bool:
        return (
            self._current_path is None
            and not self._player.source().isEmpty()
        )

    @property
    def duration(self) -> int:
        return int(self._player.duration())

    @property
    def rate(self) -> float:
        return self._rate

    def set_rate(self, rate: float) -> None:
        value = max(0.5, min(1.5, round(float(rate), 2)))
        self._rate = value
        self._player.setPlaybackRate(value)

    def play_file(self, path: Path, start_at: int = 0) -> None:
        self._cancel_seek()
        self._current_path = path
        self._start_at = max(0, int(start_at))
        self._player.setSource(QUrl.fromLocalFile(str(path)))
        self._player.setPlaybackRate(self._rate)
        self._player.play()

    def play_url(self, url: str, start_at: int = 0) -> None:
        self._cancel_seek()
        self._current_path = None
        self._start_at = max(0, int(start_at))
        self._player.setSource(QUrl(url))
        self._player.setPlaybackRate(self._rate)
        self._player.play()
        if self._start_at > 0:
            value = self._start_at
            QTimer.singleShot(900, lambda: self._player.setPosition(value))

    def toggle(self) -> None:
        if self._player.source().isEmpty():
            return
        if self.is_playing:
            self.pause()
        else:
            self._cancel_seek()
            self._player.play()

    def pause(self) -> None:
        self._cancel_seek()
        self._player.pause()

    def stop(self) -> None:
        self._cancel_seek()
        self._player.stop()

    def clear(self) -> None:
        self._cancel_seek()
        self._player.stop()
        self._player.setSource(QUrl())
        self._current_path = None

    def seek(self, ms: int) -> None:
        target = max(0, int(ms))
        self._seek_step.stop()
        if not self.is_playing:
            self._seek_hold = False
            self._seek_stage = 0
            self._player.setPosition(target)
            return
        # НЕ МЕНЯТЬ: пауза перед перескоком убирает щелчки и хрип в начале
        # после перемотки. Порядок «пауза → позиция → играть» и задержки
        # 35/110 мс подобраны на слух; без них звук щёлкает.
        self._mute_for_seek()
        self._seek_target = target
        self._seek_hold = True
        self._seek_stage = 0
        self._player.pause()
        self._seek_step.start(35)

    def _advance_seek(self) -> None:
        if not self._seek_hold:
            return
        if self._seek_stage == 0:
            self._player.setPosition(self._seek_target)
            self._seek_stage = 1
            # НЕ МЕНЯТЬ: 110 мс дают буферу доготовиться после перемотки.
            self._seek_step.start(110)
            return
        self._seek_hold = False
        self._seek_stage = 0
        if not self._player.source().isEmpty():
            self._player.play()
            # Щелчок возникает при перезапуске медиапотока: держим звук
            # приглушённым и возвращаем громкость коротким фейдом.
            self._unmute_timer.start(80)
        else:
            self._restore_audio()

    def _mute_for_seek(self) -> None:
        self._unmute_timer.stop()
        self._fade_timer.stop()
        if self._muted_for_seek:
            return
        self._muted_for_seek = True
        self._audio.setVolume(0.0)

    def _start_fade(self) -> None:
        if not self._muted_for_seek:
            return
        self._fade_step = 0
        self._fade_timer.start()

    def _advance_fade(self) -> None:
        if not self._muted_for_seek:
            self._fade_timer.stop()
            return
        self._fade_step += 1
        ratio = min(1.0, self._fade_step / self._fade_steps)
        self._audio.setVolume(self._volume_level * ratio)
        if ratio >= 1.0:
            self._fade_timer.stop()
            self._muted_for_seek = False
            self._audio.setVolume(self._volume_level)

    def _restore_audio(self) -> None:
        self._unmute_timer.stop()
        self._fade_timer.stop()
        self._muted_for_seek = False
        self._audio.setVolume(self._volume_level)

    def _cancel_seek(self) -> None:
        self._seek_step.stop()
        self._seek_hold = False
        self._seek_stage = 0
        self._restore_audio()

    def set_volume(self, percent: int) -> None:
        value = max(0, min(100, int(percent)))
        self._volume_level = value / 100
        if not self._muted_for_seek:
            self._audio.setVolume(self._volume_level)

    @property
    def output_device_id(self) -> str:
        return self._output_device_id

    def set_output_device(self, device_id: str) -> None:
        """Выбирает устройство вывода; пустая строка — системное."""
        self._output_device_id = str(device_id or "")
        self._follow_default_device()

    def _follow_default_device(self, *_args) -> None:  # noqa: ANN002
        device = self._preferred_device()
        if device is None or device.isNull():
            device = QMediaDevices.defaultAudioOutput()
        if device.isNull():
            return
        if self._audio.device() != device:
            self._audio.setDevice(device)

    def _preferred_device(self):  # noqa: ANN201
        wanted = self._output_device_id
        if not wanted:
            return None
        try:
            for device in QMediaDevices.audioOutputs():
                if bytes(device.id()).decode("utf-8", "ignore") == wanted:
                    return device
        except Exception:  # noqa: BLE001
            return None
        return None

    def _on_state(self, state) -> None:  # noqa: ANN001
        playing = state == QMediaPlayer.PlaybackState.PlayingState
        if self._seek_hold and not playing:
            return
        self.playingChanged.emit(playing)

    def _on_position_changed(self, value) -> None:  # noqa: ANN001
        if self._seek_hold:
            return
        self.positionChanged.emit(int(value))

    def _on_status(self, status) -> None:  # noqa: ANN001
        if self._start_at > 0 and status in (
            QMediaPlayer.MediaStatus.LoadedMedia,
            QMediaPlayer.MediaStatus.BufferedMedia,
        ):
            self._player.setPosition(self._start_at)
            self._start_at = 0
        if status == QMediaPlayer.MediaStatus.EndOfMedia:
            self.finished.emit()

    def _on_error(self, error, message: str) -> None:  # noqa: ANN001
        if error == QMediaPlayer.Error.NoError:
            return
        self.failed.emit(message or "Не удалось воспроизвести трек.")


def create_player(
    volume: int = 70, parent: QObject | None = None
) -> QObject:
    """BASS (DirectSound/WASAPI/ASIO), если доступен, иначе Qt-плеер."""
    try:
        from app.bass_player import BassPlayer

        if BassPlayer.supported():
            return BassPlayer(volume, parent)
    except Exception:  # noqa: BLE001
        pass
    return Player(volume, parent)
