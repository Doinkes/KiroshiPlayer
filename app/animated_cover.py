"""Отрисовка «Анимированной обложки»: компакт-диск и диск в боксе.

Геометрия повторяет утверждённые макеты из ``D:\\Макеты`` (система
координат 1024×1024). Статичные слои (пластик, зеркальные кольца,
блики, бокс, царапины) кэшируются в QPixmap под размер плитки и DPR,
а печать на диске рисуется каждый кадр повёрнутой под углом.
"""

from __future__ import annotations

import math
import random
import time
import zlib
from collections import OrderedDict

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import (
    QBrush,
    QColor,
    QConicalGradient,
    QImage,
    QLinearGradient,
    QPainter,
    QPainterPath,
    QPen,
    QPixmap,
    QRadialGradient,
)

COVER_MODE_DISC = "disc"
COVER_MODE_CASE = "case"
SPIN_DEG_PER_SEC = 120.0
SPIN_REFERENCE_DISC_SIZE = 193.0
SPIN_BOOST_DURATION = 1.6
SPIN_BOOST_ATTACK = 0.08
SPIN_BOOST_DECAY_POWER = 3.0
SPIN_BOOST_REVOLUTIONS = 2.5
MOTION_BLUR_TRAIL_DEG = 34.0
MOTION_BLUR_SAMPLES = 12
MOTION_BLUR_MIN_PLAYBACK_RATE = 1.1
MOTION_BLUR_FULL_PLAYBACK_RATE = 2.0
_SPIN_BOOST_CURVE_AREA = (
    2.0 * SPIN_BOOST_ATTACK / 3.0
    + (SPIN_BOOST_DURATION - SPIN_BOOST_ATTACK)
    / (SPIN_BOOST_DECAY_POWER + 1.0)
)

_playback_rate = 1.0
_spin_boost_started_at: float | None = None
_spin_boost_peak_extra = 0.0


def set_playback_rate(rate: float) -> None:
    """Скорость вращения диска следует за скоростью воспроизведения."""
    global _playback_rate
    try:
        value = float(rate)
    except (TypeError, ValueError):
        return
    if not math.isfinite(value):
        return
    _playback_rate = max(0.25, min(4.0, value))


def playback_rate() -> float:
    return _playback_rate


def _base_spin_speed(rate: float | None = None) -> float:
    # Влияние скорости усилено: 0.5x -> 0.25 об/мин-фактора,
    # 1.5x -> 2.25 — диск заметнее замедляется и ускоряется.
    value = _playback_rate if rate is None else rate
    return SPIN_DEG_PER_SEC * value * value


def trigger_spin_boost(now: float | None = None) -> None:
    """Запускает короткую раскрутку диска (при перемотке трека)."""
    global _spin_boost_started_at, _spin_boost_peak_extra
    start = time.perf_counter() if now is None else float(now)
    target_degrees = SPIN_BOOST_REVOLUTIONS * 360.0
    base_degrees = _base_spin_speed() * SPIN_BOOST_DURATION
    extra_degrees = max(0.0, target_degrees - base_degrees)
    _spin_boost_started_at = start
    _spin_boost_peak_extra = extra_degrees / max(
        _SPIN_BOOST_CURVE_AREA, 1e-6
    )


def reset_spin_boost() -> None:
    """Отменяет незавершённую раскрутку при смене трека."""
    global _spin_boost_started_at, _spin_boost_peak_extra
    _spin_boost_started_at = None
    _spin_boost_peak_extra = 0.0


def _spin_boost_shape(elapsed: float) -> float:
    if elapsed <= 0.0 or elapsed >= SPIN_BOOST_DURATION:
        return 0.0
    if elapsed < SPIN_BOOST_ATTACK:
        u = elapsed / SPIN_BOOST_ATTACK
        return 1.0 - (1.0 - u) ** 2
    u = (elapsed - SPIN_BOOST_ATTACK) / (
        SPIN_BOOST_DURATION - SPIN_BOOST_ATTACK
    )
    return max(0.0, 1.0 - u) ** SPIN_BOOST_DECAY_POWER


def _spin_boost_cumulative(elapsed: float) -> float:
    """Интеграл формы ускорения от 0 до elapsed."""
    if elapsed <= 0.0:
        return 0.0
    if elapsed >= SPIN_BOOST_DURATION:
        return _SPIN_BOOST_CURVE_AREA
    attack = SPIN_BOOST_ATTACK
    if elapsed < attack:
        return elapsed * elapsed / attack - elapsed**3 / (
            3.0 * attack * attack
        )
    attack_area = 2.0 * attack / 3.0
    decay_duration = SPIN_BOOST_DURATION - attack
    u = (elapsed - attack) / decay_duration
    power = SPIN_BOOST_DECAY_POWER
    return attack_area + decay_duration / (power + 1.0) * (
        1.0 - max(0.0, 1.0 - u) ** (power + 1.0)
    )


def spin_speed_deg_per_sec(now: float | None = None) -> float:
    """Текущая угловая скорость диска в градусах в секунду."""
    current = time.perf_counter() if now is None else float(now)
    base = _base_spin_speed()
    start = _spin_boost_started_at
    if start is not None and _spin_boost_peak_extra > 0.0:
        elapsed = current - start
        if 0.0 < elapsed < SPIN_BOOST_DURATION:
            return base + _spin_boost_peak_extra * _spin_boost_shape(
                elapsed
            )
    return base


def spin_size_speed_scale(disc_size: float) -> float:
    """Замедление вращения для дисков крупнее эталонного размера.

    За точку отсчёта взят крупный размер обложки (193 px): для него и
    меньших размеров скорость одинаковая, а чем крупнее диск, тем он
    вращается медленнее, чтобы крупная картинка не мерцала.
    """
    try:
        side = float(disc_size)
    except (TypeError, ValueError):
        return 1.0
    if not math.isfinite(side) or side <= SPIN_REFERENCE_DISC_SIZE:
        return 1.0
    return SPIN_REFERENCE_DISC_SIZE / side


def spin_motion_blur_strength(now: float | None = None) -> float:
    """Смаз вращения: 0 до скорости 1.1x, 1 на 2x и выше (и на пике перемотки)."""
    current = time.perf_counter() if now is None else float(now)
    speed = spin_speed_deg_per_sec(current)
    if speed <= 0.0:
        return 0.0
    # Скорость вращения = 120 * rate², поэтому обратно получаем
    # эквивалентную скорость воспроизведения с учётом раскрутки.
    equivalent_rate = math.sqrt(speed / SPIN_DEG_PER_SEC)
    if equivalent_rate <= MOTION_BLUR_MIN_PLAYBACK_RATE + 1e-4:
        return 0.0
    span = max(
        MOTION_BLUR_FULL_PLAYBACK_RATE - MOTION_BLUR_MIN_PLAYBACK_RATE,
        1e-6,
    )
    return min(
        1.0,
        (equivalent_rate - MOTION_BLUR_MIN_PLAYBACK_RATE) / span,
    )


