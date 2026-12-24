"""Квадратные обложки-болванки CD-R для треков без настоящей обложки.

Рисунок повторяет утверждённые макеты из ``D:\\Макеты`` и рисуется
векторно под любой запрошенный размер: от плитки и мини-плеера трея до
крупной анимированной обложки.
"""

from __future__ import annotations

import base64
import math
import os
import random
import threading
import zlib
from pathlib import Path

from PySide6.QtCore import QByteArray, QPointF, QRectF, Qt
from PySide6.QtGui import (
    QColor,
    QConicalGradient,
    QFont,
    QFontDatabase,
    QFontMetricsF,
    QImage,
    QLinearGradient,
    QPainter,
    QPainterPath,
    QPen,
    QRadialGradient,
)
from PySide6.QtSvg import QSvgRenderer

from app.blank_cover_logo import CD_RECORDABLE_SVG_Z
from app.generated_covers import COVER_COUNT, parse_generated_cover_url

PALETTES: tuple[dict[str, str], ...] = (
    {
        "name": "Золото",
        "dark": "#8f5a14",
        "base": "#d9a63c",
        "mid": "#e9bb50",
        "light": "#efcd76",
        "hot": "#f9df99",
        "sample": "Ночной эфир",
    },
    {
        "name": "Серебро",
        "dark": "#6b727c",
        "base": "#b8bec7",
        "mid": "#d8dde4",
        "light": "#f0f3f6",
        "hot": "#ffffff",
        "ink": "#3c444e",
        "sample": "Спокойное утро",
    },
    {
        "name": "Синий",
        "dark": "#2a53a6",
        "base": "#4a8fe6",
        "mid": "#73b0f2",
        "light": "#b8d8ff",
        "hot": "#ecf5ff",
        "ink": "#1c3f8a",
        "sample": "Город спит",
    },
    {
        "name": "Зелёный",
        "dark": "#246b3a",
        "base": "#4fb56c",
        "mid": "#79cf8d",
        "light": "#bfeccc",
        "hot": "#f0fff4",
        "ink": "#1b4d2a",
        "sample": "Тихий свет",
    },
    {
        "name": "Лаванда",
        "dark": "#5f4d92",
        "base": "#a596d4",
        "mid": "#c5b7ec",
        "light": "#e6ddfa",
        "hot": "#faf7ff",
        "ink": "#453579",
        "sample": "Всё по-другому",
    },
    {
        "name": "Роза",
        "dark": "#96526f",
        "base": "#d28ca8",
        "mid": "#eeb4ca",
        "light": "#fad7e4",
        "hot": "#fff5f9",
        "ink": "#70354f",
        "sample": "Очень длинный трек",
    },
    {
        "name": "Красный",
        "dark": "#841515",
        "base": "#cf2d2f",
        "mid": "#df4747",
        "light": "#ef8585",
        "hot": "#ffd6d6",
        "sample": "Без исполнителя",
    },
)

_COVER_SIZE = 1024.0
_APP_DISC_R = 492.0
_MOCK_R = 472.0
_SCALE = _APP_DISC_R / _MOCK_R
_CX = 540.0
_CY = 536.0
_SURFACE_R = _MOCK_R * 0.956
_TWO_PI = math.tau

_NOISE_SIZE = 500
_NOISE_LOCK = threading.RLock()
_NOISE: QImage | None = None

_LOGO_LOCK = threading.RLock()
_LOGO_BYTES: QByteArray | None = None
_LOGO_RENDERER: QSvgRenderer | None = None
_LOGO_IMAGES: dict[tuple[int, int, int, int], QImage] = {}
_FONTS_LOCK = threading.RLock()
_FONTS_LOADED = False


