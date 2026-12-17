"""Starling the Sterling bird: the wallet's mascot and icon, drawn in code."""
import math
import struct

from PySide6.QtCore import QBuffer, QIODevice, QPointF, QRectF, Qt
from PySide6.QtGui import (
    QBrush, QColor, QImage, QLinearGradient, QPainter, QPainterPath, QPen)


def path(start, *curves):
    q = QPainterPath(QPointF(*start))
    for c in curves:
        q.lineTo(*c) if len(c) == 2 else q.cubicTo(*c)
    q.closeSubpath()
    return q


def blend(a, b, *stops):
    g = QLinearGradient(QPointF(*a), QPointF(*b))
    for at, shade in stops:
        g.setColorAt(at, QColor(shade))
    return QBrush(g)


def star(x, y, size):
    q = QPainterPath()
    for i in range(10):
        r, turn = size if i % 2 == 0 else size * .48, math.pi * (i / 5 - .5)
        point = QPointF(x + r * math.cos(turn), y + r * math.sin(turn))
        q.lineTo(point) if i else q.moveTo(point)
    q.closeSubpath()
    return q


def starling(p, small, tile=True):
    """Starling the Sterling bird, on a 256 by 256 grid. `small` leaves out fine detail."""
    ink = QColor("#2a1a55")
    p.setPen(Qt.NoPen)
    if tile:
        p.setBrush(blend((0, 0), (256, 256), (0, "#ffe873"), (1, "#ffc02e")))
        p.drawRoundedRect(QRectF(4, 4, 248, 248), 58, 58)
    if small:
        p.translate(128, 128)
        p.scale(1.1, 1.1)
        p.translate(-124, -130)
    # legs
    if not small:
        p.setBrush(Qt.NoBrush)
        p.setPen(QPen(QColor("#d8434a"), 8, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
        for x in (112, 146):
            p.drawLine(QPointF(x, 206), QPointF(x + 2, 228))
            p.drawLine(QPointF(x - 12, 232), QPointF(x + 2, 228))
            p.drawLine(QPointF(x + 2, 228), QPointF(x + 18, 232))
        p.setPen(Qt.NoPen)
    # tail
    p.setBrush(ink)
    p.drawPath(path((70, 148), (18, 132), (14, 152), (30, 158), (20, 172), (40, 178), (78, 186)))
    # beak, open in song
    p.setBrush(QColor("#c92f3f"))
    p.drawPath(path((188, 104), (214, 112, 226, 120, 232, 130), (214, 132, 196, 128, 184, 122)))
    p.setBrush(QColor("#f4524d"))
    p.drawPath(path((184, 78), (212, 72, 234, 78, 246, 88), (230, 102, 208, 108, 184, 108)))
    # head tuft
    p.setBrush(QColor("#5a2fb4"))
    p.drawPath(path((118, 48), (106, 34, 98, 28, 86, 26), (92, 32, 94, 38, 96, 44), (84, 42, 76, 44, 70, 50), (84, 50, 92, 58, 98, 68)))
    # body and head in one round shape, with the coat's purple to green shimmer
    body = path((140, 38), (180, 38, 206, 66, 204, 104), (206, 160, 184, 214, 126, 214),
                (74, 214, 50, 178, 58, 138), (66, 104, 78, 92, 86, 74), (96, 50, 116, 38, 140, 38))
    p.setBrush(blend((90, 40), (170, 220), (0, "#7a3fe0"), (.45, "#3b4fd0"), (.75, "#0fa3a8"), (1, "#2fcf8f")))
    p.drawPath(body)
    # wing, raised in a wave
    wing = path((134, 140), (112, 124, 84, 110, 50, 84) if not small else (112, 126, 84, 114, 54, 92),
                (48, 100, 50, 108, 56, 116), (46, 114, 40, 114, 34, 112), (38, 128, 46, 138, 56, 144),
                (48, 146, 44, 146, 38, 146), (56, 178, 104, 192, 134, 140))
    p.setBrush(blend((40, 90), (130, 180), (0, "#4a22a0"), (1, "#3a35b8")))
    p.drawPath(wing)
    # star flecks
    p.setBrush(QColor("#ffe37a"))
    for x, y, r in (((150, 150, 15), (176, 168, 13)) if small else
                    ((152, 146, 9), (178, 152, 8), (134, 172, 8), (162, 174, 10), (140, 196, 7), (184, 128, 6))):
        p.drawPath(star(x, y, r))
    # cheek and eye
    if not small:
        p.setBrush(QColor(255, 120, 170, 150))
        p.drawEllipse(QPointF(150, 116), 13, 8)
    p.setBrush(QColor("#ffffff"))
    p.drawEllipse(QPointF(160, 82), 25, 26)
    p.setBrush(ink); p.drawEllipse(QPointF(166, 83), 15, 17)
    p.setBrush(QColor("#ffffff"))
    p.drawEllipse(QPointF(171, 76), 6, 6)
    if not small:
        p.drawEllipse(QPointF(161, 91), 3, 3)


def picture(size, tile=True):
    """Draw large, then shrink, for smooth edges at any size."""
    image = QImage(size * 4, size * 4, QImage.Format_ARGB32_Premultiplied)
    image.fill(Qt.transparent)
    p = QPainter(image)
    p.setRenderHint(QPainter.Antialiasing)
    p.scale(size * 4 / 256, size * 4 / 256)
    starling(p, size <= 32, tile)
    p.end()
    return image.scaled(size, size, Qt.KeepAspectRatio, Qt.SmoothTransformation)


def save_ico(path, sizes=(16, 20, 24, 32, 40, 48, 64, 256)):
    """A Windows icon holding a separate drawing for each size."""
    pictures = []
    for size in sizes:
        buffer = QBuffer()
        buffer.open(QIODevice.WriteOnly)
        picture(size).save(buffer, "PNG")
        pictures.append(bytes(buffer.data()))
    header, offset = struct.pack("<HHH", 0, 1, len(sizes)), 6 + 16 * len(sizes)
    for size, data in zip(sizes, pictures):
        header += struct.pack("<BBBBHHII", size % 256, size % 256, 0, 0, 1, 32, len(data), offset)
        offset += len(data)
    with open(path, "wb") as f:
        f.write(header + b"".join(pictures))