def spin_degrees_between(start: float, end: float) -> float:
    """Угол поворота диска за интервал с учётом ускорения и перемотки."""
    if end <= start:
        return 0.0
    base = _base_spin_speed() * (end - start)
    boost_start = _spin_boost_started_at
    if boost_start is None or _spin_boost_peak_extra <= 0.0:
        return base
    local_start = start - boost_start
    local_end = end - boost_start
    if local_end <= 0.0 or local_start >= SPIN_BOOST_DURATION:
        return base
    before = _spin_boost_cumulative(max(0.0, local_start))
    after = _spin_boost_cumulative(
        min(SPIN_BOOST_DURATION, local_end)
    )
    return base + _spin_boost_peak_extra * (after - before)

SCALE = 1024.0

DISC_CX = 512.0
DISC_CY = 512.0
DISC_R = 492.0

CASE_X0 = 26.0
CASE_Y0 = 26.0
CASE_X1 = 998.0
CASE_Y1 = 998.0
CASE_SPINE = 62.0
CASE_RIM = 7.0
CASE_XL = CASE_X0 + CASE_SPINE
CASE_CX = (CASE_XL + CASE_X1) / 2.0
CASE_CY = 512.0
CASE_R = 434.0

R_HOLE = 0.125
R_HUB_OUT = 0.180
R_ART_IN = 0.215
R_ART_OUT = 0.965

_OVERLAY_CACHE: OrderedDict[tuple[str, int, int], QPixmap] = OrderedDict()
_OVERLAY_LIMIT = 48


def cover_geometry(mode: str) -> tuple[float, float, float]:
    """Центр и радиус диска в координатах макета 1024×1024."""
    if mode == COVER_MODE_CASE:
        return CASE_CX, CASE_CY, CASE_R
    return DISC_CX, DISC_CY, DISC_R


def _ellipse(cx: float, cy: float, radius: float) -> QPainterPath:
    path = QPainterPath()
    path.addEllipse(QRectF(cx - radius, cy - radius, radius * 2.0, radius * 2.0))
    return path


def _ring_path(
    cx: float, cy: float, outer: float, inner: float
) -> QPainterPath:
    path = QPainterPath()
    path.setFillRule(Qt.FillRule.OddEvenFill)
    path.addEllipse(QRectF(cx - outer, cy - outer, outer * 2.0, outer * 2.0))
    path.addEllipse(QRectF(cx - inner, cy - inner, inner * 2.0, inner * 2.0))
    return path


def _fill_rainbow(
    painter: QPainter,
    path: QPainterPath,
    cx: float,
    cy: float,
    *,
    alpha: int,
    saturation: int = 120,
    cycles: int = 2,
    phase: float = 0.0,
    start_angle: float = 0.0,
    value: int = 255,
) -> None:
    gradient = QConicalGradient(cx, cy, start_angle)
    steps = max(8, cycles * 6)
    for index in range(steps + 1):
        position = index / steps
        hue = (phase + cycles * position) % 1.0
        color = QColor.fromHsv(
            int(hue * 360.0) % 360, saturation, value, alpha
        )
        gradient.setColorAt(position, color)
    painter.save()
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(QBrush(gradient))
    painter.drawPath(path)
    painter.restore()


def _light_pen(cx: float, cy: float, radius: float, width: float, alpha: int) -> QPen:
    gradient = QLinearGradient(
        cx - radius, cy - radius, cx + radius, cy + radius
    )
    gradient.setColorAt(0.00, QColor(250, 252, 255, alpha))
    gradient.setColorAt(0.24, QColor(242, 248, 255, int(alpha * 0.70)))
    gradient.setColorAt(0.45, QColor(232, 242, 255, int(alpha * 0.34)))
    gradient.setColorAt(0.62, QColor(224, 237, 255, int(alpha * 0.20)))
    gradient.setColorAt(0.82, QColor(228, 240, 255, int(alpha * 0.30)))
    gradient.setColorAt(1.00, QColor(240, 248, 255, int(alpha * 0.55)))
    pen = QPen(QBrush(gradient), width)
    pen.setCapStyle(Qt.PenCapStyle.RoundCap)
    return pen


def _stroke_circle(
    painter: QPainter,
    cx: float,
    cy: float,
    radius: float,
    width: float,
    alpha: int,
) -> None:
    painter.save()
    painter.setBrush(Qt.BrushStyle.NoBrush)
    painter.setPen(_light_pen(cx, cy, max(radius, 1.0), width, alpha))
    painter.drawEllipse(QPointF(cx, cy), radius, radius)
    painter.restore()


def _paint_art_sheen(painter: QPainter, cx: float, cy: float, R: float) -> None:
    """Статичные блики поверх вращающейся печати на диске."""
    art_ring = _ring_path(cx, cy, R * R_ART_OUT, R * R_ART_IN)
    painter.save()
    painter.setClipPath(art_ring, Qt.ClipOperation.IntersectClip)
    rect = QRectF(cx - R, cy - R, R * 2.0, R * 2.0)

    # Лёгкое затемнение между двумя лепестками глянца: даже белая
    # обложка начинает выглядеть объёмной.
    shade = QLinearGradient(cx - R, cy - R, cx + R, cy + R)
    shade.setColorAt(0.00, QColor(0, 0, 0, 0))
    shade.setColorAt(0.24, QColor(0, 0, 0, 0))
    shade.setColorAt(0.42, QColor(0, 4, 12, 10))
    shade.setColorAt(0.54, QColor(0, 4, 12, 17))
    shade.setColorAt(0.68, QColor(0, 4, 12, 8))
    shade.setColorAt(0.83, QColor(0, 4, 12, 0))
    shade.setColorAt(1.00, QColor(0, 0, 0, 0))
    painter.fillRect(rect, QBrush(shade))

    gloss = QLinearGradient(cx - R, cy - R, cx + R, cy + R)
    gloss.setColorAt(0.00, QColor(255, 253, 250, 0))
    gloss.setColorAt(0.10, QColor(255, 253, 250, 14))
    gloss.setColorAt(0.23, QColor(255, 253, 250, 34))
    gloss.setColorAt(0.33, QColor(255, 253, 250, 6))
    gloss.setColorAt(0.47, QColor(255, 255, 255, 0))
    gloss.setColorAt(0.66, QColor(255, 253, 250, 5))
    gloss.setColorAt(0.81, QColor(255, 253, 250, 30))
    gloss.setColorAt(0.92, QColor(255, 253, 250, 10))
    gloss.setColorAt(1.00, QColor(255, 255, 255, 0))
    painter.fillRect(rect, QBrush(gloss))

    # Радужный перелив по поверхности печати.
    _fill_rainbow(
        painter,
        _ellipse(cx, cy, R * R_ART_OUT),
        cx,
        cy,
        alpha=13,
        saturation=125,
        cycles=2,
        phase=0.45,
        start_angle=18.0,
    )

    # Более заметная радуга у внутреннего края печати.
    inner_boost = _ring_path(cx, cy, R * 0.310, R * R_ART_IN)
    _fill_rainbow(
        painter,
        inner_boost,
        cx,
        cy,
        alpha=26,
        saturation=145,
        cycles=2,
        phase=0.62,
        start_angle=42.0,
    )

    # Мягкое затемнение и тонкая тёмная граница у прозрачного борта.
    radial = QRadialGradient(QPointF(cx, cy), R * R_ART_OUT)
    radial.setColorAt(0.00, QColor(0, 0, 0, 0))
    radial.setColorAt(0.84, QColor(0, 0, 0, 0))
    radial.setColorAt(0.94, QColor(0, 0, 0, 22))
    radial.setColorAt(0.995, QColor(0, 0, 0, 58))
    radial.setColorAt(1.00, QColor(0, 0, 0, 80))
    painter.fillRect(rect, QBrush(radial))
    painter.restore()

    painter.save()
    painter.setBrush(Qt.BrushStyle.NoBrush)
    painter.setPen(QPen(QColor(0, 0, 0, 62), max(0.7, R * 0.0036)))
    painter.drawEllipse(QPointF(cx, cy), R * R_ART_OUT, R * R_ART_OUT)
    painter.restore()