def _ensure_fonts() -> None:
    """Регистрирует нужные шрифты, чтобы печать не зависела от платформы."""
    global _FONTS_LOADED
    if _FONTS_LOADED:
        return
    with _FONTS_LOCK:
        if _FONTS_LOADED:
            return
        windir = os.environ.get("WINDIR") or r"C:\Windows"
        font_dirs = (Path(windir) / "Fonts", Path(r"C:\Windows\Fonts"))
        for name in (
            "segoeui.ttf",
            "segoeuib.ttf",
            "seguibl.ttf",
            "seguibli.ttf",
            "seguisb.ttf",
            "seguisbi.ttf",
            "Inkfree.ttf",
        ):
            for directory in font_dirs:
                candidate = directory / name
                if candidate.is_file():
                    QFontDatabase.addApplicationFont(str(candidate))
                    break
        _FONTS_LOADED = True


def _mix(a: QColor, b: QColor, t: float) -> QColor:
    return QColor(
        int(a.red() + (b.red() - a.red()) * t),
        int(a.green() + (b.green() - a.green()) * t),
        int(a.blue() + (b.blue() - a.blue()) * t),
        int(a.alpha() + (b.alpha() - a.alpha()) * t),
    )


def _rgba(r: int, g: int, b: int, a: int = 255) -> QColor:
    return QColor(r, g, b, a)


def _noise_image() -> QImage:
    global _NOISE
    with _NOISE_LOCK:
        if _NOISE is not None:
            return _NOISE
        rng = random.Random(77123)
        size = _NOISE_SIZE
        raw = bytearray(size * size * 4)
        for index in range(size * size):
            value = rng.randrange(90, 170)
            offset = index * 4
            raw[offset] = value
            raw[offset + 1] = value
            raw[offset + 2] = value
            raw[offset + 3] = 13
        _NOISE = QImage(
            raw, size, size, QImage.Format.Format_RGBA8888
        ).copy()
        return _NOISE


def _logo_renderer() -> QSvgRenderer:
    global _LOGO_BYTES, _LOGO_RENDERER
    with _LOGO_LOCK:
        if _LOGO_RENDERER is None:
            svg = zlib.decompress(base64.b64decode(CD_RECORDABLE_SVG_Z))
            _LOGO_BYTES = QByteArray(svg)
            _LOGO_RENDERER = QSvgRenderer(_LOGO_BYTES)
        return _LOGO_RENDERER


def _tinted_logo(ink: QColor, alpha: int = 246) -> QImage:
    key = (ink.red(), ink.green(), ink.blue(), alpha)
    with _LOGO_LOCK:
        cached = _LOGO_IMAGES.get(key)
        if cached is not None:
            return cached
        renderer = _logo_renderer()
        image = QImage(
            424, 314, QImage.Format.Format_ARGB32_Premultiplied
        )
        image.fill(Qt.GlobalColor.transparent)
        painter = QPainter(image)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        if renderer.isValid():
            renderer.render(painter, QRectF(0.0, 0.0, 424.0, 314.0))
        else:
            font = QFont("Segoe UI")
            font.setPixelSize(40)
            font.setWeight(QFont.Weight.Black)
            painter.setFont(font)
            painter.setPen(QColor(0, 0, 0, 255))
            painter.drawText(
                QRectF(0.0, 0.0, 424.0, 314.0),
                int(Qt.AlignmentFlag.AlignCenter),
                "COMPACT disc",
            )
        painter.setCompositionMode(
            QPainter.CompositionMode.CompositionMode_SourceIn
        )
        painter.fillRect(
            image.rect(),
            QColor(ink.red(), ink.green(), ink.blue(), alpha),
        )
        painter.end()
        _LOGO_IMAGES[key] = image
        return image


