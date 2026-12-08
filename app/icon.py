"""Иконка приложения, рисуется кодом — без внешних ассетов."""

from __future__ import annotations

import math

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import (
    QColor,
    QIcon,
    QLinearGradient,
    QPainter,
    QPainterPath,
    QPen,
    QPixmap,
    QRadialGradient,
)

INK = QColor("#0A0A0D")


def build_pixmap(size: int = 256) -> QPixmap:
    pixmap = QPixmap(size, size)
    pixmap.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    painter.setRenderHint(QPainter.RenderHint.TextAntialiasing, True)

    radius = size * 0.225
    background = QPainterPath()
    background.addRoundedRect(QRectF(0, 0, size, size), radius, radius)

    painter.save()
    painter.setClipPath(background)
    gradient = QLinearGradient(0, 0, size, size)
    gradient.setColorAt(0.0, QColor("#FFE782"))
    gradient.setColorAt(0.52, QColor("#FFDB4D"))
    gradient.setColorAt(1.0, QColor("#F2C000"))
    painter.fillPath(background, gradient)

    sheen = QRadialGradient(
        QPointF(size * 0.26, size * 0.12), size * 0.78
    )
    sheen.setColorAt(0.0, QColor(255, 255, 255, 86))
    sheen.setColorAt(1.0, QColor(255, 255, 255, 0))
    painter.fillPath(background, sheen)
    painter.restore()

    painter.setBrush(Qt.BrushStyle.NoBrush)
    painter.setPen(
        QPen(QColor(255, 255, 255, 96), max(1.0, size * 0.007))
    )
    painter.drawPath(background)

    left = size * 0.18
    right = size * 0.82
    center = size / 2
    wave = QPainterPath()
    steps = 260
    for index in range(steps + 1):
        t = index / steps
        envelope = math.sin(math.pi * t) ** 0.7
        x = left + (right - left) * t
        y = center + math.sin(t * math.pi * 4.6) * size * 0.105 * envelope
        if index == 0:
            wave.moveTo(x, y)
        else:
            wave.lineTo(x, y)

    painter.setPen(
        QPen(
            INK,
            max(1.4, size * 0.062),
            Qt.PenStyle.SolidLine,
            Qt.PenCapStyle.RoundCap,
            Qt.PenJoinStyle.RoundJoin,
        )
    )
    painter.drawPath(wave)
    painter.end()
    return pixmap


def build_icon() -> QIcon:
    icon = QIcon()
    for size in (16, 24, 32, 48, 64, 128, 256):
        icon.addPixmap(build_pixmap(size))
    return icon