def _paint_hub_mirror_rim(
    painter: QPainter, cx: float, cy: float, R: float
) -> None:
    r_hole = R * R_HOLE
    r_hub = R * R_HUB_OUT
    r_art = R * R_ART_IN
    r_art_out = R * R_ART_OUT

    # --- зеркальное кольцо между прозрачным цанговым узлом и печатью
    mirror = _ring_path(cx, cy, r_art, r_hub)
    silver = QLinearGradient(cx - R, cy - R, cx + R, cy + R)
    silver.setColorAt(0.00, QColor(224, 236, 249, 242))
    silver.setColorAt(0.28, QColor(191, 208, 226, 242))
    silver.setColorAt(0.52, QColor(135, 151, 174, 242))
    silver.setColorAt(0.76, QColor(166, 184, 204, 242))
    silver.setColorAt(1.00, QColor(198, 213, 230, 242))
    painter.save()
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(QBrush(silver))
    painter.drawPath(mirror)
    painter.restore()
    _fill_rainbow(
        painter,
        mirror,
        cx,
        cy,
        alpha=102,
        saturation=112,
        cycles=2,
        phase=0.12,
        start_angle=8.0,
    )
    painter.save()
    painter.setBrush(Qt.BrushStyle.NoBrush)
    for ratio, color, width_ratio in (
        (0.187, QColor(255, 255, 255, 34), 0.0038),
        (0.194, QColor(0, 0, 0, 28), 0.0030),
        (0.201, QColor(255, 255, 255, 24), 0.0034),
        (0.208, QColor(0, 0, 0, 24), 0.0028),
    ):
        painter.setPen(QPen(color, max(0.55, R * width_ratio)))
        painter.drawEllipse(QPointF(cx, cy), R * ratio, R * ratio)
    painter.restore()
    _stroke_circle(painter, cx, cy, r_hub + (r_art - r_hub) * 0.10, max(0.8, R * 0.0048), 120)
    _stroke_circle(painter, cx, cy, r_art - (r_art - r_hub) * 0.08, max(0.8, R * 0.0052), 105)

    # --- прозрачный цанговый узел вокруг отверстия
    hub = _ring_path(cx, cy, r_hub, r_hole)
    glass = QRadialGradient(QPointF(cx, cy), r_hub)
    hole_ratio = R_HOLE / R_HUB_OUT
    glass.setColorAt(max(0.0, hole_ratio - 0.01), QColor(192, 215, 246, 86))
    glass.setColorAt(min(1.0, hole_ratio + 0.10), QColor(168, 193, 226, 24))
    glass.setColorAt(0.90, QColor(180, 204, 234, 30))
    glass.setColorAt(1.00, QColor(206, 225, 248, 70))
    painter.save()
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(QBrush(glass))
    painter.drawPath(hub)
    painter.restore()
    _fill_rainbow(
        painter,
        hub,
        cx,
        cy,
        alpha=16,
        saturation=118,
        cycles=2,
        phase=0.58,
        start_angle=30.0,
    )
    _stroke_circle(painter, cx, cy, R * 0.1585, max(0.75, R * 0.0050), 95)
    _stroke_circle(painter, cx, cy, R * 0.1745, max(0.7, R * 0.0042), 66)
    # Фаска и кромка отверстия.
    _stroke_circle(painter, cx, cy, R * (R_HOLE + 0.0055), max(1.0, R * 0.0090), 195)
    _stroke_circle(painter, cx, cy, R * (R_HOLE + 0.0018), max(0.65, R * 0.0032), 135)

    # --- прозрачный внешний борт
    rim = _ring_path(cx, cy, R, r_art_out)
    rim_grad = QLinearGradient(cx - R, cy - R, cx + R, cy + R)
    rim_grad.setColorAt(0.00, QColor(214, 229, 248, 92))
    rim_grad.setColorAt(0.28, QColor(190, 210, 235, 64))
    rim_grad.setColorAt(0.52, QColor(158, 180, 208, 42))
    rim_grad.setColorAt(0.78, QColor(184, 204, 230, 54))
    rim_grad.setColorAt(1.00, QColor(208, 224, 244, 82))
    painter.save()
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(QBrush(rim_grad))
    painter.drawPath(rim)
    painter.restore()
    _fill_rainbow(
        painter,
        rim,
        cx,
        cy,
        alpha=22,
        saturation=118,
        cycles=2,
        phase=0.45,
        start_angle=12.0,
    )
    _stroke_circle(painter, cx, cy, R * 0.972, max(0.8, R * 0.0070), 125)
    _stroke_circle(painter, cx, cy, R * 0.9855, max(0.65, R * 0.0050), 96)
    _stroke_circle(painter, cx, cy, R * 0.9915, max(1.1, R * 0.0092), 235)
    # Тёмный внешний контур, чтобы диск читался и на светлой теме.
    painter.save()
    painter.setBrush(Qt.BrushStyle.NoBrush)
    painter.setPen(QPen(QColor(10, 14, 22, 72), max(0.8, R * 0.0042)))
    painter.drawEllipse(QPointF(cx, cy), R * 0.9985, R * 0.9985)
    painter.restore()