def _draw_print_details(
    painter: QPainter, pal: dict[str, str], title: str
) -> None:
    """Печать на болванке: CD-R, Compact Disc, 52x и строки для подписи."""
    ink = QColor(pal.get("ink", "#ffffff"))

    def text(
        rect: QRectF,
        flags: int,
        value: str,
        font: QFont,
        alpha: int = 246,
    ) -> None:
        painter.setFont(font)
        color = QColor(ink)
        color.setAlpha(alpha)
        painter.setPen(color)
        painter.drawText(rect, flags, value)

    left_flags = int(
        Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter
    )

    # Слева: крупное CD-R и компактный официальный логотип.
    block_center_x = 228.0
    font_cdr = QFont("Segoe UI")
    font_cdr.setPixelSize(66)
    font_cdr.setWeight(QFont.Weight.Black)
    font_cdr.setItalic(True)
    cdr_path = QPainterPath()
    cdr_path.addText(0.0, 0.0, font_cdr, "CD-R")
    bounds = cdr_path.boundingRect()
    target_w = 158.0
    scale_x = target_w / max(1.0, bounds.width())
    painter.save()
    painter.translate(
        block_center_x - target_w / 2.0 - bounds.left() * scale_x,
        480.0,
    )
    painter.scale(scale_x, 1.0)
    painter.fillPath(
        cdr_path, QColor(ink.red(), ink.green(), ink.blue(), 248)
    )
    painter.restore()

    logo_w = 88.0
    logo_h = logo_w * 400.0 / 540.0
    logo_rect = QRectF(
        block_center_x - logo_w / 2.0, 492.0, logo_w, logo_h
    )
    painter.drawImage(logo_rect, _tinted_logo(ink, 246))

    # Справа: раздвоенная капсула 700MB / 80MIN с вырезанным текстом.
    badge_center_x = 846.0
    font_num = QFont("Segoe UI")
    font_num.setPixelSize(25)
    font_num.setWeight(QFont.Weight.Bold)
    font_num.setItalic(True)
    font_unit = QFont("Segoe UI")
    font_unit.setPixelSize(16)
    font_unit.setWeight(QFont.Weight.Bold)
    font_unit.setItalic(True)
    fm_num = QFontMetricsF(font_num)
    fm_unit = QFontMetricsF(font_unit)
    w700 = fm_num.horizontalAdvance("700")
    wmb = fm_unit.horizontalAdvance("MB")
    w80 = fm_num.horizontalAdvance("80")
    wmin = fm_unit.horizontalAdvance("MIN")
    inner_gap = 2.0
    left_w = w700 + inner_gap + wmb
    right_w = w80 + inner_gap + wmin
    slash_gap = 10.0
    pad_x = 15.0
    badge_w = pad_x * 2 + left_w + slash_gap + right_w
    badge_h = 42.0
    badge_x = badge_center_x - badge_w / 2.0
    badge_y = 432.0
    badge_path = QPainterPath()
    badge_path.addRoundedRect(
        QRectF(badge_x, badge_y, badge_w, badge_h),
        badge_h / 2.0,
        badge_h / 2.0,
    )
    cut_path = QPainterPath()
    baseline = badge_y + 30.0
    x_cursor = badge_x + pad_x
    cut_path.addText(QPointF(x_cursor, baseline), font_num, "700")
    x_cursor += w700 + inner_gap
    cut_path.addText(QPointF(x_cursor, baseline - 2.0), font_unit, "MB")
    x_cursor += wmb + slash_gap
    cut_path.addText(QPointF(x_cursor, baseline), font_num, "80")
    x_cursor += w80 + inner_gap
    cut_path.addText(QPointF(x_cursor, baseline - 2.0), font_unit, "MIN")
    slash_mid = badge_x + pad_x + left_w + slash_gap / 2.0
    slash_cut = QPainterPath()
    slash_cut.moveTo(slash_mid + 3.2, badge_y - 1)
    slash_cut.lineTo(slash_mid + 7.2, badge_y - 1)
    slash_cut.lineTo(slash_mid - 0.8, badge_y + badge_h + 1)
    slash_cut.lineTo(slash_mid - 4.8, badge_y + badge_h + 1)
    slash_cut.closeSubpath()
    capsule = badge_path.subtracted(cut_path).subtracted(slash_cut)
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(
        QColor(ink.red(), ink.green(), ink.blue(), 242)
    )
    painter.drawPath(capsule)

    # Крупный 52x вплотную к капсуле.
    font_speed = QFont("Segoe UI")
    font_speed.setPixelSize(94)
    font_speed.setWeight(QFont.Weight.Black)
    font_speed.setItalic(True)
    font_x = QFont("Segoe UI")
    font_x.setPixelSize(36)
    font_x.setWeight(QFont.Weight.Black)
    font_x.setItalic(True)
    w52 = QFontMetricsF(font_speed).horizontalAdvance("52")
    wx = QFontMetricsF(font_x).horizontalAdvance("x")
    total_w = w52 + 2.0 + wx
    x0 = badge_center_x - total_w / 2.0
    base_y = 552.0
    painter.setPen(QColor(ink.red(), ink.green(), ink.blue(), 248))
    painter.setFont(font_speed)
    painter.drawText(QPointF(x0, base_y), "52")
    painter.setFont(font_x)
    painter.drawText(QPointF(x0 + w52 + 2.0, base_y - 34.0), "x")

    # Пять строк для подписи; крайние сужаются по форме диска.
    font_label = QFont("Segoe UI")
    font_label.setPixelSize(21)
    font_label.setWeight(QFont.Weight.DemiBold)
    rows = 5
    x_left = 252.0
    y_top = 736.0
    row_step = 36.0
    labels = ("Title", "Date", "Contents")
    title_line_start = x_left
    title_line_end = x_left + 300.0
    title_line_y = y_top + 27.0
    circle_r = _SURFACE_R - 7.0
    for index in range(rows):
        row_y = y_top + index * row_step
        line_y = row_y + 26.0
        dy = line_y - _CY
        half = math.sqrt(max(0.0, circle_r * circle_r - dy * dy))
        row_left = max(x_left, _CX - half + 44.0)
        row_right = _CX + half - 44.0
        line_x0 = row_left
        if index < len(labels):
            label = labels[index]
            text(
                QRectF(x_left, row_y, 160.0, 28.0),
                left_flags,
                label,
                font_label,
                232,
            )
            lw = QFontMetricsF(font_label).horizontalAdvance(label)
            line_x0 = max(row_left, x_left + lw + 14.0)
            if index == 0:
                title_line_start = line_x0
                title_line_end = row_right
                title_line_y = line_y
        painter.setPen(
            QPen(
                QColor(ink.red(), ink.green(), ink.blue(), 176),
                1.8,
            )
        )
        painter.drawLine(
            QPointF(line_x0, line_y), QPointF(row_right, line_y)
        )

    # Название трека чёрным «маркером» на строке Title.
    marker_text = " ".join(str(title or "").split())
    if marker_text:
        font_marker = QFont("Ink Free")
        font_marker.setFamilies(["Ink Free", "Segoe UI", "Arial"])
        font_marker.setWeight(QFont.Weight.Bold)
        avail = max(24.0, title_line_end - title_line_start - 16.0)
        size = 38
        while size > 14:
            font_marker.setPixelSize(size)
            if QFontMetricsF(font_marker).horizontalAdvance(
                marker_text
            ) <= avail:
                break
            size -= 2
        font_marker.setPixelSize(size)
        metrics = QFontMetricsF(font_marker)
        if metrics.horizontalAdvance(marker_text) > avail:
            marker_text = metrics.elidedText(
                marker_text,
                Qt.TextElideMode.ElideRight,
                avail,
            )
        painter.save()
        painter.setClipRect(
            QRectF(
                title_line_start + 4.0,
                y_top - 10.0,
                max(0.0, title_line_end - title_line_start - 8.0),
                46.0,
            )
        )
        painter.translate(title_line_start + 8.0, title_line_y - 3.0)
        painter.rotate(-1.4)
        painter.setFont(font_marker)
        painter.setPen(QColor(23, 24, 28, 238))
        painter.drawText(QPointF(0.0, 0.0), marker_text)
        painter.restore()


