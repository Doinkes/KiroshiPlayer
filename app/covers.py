"""Загрузка и отрисовка обложек без внешних зависимостей."""

from __future__ import annotations

import hashlib
import threading
import time
from collections import OrderedDict

from PySide6.QtCore import (
    QEvent,
    QObject,
    QRectF,
    QSize,
    Qt,
    QTimer,
    QUrl,
    Signal,
)
from PySide6.QtGui import (
    QColor,
    QFont,
    QImage,
    QImageReader,
    QLinearGradient,
    QPainter,
    QPainterPath,
    QPalette,
    QPixmap,
)
from PySide6.QtNetwork import (
    QNetworkAccessManager,
    QNetworkReply,
    QNetworkRequest,
)
from PySide6.QtWidgets import QWidget

from app.animated_cover import (
    COVER_MODE_CASE,
    COVER_MODE_DISC,
    SCALE,
    animated_overlay,
    art_supersample_factor,
    cover_geometry,
    paint_animated_cover,
    reset_spin_boost,
    spin_degrees_between,
    spin_motion_blur_strength,
    spin_size_speed_scale,
)
from app.animation_rate import (
    animation_rate_bus,
    configure_animation_timer,
)
from app.blank_covers import (
    render_blank_cover_surface,
    render_generated_cover_print_url,
    render_generated_cover_url,
)
from app.config import COVER_CACHE_DIR
from app.generated_covers import (
    cover_variant_for_digest,
    parse_generated_cover_url,
)
from app.workers import run_task