def _paint_disc_overlay(painter: QPainter, cx: float, cy: float, R: float) -> None:
    _paint_art_sheen(painter, cx, cy, R)
    _paint_hub_mirror_rim(painter, cx, cy, R)


def _paint_blank_disc_art(
    painter: QPainter, cx: float, cy: float, R: float
) -> None:
    """Голый зеркальный диск без обложки."""
    art_ring = _ring_path(cx, cy, R * R_ART_OUT, R * R_ART_IN)
    gradient = QLinearGradient(cx - R, cy - R, cx + R, cy + R)
    gradient.setColorAt(0.00, QColor(250, 251, 253, 255))
    gradient.setColorAt(0.16, QColor(201, 206, 214, 255))
    gradient.setColorAt(0.32, QColor(242, 244, 247, 255))
    gradient.setColorAt(0.48, QColor(126, 134, 147, 255))
    gradient.setColorAt(0.62, QColor(214, 219, 226, 255))
    gradient.setColorAt(0.78, QColor(158, 166, 180, 255))
    gradient.setColorAt(0.90, QColor(235, 238, 243, 255))
    gradient.setColorAt(1.00, QColor(172, 180, 193, 255))
    painter.save()
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(QBrush(gradient))
    painter.drawPath(art_ring)
    painter.restore()
    # Концентрические сектора металлического отражения голого диска.
    cone = QConicalGradient(cx, cy, 18.0)
    cone.setColorAt(0.00, QColor(255, 255, 255, 76))
    cone.setColorAt(0.09, QColor(255, 255, 255, 14))
    cone.setColorAt(0.17, QColor(255, 255, 255, 0))
    cone.setColorAt(0.26, QColor(18, 22, 30, 92))
    cone.setColorAt(0.34, QColor(255, 255, 255, 0))
    cone.setColorAt(0.43, QColor(255, 255, 255, 68))
    cone.setColorAt(0.51, QColor(255, 255, 255, 10))
    cone.setColorAt(0.59, QColor(255, 255, 255, 0))
    cone.setColorAt(0.68, QColor(18, 22, 30, 86))
    cone.setColorAt(0.76, QColor(255, 255, 255, 0))
    cone.setColorAt(0.85, QColor(255, 255, 255, 64))
    cone.setColorAt(0.93, QColor(255, 255, 255, 10))
    cone.setColorAt(1.00, QColor(255, 255, 255, 76))
    painter.save()
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(QBrush(cone))
    painter.drawPath(art_ring)
    painter.restore()
    _fill_rainbow(
        painter,
        art_ring,
        cx,
        cy,
        alpha=17,
        saturation=145,
        cycles=2,
        phase=0.35,
        start_angle=20.0,
    )


def pattern_seed_for(text: str) -> int:
    """Стабильное зерно узора для трека без настоящей обложки."""
    return zlib.crc32(str(text or "disc").encode("utf-8")) & 0xFFFFFFFF


def _sparkle_path(px: float, py: float, size: float) -> QPainterPath:
    inner = size * 0.16
    path = QPainterPath(QPointF(px, py - size))
    path.quadTo(QPointF(px + inner, py - inner), QPointF(px + size, py))
    path.quadTo(QPointF(px + inner, py + inner), QPointF(px, py + size))
    path.quadTo(QPointF(px - inner, py + inner), QPointF(px - size, py))
    path.quadTo(QPointF(px - inner, py - inner), QPointF(px, py - size))
    path.closeSubpath()
    return path


def _paint_disc_pattern(
    painter: QPainter, R: float, seed: int
) -> None:
    """Узор на диске для треков без обложки (вместо текста-заглушки).

    Рисуется в локальных координатах диска (центр в 0,0) и вращается
    вместе с печатью.
    """
    rng = random.Random(int(seed))
    art_ring = _ring_path(0.0, 0.0, R * R_ART_OUT, R * R_ART_IN)
    painter.save()
    painter.setClipPath(art_ring, Qt.ClipOperation.IntersectClip)
    _paint_blank_disc_art(painter, 0.0, 0.0, R)

    hue = int(seed) % 360
    primary = QColor.fromHsv(hue, 118, 242, 255)
    secondary = QColor.fromHsv((hue + 148) % 360, 128, 236, 255)
    deep = QColor.fromHsv((hue + 35) % 360, 175, 148, 255)
    light = QColor.fromHsv((hue + 70) % 360, 70, 250, 255)
    phase = rng.uniform(0.0, math.tau)

    # Широкие дуги-волны, задающие рисунок печати.
    painter.setBrush(Qt.BrushStyle.NoBrush)
    for radius_ratio, start, span, color, width_ratio in (
        (0.585, 12.0 + rng.uniform(0.0, 40.0), 86.0, primary, 0.085),
        (0.435, 195.0 + rng.uniform(0.0, 40.0), 72.0, secondary, 0.062),
        (0.735, 285.0 + rng.uniform(0.0, 30.0), 58.0, deep, 0.042),
    ):
        arc_color = QColor(color)
        arc_color.setAlpha(120)
        pen = QPen(arc_color, R * width_ratio)
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        painter.setPen(pen)
        rr = R * radius_ratio
        painter.drawArc(QRectF(-rr, -rr, rr * 2.0, rr * 2.0), int(start * 16), int(span * 16))

    # Концентрические кольца.
    for ratio, color, width_ratio, alpha in (
        (0.315, deep, 0.052, 242),
        (0.362, light, 0.017, 232),
        (0.905, deep, 0.022, 224),
        (0.945, light, 0.011, 200),
    ):
        ring_color = QColor(color)
        ring_color.setAlpha(alpha)
        painter.setPen(QPen(ring_color, R * width_ratio))
        painter.drawEllipse(QPointF(0.0, 0.0), R * ratio, R * ratio)

    # Пунктирное кольцо.
    dash_color = QColor(secondary)
    dash_color.setAlpha(225)
    dash_pen = QPen(dash_color, R * 0.020)
    dash_pen.setCapStyle(Qt.PenCapStyle.RoundCap)
    dash_pen.setDashPattern([1.8, 2.4])
    painter.setPen(dash_pen)
    painter.drawEllipse(QPointF(0.0, 0.0), R * 0.585, R * 0.585)

    # Радиальные насечки.
    for index in range(36):
        angle = phase + index * math.tau / 36.0
        major = index % 3 == 0
        outer = R * 0.860
        inner = R * (0.792 if major else 0.816)
        tick_color = QColor(deep if major else primary)
        tick_color.setAlpha(235 if major else 170)
        pen = QPen(tick_color, R * (0.017 if major else 0.009))
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        painter.setPen(pen)
        painter.drawLine(
            QPointF(math.cos(angle) * inner, math.sin(angle) * inner),
            QPointF(math.cos(angle) * outer, math.sin(angle) * outer),
        )

    # Кружки-бисерины по окружности.
    for index in range(12):
        angle = phase + index * math.tau / 12.0 + 0.18
        rr = R * (0.665 if index % 2 == 0 else 0.675)
        center = QPointF(math.cos(angle) * rr, math.sin(angle) * rr)
        dot_color = (primary, secondary, deep)[index % 3]
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(dot_color)
        painter.drawEllipse(center, R * 0.032, R * 0.032)
        painter.setBrush(light)
        painter.drawEllipse(
            QPointF(center.x() - R * 0.008, center.y() - R * 0.009),
            R * 0.010,
            R * 0.010,
        )

    # Декоративные четырёхлучевые звёздочки.
    for index in range(5):
        angle = phase + index * math.tau / 5.0 + rng.uniform(-0.35, 0.35)
        radius = R * rng.uniform(0.46, 0.74)
        size = R * rng.uniform(0.052, 0.086)
        star_color = QColor((secondary, light, primary)[index % 3])
        star_color.setAlpha(240)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(star_color)
        painter.drawPath(
            _sparkle_path(
                math.cos(angle) * radius,
                math.sin(angle) * radius,
                size,
            )
        )
        small_angle = angle + 0.42
        painter.setBrush(QColor(255, 255, 255, 215))
        painter.drawPath(
            _sparkle_path(
                math.cos(small_angle) * (radius + R * 0.045),
                math.sin(small_angle) * (radius + R * 0.045),
                size * 0.36,
            )
        )
    painter.restore()