def _paint_blank_surface(
    painter: QPainter, pal: dict[str, str], vis: QRectF
) -> None:
    """Металлическая поверхность болванки: базовый цвет, сектора
    отражения, радужность и мягкий блик."""
    c_dark = QColor(pal["dark"])
    c_base = QColor(pal["base"])
    c_mid = QColor(pal["mid"])
    c_light = QColor(pal["light"])
    c_hot = QColor(pal["hot"])
    white = QColor("#ffffff")

    base = QLinearGradient(vis.topLeft(), vis.bottomRight())
    base.setColorAt(0.00, _mix(c_light, white, 0.08))
    base.setColorAt(0.13, _mix(c_base, c_light, 0.40))
    base.setColorAt(0.28, c_mid)
    base.setColorAt(0.43, _mix(c_base, c_dark, 0.22))
    base.setColorAt(0.57, c_base)
    base.setColorAt(0.70, _mix(c_dark, c_base, 0.55))
    base.setColorAt(0.84, c_mid)
    base.setColorAt(0.93, _mix(c_light, white, 0.06))
    base.setColorAt(1.00, _mix(c_base, c_dark, 0.24))
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(base)
    painter.drawRect(vis)

    cone = QConicalGradient(_CX, _CY, 19.0)
    for pos, color in (
        (0.00, _rgba(c_dark.red(), c_dark.green(), c_dark.blue(), 165)),
        (0.12, c_base),
        (0.27, _mix(c_light, c_mid, 0.25)),
        (0.40, _mix(c_hot, c_mid, 0.5)),
        (0.52, c_base),
        (0.64, _rgba(c_dark.red(), c_dark.green(), c_dark.blue(), 155)),
        (0.76, c_mid),
        (0.88, _mix(c_light, c_mid, 0.25)),
        (1.00, _rgba(c_dark.red(), c_dark.green(), c_dark.blue(), 165)),
    ):
        cone.setColorAt(pos, QColor(color))
    painter.setBrush(cone)
    painter.drawRect(vis)

    irid = QConicalGradient(_CX, _CY, 41.0)
    irid.setColorAt(0.00, _rgba(255, 255, 255, 0))
    irid.setColorAt(0.10, _rgba(120, 255, 220, 16))
    irid.setColorAt(0.22, _rgba(120, 190, 255, 18))
    irid.setColorAt(0.38, _rgba(255, 140, 220, 14))
    irid.setColorAt(0.52, _rgba(255, 228, 120, 16))
    irid.setColorAt(0.68, _rgba(140, 255, 170, 12))
    irid.setColorAt(0.82, _rgba(160, 140, 255, 15))
    irid.setColorAt(1.00, _rgba(255, 255, 255, 0))
    painter.setBrush(irid)
    painter.drawRect(vis)

    soft = QRadialGradient(
        _CX - _MOCK_R * 0.38,
        _CY - _MOCK_R * 0.46,
        _MOCK_R * 0.74,
    )
    soft.setColorAt(0.0, _rgba(255, 255, 255, 8))
    soft.setColorAt(0.33, _rgba(255, 255, 255, 2))
    soft.setColorAt(1.0, _rgba(255, 255, 255, 0))
    painter.setBrush(soft)
    painter.drawRect(vis)