def _prepare_disc_source(source: QPixmap, target_px: int) -> QPixmap:
    """Готовит квадрат обложки под физический размер печати диска.

    Сильное сужение большой картинки за один проход даёт рябь, поэтому
    уменьшаем постепенно вдвое с гладкой фильтрацией.
    """
    width = source.width()
    height = source.height()
    side = min(width, height)
    target = max(16, int(target_px))
    if side <= 0 or side <= target:
        return source
    x = (width - side) // 2
    y = (height - side) // 2
    pixmap = source.copy(x, y, side, side)
    current = side
    while current >= target * 2:
        current = max(target, current // 2)
        pixmap = pixmap.scaled(
            current,
            current,
            Qt.AspectRatioMode.IgnoreAspectRatio,
            Qt.TransformationMode.SmoothTransformation,
        )
    if current != target:
        pixmap = pixmap.scaled(
            target,
            target,
            Qt.AspectRatioMode.IgnoreAspectRatio,
            Qt.TransformationMode.SmoothTransformation,
        )
    return pixmap


_DISC_SOURCE_CACHE: OrderedDict[tuple[int, int], QPixmap] = OrderedDict()
_DISC_SOURCE_CACHE_PIXELS = 16_000_000
_GENERATED_LAYER_CACHE: OrderedDict[tuple, QPixmap] = OrderedDict()
_GENERATED_LAYER_CACHE_PIXELS = 12_000_000


def _remember_pixmap_cache(
    cache: OrderedDict,
    key: tuple,
    pixmap: QPixmap,
    max_pixels: int,
) -> QPixmap:
    cache[key] = pixmap
    cache.move_to_end(key)
    total = sum(
        item.width() * item.height() for item in cache.values()
    )
    while len(cache) > 1 and total > max_pixels:
        _old_key, old = cache.popitem(last=False)
        total -= old.width() * old.height()
    return pixmap


def _prepare_disc_source_cached(
    source: QPixmap, target_px: int
) -> QPixmap:
    target = max(16, int(target_px))
    key = (source.cacheKey(), target)
    cached = _DISC_SOURCE_CACHE.get(key)
    if cached is not None:
        _DISC_SOURCE_CACHE.move_to_end(key)
        return cached
    prepared = _prepare_disc_source(source, target)
    return _remember_pixmap_cache(
        _DISC_SOURCE_CACHE,
        key,
        prepared,
        _DISC_SOURCE_CACHE_PIXELS,
    )


_GENERATED_PRINT_LOCK = threading.RLock()
_GENERATED_PRINT_IMAGES: OrderedDict[tuple[str, str], QImage] = OrderedDict()
_GENERATED_PRINT_IMAGE_PIXELS = 12_000_000
_GENERATED_PRINT_SOURCES: OrderedDict[tuple[str, str], QPixmap] = (
    OrderedDict()
)
_GENERATED_PRINT_WAITERS: dict[tuple[str, str], list] = {}
_EMPTY_ANIM_PIXMAP: QPixmap | None = None


def _empty_anim_pixmap() -> QPixmap:
    global _EMPTY_ANIM_PIXMAP
    if _EMPTY_ANIM_PIXMAP is None:
        pixmap = QPixmap(8, 8)
        pixmap.fill(Qt.GlobalColor.transparent)
        _EMPTY_ANIM_PIXMAP = pixmap
    return _EMPTY_ANIM_PIXMAP


def _remember_generated_print_image(
    url: str, size: str, image: QImage | None = None
) -> None:
    key = (url, size)
    if image is None:
        try:
            image = render_generated_cover_print_url(url, size)
        except Exception:  # noqa: BLE001
            return
    if image is None or image.isNull():
        return
    with _GENERATED_PRINT_LOCK:
        _GENERATED_PRINT_IMAGES[key] = image
        _GENERATED_PRINT_IMAGES.move_to_end(key)
        total = sum(
            item.width() * item.height()
            for item in _GENERATED_PRINT_IMAGES.values()
        )
        while (
            len(_GENERATED_PRINT_IMAGES) > 1
            and total > _GENERATED_PRINT_IMAGE_PIXELS
        ):
            _old_key, old = _GENERATED_PRINT_IMAGES.popitem(last=False)
            total -= old.width() * old.height()


def _request_generated_print_image(
    url: str, size: str, on_ready
) -> None:  # noqa: ANN001
    key = (url, size)
    with _GENERATED_PRINT_LOCK:
        if key in _GENERATED_PRINT_IMAGES:
            ready_now = True
        else:
            ready_now = False
            _GENERATED_PRINT_WAITERS.setdefault(key, []).append(on_ready)
    if ready_now:
        try:
            on_ready()
        except RuntimeError:
            pass
        return

    def done(image) -> None:  # noqa: ANN001
        with _GENERATED_PRINT_LOCK:
            callbacks = _GENERATED_PRINT_WAITERS.pop(key, [])
        _remember_generated_print_image(url, size, image)
        for callback in callbacks:
            try:
                callback()
            except RuntimeError:
                pass

    def failed(_message: str) -> None:
        with _GENERATED_PRINT_LOCK:
            _GENERATED_PRINT_WAITERS.pop(key, None)

    run_task(
        render_generated_cover_print_url,
        url,
        size,
        on_done=done,
        on_error=failed,
    )


def _generated_print_source_pixmap(url: str, size: str) -> QPixmap | None:
    key = (url, size)
    cached = _GENERATED_PRINT_SOURCES.get(key)
    if cached is not None:
        _GENERATED_PRINT_SOURCES.move_to_end(key)
        return cached
    with _GENERATED_PRINT_LOCK:
        image = _GENERATED_PRINT_IMAGES.get(key)
    if image is None or image.isNull():
        return None
    pixmap = QPixmap.fromImage(image)
    return _remember_pixmap_cache(
        _GENERATED_PRINT_SOURCES,
        key,
        pixmap,
        _GENERATED_PRINT_IMAGE_PIXELS,
    )


def _generated_surface_pixmap(variant: int, pixel_size: int) -> QPixmap:
    px = max(16, int(pixel_size))
    key = ("surface", int(variant), px)
    cached = _GENERATED_LAYER_CACHE.get(key)
    if cached is not None:
        _GENERATED_LAYER_CACHE.move_to_end(key)
        return cached
    pixmap = QPixmap.fromImage(
        render_blank_cover_surface(px, variant)
    )
    return _remember_pixmap_cache(
        _GENERATED_LAYER_CACHE,
        key,
        pixmap,
        _GENERATED_LAYER_CACHE_PIXELS,
    )


class CoverLoader(QObject):
    """Общий загрузчик обложек с кэшем в памяти и на диске."""

    ready = Signal(str, QPixmap)
    failed = Signal(str)
    idle = Signal()

    MEMORY_LIMIT_ITEMS = 512
    MEMORY_LIMIT_BYTES = 64 * 1024 * 1024
    # Готовые скруглённые обложки — то, что реально рисуется в плитках.
    # Запас должен вмещать хотя бы пару экранов на 4K при масштабе 200 %.
    RENDERED_LIMIT_ITEMS = 2048
    RENDERED_LIMIT_BYTES = 192 * 1024 * 1024

    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._nam = QNetworkAccessManager(self)
        self._memory: OrderedDict[str, QPixmap] = OrderedDict()
        self._memory_bytes = 0
        self._rendered: OrderedDict[
            tuple[str, int, int, float], QPixmap
        ] = OrderedDict()
        self._rendered_bytes = 0
        self._pending: set[str] = set()
        # Счётчики нужны, чтобы отменять декодирование обложек, которые
        # успели уехать за пределы экрана во время быстрой прокрутки.
        self._refs: dict[str, int] = {}
        self._tokens: dict[str, int] = {}
        self._token_seq = 0

    @staticmethod
    def key_for(url: str, size: str) -> str:
        return f"{size}|{url}"

    @staticmethod
    def _estimated_bytes(pixmap: QPixmap) -> int:
        return max(1, pixmap.width()) * max(1, pixmap.height()) * 4

    def _remember(self, key: str, pixmap: QPixmap) -> None:
        previous = self._memory.pop(key, None)
        if previous is not None:
            self._memory_bytes -= self._estimated_bytes(previous)
        self._memory[key] = pixmap
        self._memory_bytes += self._estimated_bytes(pixmap)
        while len(self._memory) > 1 and (
            len(self._memory) > self.MEMORY_LIMIT_ITEMS
            or self._memory_bytes > self.MEMORY_LIMIT_BYTES
        ):
            _old_key, old_pixmap = self._memory.popitem(last=False)
            self._memory_bytes -= self._estimated_bytes(old_pixmap)
        self._memory_bytes = max(0, self._memory_bytes)

    @staticmethod
    def _rendered_key(
        key: str,
        side: int,
        radius: int,
        device_ratio: float,
    ) -> tuple[tuple[str, int, int, float], int, int]:
        ratio = max(1.0, float(device_ratio))
        side = max(1, int(round(max(1, int(side)) * ratio)))
        radius = max(0, int(round(max(0, int(radius)) * ratio)))
        return (key, side, radius, round(ratio, 2)), side, radius

    def rendered_cached(
        self,
        key: str,
        side: int,
        radius: int,
        device_ratio: float = 1.0,
    ) -> QPixmap | None:
        """Уже готовая обложка без обращения к исходнику."""
        cache_key, _side, _radius = self._rendered_key(
            key, side, radius, device_ratio
        )
        cached = self._rendered.get(cache_key)
        if cached is not None:
            self._rendered.move_to_end(cache_key)
        return cached

    def rendered_cover(
        self,
        key: str,
        side: int,
        source: QPixmap,
        radius: int,
        device_ratio: float = 1.0,
    ) -> QPixmap:
        """Готовая скруглённая обложка для повторного использования.

        Размер считается в физических пикселях экрана: иначе на экранах
        с масштабом 125–200 % Qt растягивает готовую плитку и обложка
        выглядит мыльной.
        """
        ratio = max(1.0, float(device_ratio))
        cache_key, side, radius = self._rendered_key(
            key, side, radius, ratio
        )
        cached = self._rendered.get(cache_key)
        if cached is not None:
            self._rendered.move_to_end(cache_key)
            return cached

        scaled = source.scaled(
            side,
            side,
            Qt.AspectRatioMode.KeepAspectRatioByExpanding,
            Qt.TransformationMode.SmoothTransformation,
        )
        x = max(0, (scaled.width() - side) // 2)
        y = max(0, (scaled.height() - side) // 2)
        cropped = scaled.copy(x, y, side, side)

        target = QPixmap(side, side)
        target.fill(Qt.GlobalColor.transparent)
        painter = QPainter(target)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
        rect = QRectF(0, 0, side, side)
        path = QPainterPath()
        path.addRoundedRect(rect, radius, radius)
        painter.setClipPath(path)
        painter.drawPixmap(0, 0, cropped)
        painter.setClipping(False)
        painter.setPen(QColor(255, 255, 255, 14))
        painter.drawPath(path)
        painter.end()
        target.setDevicePixelRatio(ratio)

        self._rendered[cache_key] = target
        self._rendered_bytes += self._estimated_bytes(target)
        while len(self._rendered) > 1 and (
            len(self._rendered) > self.RENDERED_LIMIT_ITEMS
            or self._rendered_bytes > self.RENDERED_LIMIT_BYTES
        ):
            _old_key, old_pixmap = self._rendered.popitem(last=False)
            self._rendered_bytes -= self._estimated_bytes(old_pixmap)
        self._rendered_bytes = max(0, self._rendered_bytes)
        return target

    @staticmethod
    def _parse_size(size: str) -> tuple[int, int]:
        try:
            width_text, height_text = size.split("x", 1)
            return max(0, int(width_text)), max(0, int(height_text))
        except (AttributeError, ValueError):
            return 0, 0

    @staticmethod
    def _fit_image(image: QImage, size: str) -> QImage:
        width, height = CoverLoader._parse_size(size)
        if width <= 0 or height <= 0:
            return image
        if image.width() <= width and image.height() <= height:
            return image
        return image.scaled(
            width,
            height,
            Qt.AspectRatioMode.KeepAspectRatio,
            Qt.TransformationMode.SmoothTransformation,
        )

    @staticmethod
    def _read_image(path: str, size: str) -> QImage | None:
        reader = QImageReader(path)
        reader.setAutoTransform(True)
        width, height = CoverLoader._parse_size(size)
        source_size = reader.size()
        if (
            source_size.isValid()
            and width > 0
            and height > 0
            and (
                source_size.width() > width
                or source_size.height() > height
            )
        ):
            reader.setScaledSize(
                source_size.scaled(
                    QSize(width, height),
                    Qt.AspectRatioMode.KeepAspectRatio,
                )
            )
        image = reader.read()
        if image.isNull():
            return None
        return CoverLoader._fit_image(image, size)

    @staticmethod
    def _decode_local(
        key: str, token: int, path: str, size: str
    ) -> tuple[str, int, QImage | None]:
        try:
            image = CoverLoader._read_image(path, size)
        except Exception:  # noqa: BLE001
            image = None
        return key, token, image

    @staticmethod
    def _decode_path(
        key: str, token: int, path: str, size: str
    ) -> tuple[str, int, QImage | None]:
        return CoverLoader._decode_local(key, token, path, size)

    @staticmethod
    def _decode_remote(
        key: str,
        token: int,
        data: bytes,
        size: str,
        disk_path,  # noqa: ANN001
    ) -> tuple[str, int, QImage | None]:
        try:
            image = QImage.fromData(data)
            if image.isNull():
                return key, token, None
            image = CoverLoader._fit_image(image, size)
            try:
                disk_path.parent.mkdir(parents=True, exist_ok=True)
                disk_path.write_bytes(data)
            except OSError:
                pass
            return key, token, image
        except Exception:  # noqa: BLE001
            return key, token, None

    @staticmethod
    def _generate(
        key: str, token: int, url: str, size: str
    ) -> tuple[str, int, QImage | None]:
        """Рисует квадратную обложку-болванку для трека без обложки."""
        try:
            image = render_generated_cover_url(url, size)
            if image.isNull():
                return key, token, None
            _remember_generated_print_image(url, size)
            return key, token, image
        except Exception:  # noqa: BLE001
            return key, token, None

    def request(self, url: str, size: str = "200x200") -> None:
        if not url:
            return
        key = self.key_for(url, size)
        cached = self._memory.get(key)
        if cached is not None:
            self._memory.move_to_end(key)
            self.ready.emit(key, cached)
            return
        self._refs[key] = self._refs.get(key, 0) + 1
        if key in self._pending:
            return
        self._pending.add(key)
        self._token_seq += 1
        token = self._token_seq
        self._tokens[key] = token
        self._start_load(key, url, size, token)

    def release_key(self, key: str) -> None:
        """Отменяет загрузку, если обложка больше никому не нужна."""
        if not key:
            return
        refs = self._refs.get(key, 0)
        if refs <= 0:
            return
        if refs > 1:
            self._refs[key] = refs - 1
            return
        self._drop_pending(key)

    def _drop_pending(self, key: str) -> None:
        self._refs.pop(key, None)
        self._pending.discard(key)
        self._tokens.pop(key, None)
        if not self._pending:
            self.idle.emit()

    def has_pending(self) -> bool:
        return bool(self._pending)

    def is_pending(self, key: str) -> bool:
        return bool(key) and key in self._pending

    def _start_load(
        self, key: str, url: str, size: str, token: int
    ) -> None:
        if url.startswith("local-cover:"):
            path = url[len("local-cover:") :]
            run_task(
                self._decode_local,
                key,
                token,
                path,
                size,
                on_done=self._on_image_loaded,
            )
            return
        if url.startswith("generated-cover:"):
            run_task(
                self._generate,
                key,
                token,
                url,
                size,
                on_done=self._on_image_loaded,
            )
            return

        digest = hashlib.md5(key.encode("utf-8")).hexdigest()  # noqa: S324
        disk_path = COVER_CACHE_DIR / f"{digest}.img"
        if disk_path.exists():
            run_task(
                self._decode_path,
                key,
                token,
                str(disk_path),
                size,
                on_done=self._on_image_loaded,
            )
            return

        request = QNetworkRequest(QUrl(url))
        request.setAttribute(
            QNetworkRequest.Attribute.RedirectPolicyAttribute,
            QNetworkRequest.RedirectPolicy.NoLessSafeRedirectPolicy,
        )
        request.setRawHeader(b"User-Agent", b"KiroshiPlayer/1.0")
        reply = self._nam.get(request)
        reply.finished.connect(
            lambda: self._on_finished(
                key, disk_path, reply, token, size
            )
        )

    def _on_image_loaded(self, payload) -> None:  # noqa: ANN001
        if not isinstance(payload, tuple) or len(payload) != 3:
            return
        key, token, image = payload
        if key not in self._pending or self._tokens.get(key) != token:
            return
        self._drop_pending(key)
        if image is None or image.isNull():
            self.failed.emit(key)
            return
        pixmap = QPixmap.fromImage(image)
        if pixmap.isNull():
            self.failed.emit(key)
            return
        self._remember(key, pixmap)
        self.ready.emit(key, pixmap)

    def _on_finished(
        self,
        key: str,
        disk_path,  # noqa: ANN001
        reply: QNetworkReply,
        token: int,
        size: str,
    ) -> None:
        try:
            if self._tokens.get(key) != token:
                return
            if reply.error() != QNetworkReply.NetworkError.NoError:
                self._drop_pending(key)
                self.failed.emit(key)
                return
            data = bytes(reply.readAll().data())
            if not data:
                self._drop_pending(key)
                self.failed.emit(key)
                return
            run_task(
                self._decode_remote,
                key,
                token,
                data,
                size,
                disk_path,
                on_done=self._on_image_loaded,
            )
        finally:
            reply.deleteLater()

    def clear_memory(self) -> None:
        """Сбрасывает кэш готовых обложек, не отменяя текущие загрузки."""
        self._memory.clear()
        self._memory_bytes = 0
        self._rendered.clear()
        self._rendered_bytes = 0

    def cleanup(self) -> None:
        self._memory.clear()
        self._memory_bytes = 0
        self._rendered.clear()
        self._rendered_bytes = 0
        self._pending.clear()
        self._refs.clear()
        self._tokens.clear()


class CoverView(QWidget):
    """Обложка со скруглёнными углами и аккуратным плейсхолдером."""

    pixmapChanged = Signal(QPixmap)
    COVER_RETRY_DELAYS_MS = (400, 1200, 3000)

    def __init__(
        self,
        loader: CoverLoader,
        size: int = 48,
        radius: int = 10,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._loader = loader
        self._radius = radius
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_NoSystemBackground, True)
        palette = self.palette()
        palette.setColor(
            QPalette.ColorRole.Window, Qt.GlobalColor.transparent
        )
        palette.setColor(
            QPalette.ColorRole.Base, Qt.GlobalColor.transparent
        )
        self.setPalette(palette)
        self.setAutoFillBackground(False)
        self._pixmap: QPixmap | None = None
        self._rendered: QPixmap | None = None
        self._key = ""
        self._url = ""
        self._size = "200x200"
        self._requested = False
        self._animated_mode: str | None = None
        self._disc_source: QPixmap | None = None
        self._disc_source_key: tuple[int, int] | None = None
        self._static_anim_pixmap: QPixmap | None = None
        self._static_anim_key: tuple | None = None
        self._spin_requested = False
        self._spin_angle = 0.0
        self._last_spin_tick = 0.0
        self._spin_timer = QTimer(self)
        self._spin_timer.setInterval(16)
        self._spin_timer.timeout.connect(self._advance_spin)
        animation_rate_bus().changed.connect(self._sync_spin_timer_rate)
        self._sync_spin_timer_rate()
        self._cover_retry_timer = QTimer(self)
        self._cover_retry_timer.setSingleShot(True)
        self._cover_retry_timer.timeout.connect(
            self._retry_cover_after_failure
        )
        self._cover_retry_attempts = 0
        self.setFixedSize(size, size)
        loader.ready.connect(self._on_ready)
        loader.failed.connect(self._on_load_failed)

    # ------------------------------------------------------- animated cover

    @property
    def animated_mode(self) -> str | None:
        return self._animated_mode

    @property
    def spin_angle(self) -> float:
        return self._spin_angle

    def reset_spin_angle(self) -> None:
        """Сбрасывает угол диска и раскрутку (например, при смене трека)."""
        reset_spin_boost()
        if self._spin_angle != 0.0:
            self._spin_angle = 0.0
            self._static_anim_pixmap = None
            self._static_anim_key = None
            self.update()

    @property
    def is_spinning(self) -> bool:
        return self._spin_timer.isActive()

    def set_animated_mode(self, mode: str | None) -> None:
        """Переключает обложку между обычной и анимированным диском."""
        if mode not in (None, COVER_MODE_DISC, COVER_MODE_CASE):
            mode = None
        if mode == self._animated_mode:
            self._sync_spin_timer()
            return
        self._animated_mode = mode
        self._rendered = None
        self._static_anim_pixmap = None
        self._static_anim_key = None
        if (
            mode is not None
            and self._pixmap is None
            and self._key
            and not self._requested
        ):
            self._ensure_source()
        self._sync_spin_timer()
        self.update()

    def set_spinning(self, spinning: bool) -> None:
        spinning = bool(spinning)
        if spinning == self._spin_requested:
            self._sync_spin_timer()
            return
        self._spin_requested = spinning
        self._sync_spin_timer()

    def _sync_spin_timer(self) -> None:
        should = (
            self._animated_mode is not None
            and self._spin_requested
            and self.isVisible()
        )
        if should:
            if not self._spin_timer.isActive():
                self._last_spin_tick = time.perf_counter()
                self._spin_timer.start()
        elif self._spin_timer.isActive():
            self._spin_timer.stop()

    def _spin_speed_scale(self) -> float:
        side = min(self.width(), self.height())
        return spin_size_speed_scale(side)

    def _advance_spin(self) -> None:
        now = time.perf_counter()
        started = self._last_spin_tick
        raw_dt = now - started
        self._last_spin_tick = now
        if raw_dt <= 0.0:
            return
        end_time = now if raw_dt <= 0.1 else started + 0.1
        # Точный интеграл скорости: при перемотке диск резко ускоряется
        # и плавно возвращается к скорости воспроизведения. Крупные
        # диски вращаются медленнее, чтобы обложка не мерцала.
        degrees = (
            spin_degrees_between(started, end_time)
            * self._spin_speed_scale()
        )
        self._spin_angle = (self._spin_angle + degrees) % 360.0
        self.update()

    def _sync_spin_timer_rate(self) -> None:
        try:
            screen = self.screen()
        except RuntimeError:
            screen = None
        configure_animation_timer(self._spin_timer, screen)

    def showEvent(self, event) -> None:  # noqa: N802, ANN001
        super().showEvent(event)
        self._sync_spin_timer_rate()
        self._sync_spin_timer()
        if self.is_cover_missing() and not self._requested:
            self.retry_missing_cover()

    def hideEvent(self, event) -> None:  # noqa: N802, ANN001
        self._spin_timer.stop()
        super().hideEvent(event)

    def _disc_source_for_size(
        self, source: QPixmap, supersample: int = 1
    ) -> QPixmap:
        """Уменьшает исходник печати под физический размер диска."""
        mode = self._animated_mode
        if mode is None:
            return source
        dpr = max(1.0, self.devicePixelRatioF())
        side = max(1.0, min(float(self.width()), float(self.height())))
        radius = cover_geometry(mode)[2]
        target_px = max(
            16,
            int(
                round(
                    side
                    * dpr
                    * (2.0 * radius / SCALE)
                    * max(1, int(supersample))
                )
            ),
        )
        key = (source.cacheKey(), target_px)
        if (
            self._disc_source is not None
            and self._disc_source_key == key
        ):
            return self._disc_source
        prepared = _prepare_disc_source_cached(source, target_px)
        self._disc_source = prepared
        self._disc_source_key = key
        return prepared

    def _motion_blur_strength(self) -> float:
        # Смаз относится только к реально вращающемуся диску: наведение
        # на соседние неподвижные обложки не должно его включать.
        if not self._spin_timer.isActive():
            return 0.0
        return spin_motion_blur_strength(
            fast_boost_fade=(self._url or "").startswith(
                "generated-cover:"
            )
        )

    def _generated_cover_info(self) -> tuple[int, str] | None:
        url = self._url or ""
        if not url.startswith("generated-cover:"):
            return None
        digest, title = parse_generated_cover_url(url)
        return cover_variant_for_digest(digest), title

    def _generated_cover_layers(
        self, mode: str, supersample: int
    ) -> tuple[QPixmap, QPixmap] | None:
        """Печать и неподвижная поверхность болванки для диска."""
        info = self._generated_cover_info()
        if info is None:
            return None
        variant, title = info
        dpr = max(1.0, self.devicePixelRatioF())
        side = max(1.0, min(float(self.width()), float(self.height())))
        radius = cover_geometry(mode)[2]
        print_px = max(
            16,
            int(
                round(
                    side
                    * dpr
                    * (2.0 * radius / SCALE)
                    * max(1, int(supersample))
                )
            ),
        )
        print_source = _generated_print_source_pixmap(self._url, self._size)
        if print_source is not None:
            print_pixmap = _prepare_disc_source_cached(
                print_source, print_px
            )
        else:
            print_pixmap = _empty_anim_pixmap()
        surface_px = max(16, int(round(side * dpr)))
        surface = _generated_surface_pixmap(variant, surface_px)
        return print_pixmap, surface

    def _animated_cache_key(
        self, mode: str, width: int, height: int, dpr: float
    ) -> tuple:
        if self._generated_cover_info() is not None:
            source_key: object = ("generated", self._url)
        else:
            pixmap = self._pixmap
            source_key = (
                "pixmap",
                pixmap.cacheKey()
                if pixmap is not None and not pixmap.isNull()
                else 0,
            )
        return (
            mode,
            width,
            height,
            round(max(1.0, dpr), 3),
            round(self._spin_angle % 360.0, 4),
            source_key,
        )

    def _paint_animated(self) -> None:
        mode = self._animated_mode
        if mode is None:
            return
        if self._pixmap is None and not self._requested:
            self._ensure_source()
        width = max(1, int(self.width()))
        height = max(1, int(self.height()))
        dpr = max(1.0, self.devicePixelRatioF())
        side = float(min(width, height))
        spinning = self._spin_timer.isActive()
        blur = self._motion_blur_strength()

        if not spinning:
            cache_key = self._animated_cache_key(
                mode, width, height, dpr
            )
            cached = self._static_anim_pixmap
            if cached is not None and self._static_anim_key == cache_key:
                painter = QPainter(self)
                painter.drawPixmap(0, 0, cached)
                painter.end()
                return
            angle_mod = self._spin_angle % 90.0
            axis_aligned = min(angle_mod, 90.0 - angle_mod) < 0.01
            supersample = (
                1
                if axis_aligned
                else art_supersample_factor(side, dpr, 0.0)
            )
        else:
            cache_key = None
            supersample = art_supersample_factor(side, dpr, blur)

        backdrop: QPixmap | None = None
        generated = self._generated_cover_layers(mode, supersample)
        if generated is not None:
            source, backdrop = generated
        else:
            source = self._pixmap
            if source is not None and source.isNull():
                source = None
            if source is not None:
                source = self._disc_source_for_size(source, supersample)

        if not spinning:
            px_w = max(1, int(round(width * dpr)))
            px_h = max(1, int(round(height * dpr)))
            frame = QPixmap(px_w, px_h)
            frame.fill(Qt.GlobalColor.transparent)
            frame.setDevicePixelRatio(dpr)
            frame_painter = QPainter(frame)
            frame_painter.setRenderHint(
                QPainter.RenderHint.Antialiasing, True
            )
            frame_painter.setRenderHint(
                QPainter.RenderHint.SmoothPixmapTransform, True
            )
            overlay = animated_overlay(mode, side, dpr)
            paint_animated_cover(
                frame_painter,
                width,
                height,
                mode,
                self._spin_angle,
                source,
                overlay,
                0.0,
                supersample,
                backdrop,
            )
            frame_painter.end()
            self._static_anim_pixmap = frame
            self._static_anim_key = cache_key
            painter = QPainter(self)
            painter.drawPixmap(0, 0, frame)
            painter.end()
            return

        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setRenderHint(
            QPainter.RenderHint.SmoothPixmapTransform, True
        )
        overlay = animated_overlay(mode, side, dpr)
        paint_animated_cover(
            painter,
            width,
            height,
            mode,
            self._spin_angle,
            source,
            overlay,
            blur,
            supersample,
            backdrop,
        )
        painter.end()

    def set_url(self, url: str, size: str = "200x200") -> None:
        key = CoverLoader.key_for(url, size) if url else ""
        if key == self._key:
            return
        self._release_request()
        self._cover_retry_timer.stop()
        self._cover_retry_attempts = 0
        self._key = key
        self._url = url
        self._size = size
        self._pixmap = None
        self._rendered = None
        self._disc_source = None
        self._disc_source_key = None
        self._static_anim_pixmap = None
        self._static_anim_key = None
        if key:
            if self._animated_mode is not None:
                self._ensure_source()
            else:
                self._try_cached_rendered()
                if self._rendered is None:
                    self._ensure_source()
        self.update()

    def set_pixmap(self, pixmap: QPixmap | None) -> None:
        self._release_request()
        self._cover_retry_timer.stop()
        self._cover_retry_attempts = 0
        self._key = ""
        self._url = ""
        self._pixmap = pixmap
        self._rendered = None
        self._disc_source = None
        self._disc_source_key = None
        self._static_anim_pixmap = None
        self._static_anim_key = None
        self.update()
        if pixmap is not None and not pixmap.isNull():
            self.pixmapChanged.emit(pixmap)

    def clear(self) -> None:
        """Забывает обложку и отменяет её загрузку (для пула плиток)."""
        self._release_request()
        self._cover_retry_timer.stop()
        self._cover_retry_attempts = 0
        self._spin_timer.stop()
        self._spin_requested = False
        self._key = ""
        self._url = ""
        self._pixmap = None
        self._rendered = None
        self._disc_source = None
        self._disc_source_key = None
        self._static_anim_pixmap = None
        self._static_anim_key = None
        self.update()

    def _release_request(self) -> None:
        if self._key and self._requested:
            self._loader.release_key(self._key)
        self._requested = False

    def _ensure_source(self) -> None:
        if self._pixmap is not None or not self._key or self._requested:
            return
        self._requested = True
        self._loader.request(self._url, self._size)

    def _try_cached_rendered(self) -> bool:
        if not self._key or self.width() <= 0:
            return False
        pixmap = self._loader.rendered_cached(
            self._key,
            self.width(),
            self._radius,
            self.devicePixelRatioF(),
        )
        if pixmap is None:
            return False
        self._rendered = pixmap
        return True

    def is_cover_missing(self) -> bool:
        """Нужна ли обложка, но ни исходника, ни готовой картинки ещё нет."""
        if not self._key:
            return False
        return self._pixmap is None and self._rendered is None

    def retry_missing_cover(self) -> bool:
        """Проверяет отсутствующую обложку и запускает загрузку заново."""
        if not self.is_cover_missing():
            return False
        if self._requested and self._loader.is_pending(self._key):
            return False
        self._requested = False
        self._cover_retry_timer.stop()
        self._cover_retry_attempts = 0
        if self._animated_mode is None and self._try_cached_rendered():
            self.update()
            return True
        self._ensure_source()
        self.update()
        return True

    def _on_load_failed(self, key: str) -> None:
        if key != self._key:
            return
        self._requested = False
        if not self.is_cover_missing() or not self.isVisible():
            return
        if self._cover_retry_attempts >= len(self.COVER_RETRY_DELAYS_MS):
            return
        delay = self.COVER_RETRY_DELAYS_MS[self._cover_retry_attempts]
        self._cover_retry_attempts += 1
        self._cover_retry_timer.start(delay)

    def _retry_cover_after_failure(self) -> None:
        if not self.isVisible() or not self.is_cover_missing():
            return
        if self._requested and self._loader.is_pending(self._key):
            return
        self._requested = False
        self._ensure_source()
        self.update()

    def _on_ready(self, key: str, pixmap: QPixmap) -> None:
        if key != self._key:
            return
        self._requested = False
        self._cover_retry_timer.stop()
        self._cover_retry_attempts = 0
        self._pixmap = pixmap
        self._rendered = None
        self._static_anim_pixmap = None
        self._static_anim_key = None
        if self._animated_mode is not None and self._generated_cover_info():
            url = self._url
            size = self._size

            def ready() -> None:
                if self._url == url and self._size == size:
                    self._static_anim_pixmap = None
                    self._static_anim_key = None
                    self.update()

            _request_generated_print_image(url, size, ready)
        self.update()
        self.pixmapChanged.emit(pixmap)

    def _build_rendered(self) -> QPixmap:
        assert self._pixmap is not None
        return self._loader.rendered_cover(
            self._key,
            self.width(),
            self._pixmap,
            self._radius,
            self.devicePixelRatioF(),
        )

    def resizeEvent(self, event) -> None:  # noqa: N802
        super().resizeEvent(event)
        self._rendered = None
        self._static_anim_pixmap = None
        self._static_anim_key = None
        if self._animated_mode is not None:
            if self._pixmap is None:
                self._ensure_source()
            self.update()
            return
        if not self._try_cached_rendered():
            self._ensure_source()

    def event(self, event) -> None:  # noqa: N802, ANN001
        if event.type() == QEvent.Type.ScreenChangeInternal:
            self._sync_spin_timer_rate()
        if event.type() == QEvent.Type.Destroy:
            self._spin_timer.stop()
            self._cover_retry_timer.stop()
            self._release_request()
            self._key = ""
        return super().event(event)

    def paintEvent(self, event) -> None:  # noqa: ANN001, N802
        if self._animated_mode is not None:
            self._paint_animated()
            return
        if self._rendered is None and self._pixmap is not None:
            self._rendered = self._build_rendered()
            # Исходник больше не нужен: в памяти остаётся только готовая
            # скруглённая обложка нужного размера.
            self._pixmap = None
        if self._rendered is None and not self._try_cached_rendered():
            self._ensure_source()
        if self._rendered is not None:
            painter = QPainter(self)
            painter.drawPixmap(0, 0, self._rendered)
            painter.end()
            return

        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
        rect = QRectF(0, 0, self.width(), self.height())
        path = QPainterPath()
        path.addRoundedRect(rect, self._radius, self._radius)

        gradient = QLinearGradient(0, 0, self.width(), self.height())
        gradient.setColorAt(0.0, QColor("#24242D"))
        gradient.setColorAt(1.0, QColor("#15151B"))
        painter.fillPath(path, gradient)
        painter.setPen(QColor("#4A4A56"))
        font = QFont("Segoe UI Symbol")
        font.setPixelSize(max(14, int(self.height() * 0.4)))
        painter.setFont(font)
        painter.drawText(rect, Qt.AlignmentFlag.AlignCenter, "♪")
        painter.setPen(QColor(255, 255, 255, 12))
        painter.drawPath(path)