def _vgradient(x: float, y0: float, y1: float, top: QColor, bottom: QColor) -> QLinearGradient:
    gradient = QLinearGradient(x, y0, x, y1)
    gradient.setColorAt(0.0, top)
    gradient.setColorAt(1.0, bottom)
    return gradient


def _paint_case_spine(painter: QPainter) -> None:
    x0, y0, xl, y1 = CASE_X0, CASE_Y0, CASE_XL, CASE_Y1
    w = xl - x0
    body = QLinearGradient(x0, 0.0, xl, 0.0)
    body.setColorAt(0.0, QColor(206, 224, 247, 34))
    body.setColorAt(0.45, QColor(200, 220, 244, 20))
    body.setColorAt(1.0, QColor(188, 210, 238, 12))
    painter.fillRect(QRectF(x0, y0, w, y1 - y0), QBrush(body))

    for index in range(8):
        u = (index + 0.5) / 8.0
        x = x0 + w * u
        shade = 0.52 + 0.48 * (1.0 - u)
        alpha = int(32 * shade)
        top = QColor(214, 231, 251, alpha)
        bottom = QColor(206, 224, 246, int(alpha * 0.62))
        grad = QLinearGradient(0.0, y0, 0.0, y1)
        grad.setColorAt(0.0, top)
        grad.setColorAt(1.0, bottom)
        painter.fillRect(
            QRectF(x - 0.95, y0 + 1.0, 1.9, y1 - y0 - 2.0), QBrush(grad)
        )
        painter.fillRect(
            QRectF(x + 1.15, y0 + 1.0, 1.35, y1 - y0 - 2.0),
            QColor(0, 0, 0, 26),
        )

    # Мягкий глянцевый блик в левой части корешка.
    gloss = QLinearGradient(x0, 0.0, xl, 0.0)
    gloss.setColorAt(0.0, QColor(225, 240, 255, 0))
    gloss.setColorAt(0.22, QColor(225, 240, 255, 16))
    gloss.setColorAt(0.40, QColor(225, 240, 255, 0))
    painter.fillRect(QRectF(x0, y0, w, y1 - y0), QBrush(gloss))


def _paint_case_rim(painter: QPainter) -> None:
    x0, y0, xl, x1, y1 = CASE_X0, CASE_Y0, CASE_XL, CASE_X1, CASE_Y1
    t = CASE_RIM
    # Лёгкая белесистость тонкого борта.
    painter.fillRect(
        QRectF(x0, y0, x1 - x0, t),
        QBrush(_vgradient(x0, y0, y0 + t, QColor(205, 224, 248, 40), QColor(190, 212, 240, 14))),
    )
    painter.fillRect(
        QRectF(x0, y1 - t, x1 - x0, t),
        QBrush(_vgradient(x0, y1 - t, y1, QColor(185, 207, 236, 12), QColor(196, 216, 242, 22))),
    )
    painter.fillRect(
        QRectF(x1 - t, y0 + t, t, y1 - y0 - 2 * t),
        QBrush(_vgradient(x1 - t, y0, x1, QColor(196, 217, 244, 26), QColor(182, 204, 232, 12))),
    )

    # Внутренние тонкие линии преломления.
    for offset, halpha, valpha, w in (
        (t - 1.5, 70, 38, 1.25),
        (t + 1.3, 26, 16, 0.9),
    ):
        # верх
        g = QLinearGradient(x0, 0.0, x1, 0.0)
        g.setColorAt(0.0, QColor(232, 244, 255, int(halpha * 1.25)))
        g.setColorAt(0.55, QColor(226, 240, 255, int(halpha * 0.72)))
        g.setColorAt(1.0, QColor(220, 235, 255, int(halpha * 0.50)))
        painter.fillRect(
            QRectF(x0, y0 + offset, x1 - x0, w), QBrush(g)
        )
        # низ
        gb = QLinearGradient(x0, 0.0, x1, 0.0)
        gb.setColorAt(0.0, QColor(220, 236, 255, int(valpha * 0.9)))
        gb.setColorAt(1.0, QColor(212, 230, 255, int(valpha * 0.45)))
        painter.fillRect(
            QRectF(x0, y1 - offset - w, x1 - x0, w), QBrush(gb)
        )
        # право
        gr = QLinearGradient(0.0, y0, 0.0, y1)
        gr.setColorAt(0.0, QColor(225, 240, 255, int(valpha * 1.5)))
        gr.setColorAt(0.55, QColor(220, 236, 255, int(valpha * 0.9)))
        gr.setColorAt(1.0, QColor(214, 232, 255, int(valpha * 0.65)))
        painter.fillRect(
            QRectF(x1 - offset - w, y0 + t, w, y1 - y0 - 2 * t), QBrush(gr)
        )

    # Внешний контур: ярче сверху и слева, мягче снизу и справа.
    top = QLinearGradient(x0, 0.0, x1, 0.0)
    top.setColorAt(0.0, QColor(246, 251, 255, 206))
    top.setColorAt(0.55, QColor(240, 248, 255, 158))
    top.setColorAt(1.0, QColor(234, 244, 255, 126))
    painter.fillRect(QRectF(x0, y0, x1 - x0, 2.3), QBrush(top))
    bottom = QLinearGradient(x0, 0.0, x1, 0.0)
    bottom.setColorAt(0.0, QColor(226, 240, 255, 88))
    bottom.setColorAt(1.0, QColor(220, 236, 255, 56))
    painter.fillRect(QRectF(x0, y1 - 2.0, x1 - x0, 2.0), QBrush(bottom))
    right = QLinearGradient(0.0, y0, 0.0, y1)
    right.setColorAt(0.0, QColor(240, 248, 255, 126))
    right.setColorAt(0.55, QColor(232, 244, 255, 78))
    right.setColorAt(1.0, QColor(224, 238, 255, 58))
    painter.fillRect(QRectF(x1 - 2.0, y0 + t, 2.0, y1 - y0 - 2 * t), QBrush(right))
    left = QLinearGradient(0.0, y0, 0.0, y1)
    left.setColorAt(0.0, QColor(248, 252, 255, 226))
    left.setColorAt(0.5, QColor(242, 250, 255, 184))
    left.setColorAt(1.0, QColor(232, 245, 255, 150))
    painter.fillRect(QRectF(x0, y0, 2.4, y1 - y0), QBrush(left))
    # Тёмный контур силуэта: на светлой теме именно он не даёт
    # прозрачному пластику раствориться в фоне.
    painter.save()
    painter.setBrush(Qt.BrushStyle.NoBrush)
    painter.setPen(QPen(QColor(14, 22, 34, 78), 1.4))
    painter.drawRect(QRectF(x0 + 0.8, y0 + 0.8, x1 - x0 - 1.6, y1 - y0 - 1.6))
    inner_rect = QRectF(
        xl + 0.4, y0 + t - 0.4, x1 - xl - t - 0.8, y1 - y0 - 2 * t + 0.8
    )
    painter.setPen(QPen(QColor(18, 28, 42, 46), 1.0))
    painter.drawLine(inner_rect.topLeft(), inner_rect.topRight())
    painter.drawLine(inner_rect.topRight(), inner_rect.bottomRight())
    painter.drawLine(inner_rect.bottomRight(), inner_rect.bottomLeft())
    painter.restore()

    # Мягкое свечение сразу внутри кромки сверху.
    glow = QLinearGradient(0.0, y0 + 2.0, 0.0, y0 + 10.0)
    glow.setColorAt(0.0, QColor(230, 243, 255, 32))
    glow.setColorAt(1.0, QColor(230, 243, 255, 0))
    painter.fillRect(QRectF(x0 + 2.0, y0 + 2.0, x1 - 4.0, 8.0), QBrush(glow))