def _paint_blank_grain(painter: QPainter, side: int) -> None:
    noise = _noise_image()
    tile = max(1, int(round(side * _NOISE_SIZE / _COVER_SIZE)))
    for ty in range(0, side, tile):
        for tx in range(0, side, tile):
            painter.drawImage(
                QRectF(tx, ty, tile, tile),
                noise,
                QRectF(0.0, 0.0, _NOISE_SIZE, _NOISE_SIZE),
            )


def _make_cover_painter(image: QImage) -> QPainter:
    painter = QPainter(image)
    painter.setRenderHints(
        QPainter.RenderHint.Antialiasing
        | QPainter.RenderHint.TextAntialiasing
        | QPainter.RenderHint.SmoothPixmapTransform,
        True,
    )
    return painter


def _begin_cover_layout(painter: QPainter, side: int) -> QRectF:
    side_scale = side / _COVER_SIZE
    painter.scale(side_scale, side_scale)
    painter.translate(_COVER_SIZE / 2.0, _COVER_SIZE / 2.0)
    painter.scale(_SCALE, _SCALE)
    painter.translate(-_CX, -_CY)
    half = (_COVER_SIZE / 2.0) / _SCALE + 4.0
    return QRectF(_CX - half, _CY - half, half * 2.0, half * 2.0)