def _paint_case_seam(painter: QPainter) -> None:
    y0, xl, y1 = CASE_Y0, CASE_XL, CASE_Y1
    # Светлая грань и тёмная канавка шва между корешком и крышкой.
    painter.fillRect(
        QRectF(xl - 2.4, y0, 2.3, y1 - y0),
        QBrush(_vgradient(xl, y0, y1, QColor(240, 248, 255, 118), QColor(224, 238, 255, 72))),
    )
    painter.fillRect(
        QRectF(xl + 0.5, y0 + 2.0, 1.9, y1 - y0 - 4.0),
        QBrush(_vgradient(xl, y0, y1, QColor(222, 238, 255, 64), QColor(214, 232, 255, 36))),
    )
    painter.fillRect(
        QRectF(xl + 2.6, y0 + 6.0, 2.2, y1 - y0 - 12.0),
        QColor(0, 0, 0, 58),
    )


def _paint_case_clips(painter: QPainter) -> None:
    xl, x1 = CASE_XL, CASE_X1
    lid_w = x1 - xl
    radius = 19.0
    for fx in (0.20, 0.80):
        cx = xl + fx * lid_w
        side_light = 1.0 if fx < 0.5 else 0.74
        for edge_y, down, vert_light in (
            (CASE_Y0, True, 1.0),
            (CASE_Y1, False, 0.64),
        ):
            rect = QRectF(cx - radius, edge_y - radius, radius * 2.0, radius * 2.0)
            path = QPainterPath()
            if down:
                # Нижняя половина окружности: выступ внутрь крышки.
                path.moveTo(cx - radius, edge_y)
                path.arcTo(rect, 180.0, 180.0)
                path.closeSubpath()
            else:
                path.moveTo(cx - radius, edge_y)
                path.arcTo(rect, 0.0, 180.0)
                path.closeSubpath()
            k = side_light * vert_light
            painter.save()
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(205, 224, 250, int(12 * k)))
            painter.drawPath(path)
            painter.restore()
            # Дуга фиксатора.
            arc_path = QPainterPath()
            if down:
                arc_path.moveTo(cx - radius, edge_y)
                arc_path.arcTo(rect, 180.0, 180.0)
            else:
                arc_path.moveTo(cx - radius, edge_y)
                arc_path.arcTo(rect, 0.0, 180.0)
            painter.save()
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.setPen(QPen(QColor(234, 245, 255, int(58 + 56 * k)), 1.55))
            painter.drawPath(arc_path)
            inner_rect = QRectF(
                cx - radius + 4.0,
                edge_y - radius + 4.0,
                (radius - 4.0) * 2.0,
                (radius - 4.0) * 2.0,
            )
            inner = QPainterPath()
            if down:
                inner.moveTo(cx - radius + 4.0, edge_y)
                inner.arcTo(inner_rect, 180.0, 180.0)
            else:
                inner.moveTo(cx - radius + 4.0, edge_y)
                inner.arcTo(inner_rect, 0.0, 180.0)
            painter.setPen(QPen(QColor(224, 240, 255, int(14 + 18 * k)), 1.0))
            painter.drawPath(inner)
            painter.restore()


def _paint_case_scratches(painter: QPainter) -> None:
    """Мелкие потертости и пылинки на прозрачной крышке."""
    rng = random.Random(7)
    x0, y0, x1, y1 = CASE_X0, CASE_Y0, CASE_X1, CASE_Y1
    painter.save()
    painter.setBrush(Qt.BrushStyle.NoBrush)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)

    def cosmetic_pen(alpha: int) -> QPen:
        pen = QPen(QColor(220, 236, 255, alpha), 1.0)
        pen.setCosmetic(True)
        return pen

    # Короткие микроцарапины.
    for _ in range(72):
        x = rng.uniform(x0 + 18.0, x1 - 18.0)
        y = rng.uniform(y0 + 18.0, y1 - 18.0)
        length = rng.uniform(6.0, 70.0) * (1.0 if rng.random() < 0.85 else 1.8)
        angle = rng.uniform(0.0, math.tau) * 0.55 + rng.choice(
            (0.5, -0.55, 1.1, 2.2)
        ) * 0.45
        bend = rng.uniform(-0.018, 0.018) * length
        ex = x + math.cos(angle) * length
        ey = y + math.sin(angle) * length
        mx = (x + ex) / 2.0 - math.sin(angle) * bend
        my = (y + ey) / 2.0 + math.cos(angle) * bend
        alpha = rng.randint(9, 26)
        path = QPainterPath(QPointF(x, y))
        path.quadTo(QPointF(mx, my), QPointF(ex, ey))
        painter.setPen(cosmetic_pen(alpha))
        painter.drawPath(path)

    # Несколько длинных едва заметных царапин.
    for _ in range(12):
        x = rng.uniform(x0 + 30.0, x1 - 220.0)
        y = rng.uniform(y0 + 30.0, y1 - 30.0)
        length = rng.uniform(90.0, 280.0)
        angle = rng.uniform(-0.9, 0.9) + rng.choice((0.0, 0.35, -0.35, 1.2))
        ex = x + math.cos(angle) * length
        ey = y + math.sin(angle) * length
        if not (x0 + 12.0 < ex < x1 - 12.0 and y0 + 12.0 < ey < y1 - 12.0):
            continue
        bend = rng.uniform(-0.03, 0.03) * length
        mx = (x + ex) / 2.0 - math.sin(angle) * bend
        my = (y + ey) / 2.0 + math.cos(angle) * bend
        path = QPainterPath(QPointF(x, y))
        path.quadTo(QPointF(mx, my), QPointF(ex, ey))
        painter.setPen(cosmetic_pen(rng.randint(6, 13)))
        painter.drawPath(path)

    # Круговые потёртости от протирки.
    cx = x0 + 0.76 * (x1 - x0)
    cy = y0 + 0.78 * (y1 - y0)
    for _ in range(8):
        rr = rng.uniform(35.0, 150.0)
        a0 = rng.uniform(0.0, math.tau)
        span = rng.uniform(0.25, 1.1)
        path = QPainterPath()
        steps = 24
        for index in range(steps + 1):
            angle = a0 + span * index / steps
            point = QPointF(cx + math.cos(angle) * rr, cy + math.sin(angle) * rr)
            if index == 0:
                path.moveTo(point)
            else:
                path.lineTo(point)
        painter.setPen(cosmetic_pen(rng.randint(6, 12)))
        painter.drawPath(path)

    painter.restore()

    # Пылинки.
    rng2 = random.Random(21)
    painter.save()
    painter.setPen(Qt.PenStyle.NoPen)
    for _ in range(34):
        x = rng2.uniform(x0 + 10.0, x1 - 10.0)
        y = rng2.uniform(y0 + 10.0, y1 - 10.0)
        rr = rng2.uniform(0.8, 2.2)
        painter.setBrush(QColor(224, 238, 255, rng2.randint(18, 46)))
        painter.drawEllipse(QPointF(x, y), rr, rr)
    painter.restore()


def _paint_case_overlay(painter: QPainter) -> None:
    x0, y0, xl, x1, y1 = CASE_X0, CASE_Y0, CASE_XL, CASE_X1, CASE_Y1
    rect = QRectF(x0, y0, x1 - x0, y1 - y0)
    painter.save()
    painter.setClipRect(rect)

    # Лёгкое затемнение и охлаждение всего, что за прозрачным пластиком.
    tint = QLinearGradient(0.0, y0, 0.0, y1)
    tint.setColorAt(0.0, QColor(0, 2, 8, 8))
    tint.setColorAt(1.0, QColor(0, 2, 8, 12))
    painter.fillRect(rect, QBrush(tint))

    # Белесая дымка крышки.
    haze = QLinearGradient(x0, y0, x1, y1)
    haze.setColorAt(0.0, QColor(230, 241, 255, 14))
    haze.setColorAt(0.45, QColor(230, 241, 255, 10))
    haze.setColorAt(1.0, QColor(230, 241, 255, 7))
    painter.fillRect(rect, QBrush(haze))

    # Слабый рассеянный диагональный блик.
    painter.save()
    painter.translate(CASE_CX, CASE_CY)
    painter.rotate(29.0)
    for center_y, half, peak in ((-148.0, 225.0, 13), (38.0, 72.0, 7)):
        band = QLinearGradient(0.0, center_y - half, 0.0, center_y + half)
        band.setColorAt(0.0, QColor(235, 243, 255, 0))
        band.setColorAt(0.5, QColor(235, 243, 255, peak))
        band.setColorAt(1.0, QColor(235, 243, 255, 0))
        painter.fillRect(QRectF(-820.0, center_y - half, 1640.0, half * 2.0), QBrush(band))
    painter.restore()

    # Мягкое свечение в верхнем левом углу.
    corner = QRadialGradient(QPointF(x0 + 8.0, y0 + 8.0), 350.0)
    corner.setColorAt(0.0, QColor(235, 245, 255, 9))
    corner.setColorAt(0.55, QColor(235, 245, 255, 4))
    corner.setColorAt(1.0, QColor(235, 245, 255, 0))
    painter.fillRect(rect, QBrush(corner))

    # Едва заметный след ложемента вокруг диска.
    _stroke_circle(painter, CASE_CX, CASE_CY, CASE_R * 1.014, max(0.8, CASE_R * 0.008), 70)
    _stroke_circle(painter, CASE_CX, CASE_CY, CASE_R * 1.032, max(0.7, CASE_R * 0.007), 36)

    # Диск: блики печати, цанговый узел, зеркальное кольцо, борт.
    _paint_disc_overlay(painter, CASE_CX, CASE_CY, CASE_R)

    # Тонкая тёмная рефракция у внутренней кромки крышки.
    inner = 1.2
    painter.fillRect(QRectF(xl, y0 + CASE_RIM + inner, x1 - xl - CASE_RIM - inner, 1.2), QColor(0, 0, 0, 32))
    painter.fillRect(QRectF(xl, y1 - CASE_RIM - inner - 1.2, x1 - xl - CASE_RIM - inner, 1.2), QColor(0, 0, 0, 24))
    painter.fillRect(QRectF(x1 - CASE_RIM - inner - 1.2, y0 + CASE_RIM, 1.2, y1 - y0 - 2 * CASE_RIM), QColor(0, 0, 0, 26))

    _paint_case_spine(painter)
    _paint_case_clips(painter)
    _paint_case_rim(painter)
    _paint_case_seam(painter)
    _paint_case_scratches(painter)
    painter.restore()

    # Отверстие диска остаётся полностью прозрачным даже сквозь крышку.
    painter.save()
    painter.setCompositionMode(QPainter.CompositionMode.CompositionMode_DestinationOut)
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(QColor(0, 0, 0, 255))
    hole = CASE_R * R_HOLE
    painter.drawEllipse(QPointF(CASE_CX, CASE_CY), hole, hole)
    painter.restore()


def _build_overlay(mode: str, pixel_size: int) -> QPixmap:
    pixmap = QPixmap(pixel_size, pixel_size)
    pixmap.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
    scale = pixel_size / SCALE
    painter.scale(scale, scale)
    if mode == COVER_MODE_CASE:
        _paint_case_overlay(painter)
    else:
        _paint_disc_overlay(painter, DISC_CX, DISC_CY, DISC_R)
    painter.end()
    return pixmap