def render_blank_cover(
    side: int,
    variant: int,
    title: str = "",
) -> QImage:
    """Рисует квадратную обложку-болванку заданного размера."""
    _ensure_fonts()
    side = max(16, int(side))
    variant = int(variant) % COVER_COUNT
    pal = PALETTES[variant]

    image = QImage(side, side, QImage.Format.Format_ARGB32_Premultiplied)
    image.fill(QColor(pal["base"]))
    painter = _make_cover_painter(image)
    painter.save()
    vis = _begin_cover_layout(painter, side)
    _paint_blank_surface(painter, pal, vis)
    _draw_print_details(painter, pal, title or pal["sample"])
    painter.restore()
    _paint_blank_grain(painter, side)
    painter.end()
    return image


def render_blank_cover_surface(side: int, variant: int) -> QImage:
    """Неподвижная поверхность болванки без печати (для диска)."""
    side = max(16, int(side))
    variant = int(variant) % COVER_COUNT
    pal = PALETTES[variant]
    image = QImage(side, side, QImage.Format.Format_ARGB32_Premultiplied)
    image.fill(QColor(pal["base"]))
    painter = _make_cover_painter(image)
    painter.save()
    vis = _begin_cover_layout(painter, side)
    _paint_blank_surface(painter, pal, vis)
    painter.restore()
    _paint_blank_grain(painter, side)
    painter.end()
    return image


def render_blank_cover_print(
    side: int, variant: int, title: str = ""
) -> QImage:
    """Прозрачный слой печати болванки (вращается вместе с диском)."""
    _ensure_fonts()
    side = max(16, int(side))
    variant = int(variant) % COVER_COUNT
    pal = PALETTES[variant]
    image = QImage(side, side, QImage.Format.Format_ARGB32_Premultiplied)
    image.fill(Qt.GlobalColor.transparent)
    painter = _make_cover_painter(image)
    painter.save()
    _begin_cover_layout(painter, side)
    _draw_print_details(painter, pal, title or pal["sample"])
    painter.restore()
    painter.end()
    return image


def _generated_cover_side(size: str) -> int:
    side = 200
    try:
        width_text, height_text = size.split("x", 1)
        width = max(0, int(width_text))
        height = max(0, int(height_text))
    except (AttributeError, ValueError):
        width = height = 0
    if width > 0 and height > 0:
        side = min(max(width, height), 600)
    return side


def render_generated_cover_url(url: str, size: str) -> QImage:
    """Обложка по адресу ``generated-cover:`` под запрошенный размер."""
    from app.generated_covers import cover_variant_for_digest

    digest, title = parse_generated_cover_url(url)
    variant = cover_variant_for_digest(digest)
    return render_blank_cover(_generated_cover_side(size), variant, title)


def render_generated_cover_print_url(url: str, size: str) -> QImage:
    """Прозрачный слой печати болванки по адресу ``generated-cover:``."""
    from app.generated_covers import cover_variant_for_digest

    digest, title = parse_generated_cover_url(url)
    variant = cover_variant_for_digest(digest)
    return render_blank_cover_print(
        _generated_cover_side(size), variant, title
    )