def animated_overlay(mode: str, side: float, dpr: float) -> QPixmap:
    """Кэшированный статичный слой для плитки заданного размера."""
    side_px = max(8, int(round(max(1.0, float(side)) * max(1.0, float(dpr)))))
    key = (mode, side_px, 0)
    cached = _OVERLAY_CACHE.get(key)
    if cached is not None:
        _OVERLAY_CACHE.move_to_end(key)
        return cached
    pixmap = _build_overlay(mode, side_px)
    _OVERLAY_CACHE[key] = pixmap
    while len(_OVERLAY_CACHE) > _OVERLAY_LIMIT:
        _OVERLAY_CACHE.popitem(last=False)
    return pixmap


ART_SUPERSAMPLE_MAX = 3
ART_SUPERSAMPLE_CANVAS_LIMIT = 1600


def art_supersample_factor(
    side: float, dpr: float = 1.0, motion_blur: float = 0.0
) -> int:
    """Кратность суперсэмплинга вращающейся печати диска.

    Поворот ``QPixmap`` силами Qt идёт билинейной передискретизацией в
    один проход, поэтому на произвольном угле печать мылится. Рисуем
    печать в увеличенном холсте и уменьшаем с усреднением: сглаживание
    поворота остаётся, а резкость сохраняется. При смазе движения
    (много проходов подряд) суперсэмплинг выключаем.
    """
    if motion_blur > 0.02:
        return 1
    try:
        physical = max(1.0, float(side) * max(1.0, float(dpr)))
    except (TypeError, ValueError):
        return 1
    factor = int(ART_SUPERSAMPLE_CANVAS_LIMIT // physical)
    return max(1, min(ART_SUPERSAMPLE_MAX, factor))


def _paint_disc_art_source(
    painter: QPainter,
    radius: float,
    source: QPixmap | None,
    src: QRectF,
    pattern_seed: int | None,
) -> None:
    if source is not None and not source.isNull():
        painter.drawPixmap(
            QRectF(-radius, -radius, radius * 2.0, radius * 2.0),
            source,
            src,
        )
    else:
        _paint_disc_pattern(painter, radius, int(pattern_seed or 0))


def paint_animated_cover(
    painter: QPainter,
    width: float,
    height: float,
    mode: str,
    angle: float,
    source: QPixmap | None,
    overlay: QPixmap,
    pattern_seed: int | None = None,
    motion_blur: float = 0.0,
    supersample: int = 1,
) -> None:
    """Рисует диск (с печатью, узором или пустой) и накладывает
    статичный слой."""
    side = max(1.0, min(float(width), float(height)))
    offset_x = (float(width) - side) / 2.0
    offset_y = (float(height) - side) / 2.0
    scale = side / SCALE
    cx, cy, radius = cover_geometry(mode)
    art_ring = _ring_path(cx, cy, radius * R_ART_OUT, radius * R_ART_IN)
    has_art = (
        (source is not None and not source.isNull())
        or pattern_seed is not None
    )
    blur = max(0.0, min(1.0, float(motion_blur)))
    trail = MOTION_BLUR_TRAIL_DEG * blur
    samples = MOTION_BLUR_SAMPLES if blur > 0.02 and trail > 0.5 else 1
    try:
        ss = max(1, int(supersample))
    except (TypeError, ValueError):
        ss = 1
    if samples > 1:
        ss = 1

    sw = float(source.width()) if source is not None else 0.0
    sh = float(source.height()) if source is not None else 0.0
    side_src = min(sw, sh)
    src = QRectF(
        (sw - side_src) / 2.0,
        (sh - side_src) / 2.0,
        side_src,
        side_src,
    )

    if has_art and ss > 1:
        dpr = 1.0
        device = painter.device()
        if device is not None:
            try:
                dpr = max(1.0, float(device.devicePixelRatioF()))
            except (TypeError, ValueError, AttributeError):
                dpr = 1.0
        px = max(1, int(round(side * dpr * ss)))
        canvas = QImage(px, px, QImage.Format.Format_ARGB32_Premultiplied)
        canvas.fill(Qt.GlobalColor.transparent)
        canvas_painter = QPainter(canvas)
        canvas_painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        canvas_painter.setRenderHint(
            QPainter.RenderHint.SmoothPixmapTransform, True
        )
        canvas_painter.scale(px / SCALE, px / SCALE)
        canvas_painter.save()
        canvas_painter.setClipPath(art_ring, Qt.ClipOperation.IntersectClip)
        canvas_painter.translate(cx, cy)
        canvas_painter.rotate(angle)
        _paint_disc_art_source(
            canvas_painter, radius, source, src, pattern_seed
        )
        canvas_painter.restore()
        canvas_painter.end()
        target_px = max(1, int(round(side * dpr)))
        if px != target_px:
            canvas = canvas.scaled(
                target_px,
                target_px,
                Qt.AspectRatioMode.IgnoreAspectRatio,
                Qt.TransformationMode.SmoothTransformation,
            )
        painter.save()
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
        painter.drawImage(
            QRectF(offset_x, offset_y, side, side),
            canvas,
            QRectF(0, 0, target_px, target_px),
        )
        painter.restore()
    else:
        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setRenderHint(
            QPainter.RenderHint.SmoothPixmapTransform, True
        )
        painter.translate(offset_x, offset_y)
        painter.scale(scale, scale)
        if has_art:
            painter.save()
            painter.setClipPath(art_ring, Qt.ClipOperation.IntersectClip)
            if samples <= 1:
                painter.translate(cx, cy)
                painter.rotate(angle)
                _paint_disc_art_source(
                    painter, radius, source, src, pattern_seed
                )
            else:
                # Смаз движения: усредняем несколько положений печати вдоль
                # дуги следа. Каждый следующий слой рисуется с весом w_i,
                # чтобы итог оставался непрозрачным и гладким.
                cumulative = 0.0
                for index in range(samples):
                    x = index / (samples - 1)
                    weight = 0.18 + 0.82 * (x ** 1.4)
                    cumulative += weight
                    sample_angle = angle - trail * (1.0 - x)
                    painter.save()
                    painter.setOpacity(weight / cumulative)
                    painter.translate(cx, cy)
                    painter.rotate(sample_angle)
                    _paint_disc_art_source(
                        painter, radius, source, src, pattern_seed
                    )
                    painter.restore()
            painter.restore()
        else:
            _paint_blank_disc_art(painter, cx, cy, radius)
        painter.restore()

    painter.save()
    painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
    painter.drawPixmap(
        QRectF(offset_x, offset_y, side, side),
        overlay,
        QRectF(overlay.rect()),
    )
    painter.restore()
