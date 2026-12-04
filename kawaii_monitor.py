#!/usr/bin/env python3
"""Kawaii Monitor - an anime-styled system monitor for CachyOS / Arch Linux.

Shows CPU, GPU, main drive, secondary drive and network activity, with a
mascot who comments on what your machine is doing.

Settings live in ~/.config/kawaii-monitor/config.json (created on first run).
"""
from __future__ import annotations

import json
import math
import os
import platform
import random
import socket
import sys
import time
from collections import deque
from pathlib import Path

import psutil
from PySide6.QtCore import QPointF, QRect, QRectF, Qt, QTimer
from PySide6.QtGui import (QAction, QBrush, QColor, QConicalGradient, QFont, QImageReader, QMovie,
                           QFontDatabase, QFontMetrics, QIcon, QLinearGradient,
                           QPainter, QPainterPath, QPen, QPixmap, QRadialGradient)
from PySide6.QtWidgets import (QApplication, QGridLayout, QHBoxLayout, QLabel,
                               QMenu, QSizePolicy, QVBoxLayout, QWidget)

import sensors as S

APP_DIR = Path(__file__).resolve().parent
CONFIG_PATH = Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config")) / "kawaii-monitor" / "config.json"

DEFAULT_CONFIG = {
    "mascot_name": "Mimi",
    "mascot_image": "",            # empty = bundled assets/mascot.png
    "mascot_folder": "",           # optional folder of mood images: happy.png, sleepy.gif, panic.png ...
    "mascot_effects": True,        # Zzz, music notes, sweat drops, sparkles, hearts
    "mascot_dance": "",            # dance animation (GIF/WebP); empty = bundled one (only with the bundled mascot)
    "mascot_head_box": None,       # where her head is, as fractions [x0, y0, x1, y1]; null = automatic
    "dance": "always",             # "always", "active" (only when busy/gaming/downloading) or "off"
    "main_mount": "/",
    "secondary_mount": "",         # empty = auto-detect a mount on another disk
    "network_interface": "",       # empty = interface with the default route
    "refresh_ms": 1000,
    "theme": "light",              # "light" (white & pink) or "dark" (night sky)
    "petals": True,                # falling sakura petals (turn off to save a little CPU)
    "always_on_top": False,
    "temp_warn_c": 80,
    "temp_hot_c": 90,
}

# ---------------------------------------------------------------- palette
THEMES = {
    # White & pink (default)
    "light": dict(
        BG_TOP="#fffafd", BG_BOTTOM="#ffe4f0", TEXT="#4a2a44", MUTED="#a47593",
        PINK="#ff5fa8", LAVENDER="#e46fb8", SKY="#e0569a", MINT="#c2397c",
        PEACH="#ff8f6b", HOT="#e8305f",
        INK="#d63f86", INK_GAIN=1.4,                # tracks, grid lines, empty bars
        CARD_TOP="#ffffffee", CARD_BOTTOM="#fff5fad8",
        BUBBLE_BG="#ffffff", BUBBLE_TEXT="#4a2a44",
        SHADOW="#d63f86", SHADOW_GAIN=0.45, SPARKLE="#ffb627", DROP_EDGE="#6aa8dc",
        DOTS="#ff8fc7", PETAL="#ff9fca", MENU_BG="#ffffff", BERRY="#d65db1",
    ),
    # The original night-sky look
    "dark": dict(
        BG_TOP="#1d1633", BG_BOTTOM="#2c1f4a", TEXT="#f7eefe", MUTED="#b6a7d8",
        PINK="#ff8fc7", LAVENDER="#b69cff", SKY="#7fd6ff", MINT="#8ef0c8",
        PEACH="#ffb38a", HOT="#ff5c8a",
        INK="#ffffff", INK_GAIN=1.0,
        CARD_TOP="#ffffff14", CARD_BOTTOM="#ffffff08",
        BUBBLE_BG="#fff3fa", BUBBLE_TEXT="#3a2350",
        SHADOW="#0a0519", SHADOW_GAIN=1.0, SPARKLE="#fff3b0", DROP_EDGE="#ffffff",
        DOTS="#ffffff", PETAL="#ffb7d9", MENU_BG="#2a1f45", BERRY="#ffd36e",
    ),
}


def _qc(hexstr: str) -> QColor:
    """'#rrggbb' or '#rrggbbaa' -> QColor."""
    h = hexstr.lstrip("#")
    c = QColor("#" + h[:6])
    if len(h) == 8:
        c.setAlpha(int(h[6:], 16))
    return c


def apply_theme(name: str):
    """Set the module-level colours. Must run before any widget is created."""
    t = THEMES.get(name, THEMES["light"])
    g = globals()
    for k, v in t.items():
        if k in ("TEXT", "MUTED", "BUBBLE_TEXT", "MENU_BG"):
            g[k] = v                      # used in style sheets as strings
        elif isinstance(v, str):
            g[k] = _qc(v)
        else:
            g[k] = v


def ink(alpha: int) -> QColor:
    """Theme overlay colour (tracks, grid lines) at a given strength."""
    c = QColor(INK); c.setAlpha(min(255, int(alpha * INK_GAIN)))
    return c


apply_theme("light")


def load_config() -> dict:
    cfg = dict(DEFAULT_CONFIG)
    try:
        cfg.update(json.loads(CONFIG_PATH.read_text()))
    except FileNotFoundError:
        CONFIG_PATH.parent.mkdir(parents=True, exist_ok=True)
        CONFIG_PATH.write_text(json.dumps(DEFAULT_CONFIG, indent=2))
    except (OSError, json.JSONDecodeError) as e:
        print(f"kawaii-monitor: couldn't read {CONFIG_PATH}: {e} (using defaults)", file=sys.stderr)
        return cfg
    try:  # add any new options to an older config file, keeping the user's values
        on_disk = json.loads(CONFIG_PATH.read_text())
        if set(DEFAULT_CONFIG) - set(on_disk):
            CONFIG_PATH.write_text(json.dumps({**DEFAULT_CONFIG, **on_disk}, indent=2))
    except (OSError, json.JSONDecodeError):
        pass
    return cfg


def pick_font_family() -> str:
    have = set(QFontDatabase.families())
    for fam in ("M PLUS Rounded 1c", "Nunito", "Quicksand", "Varela Round",
                "Comfortaa", "Noto Sans", "Cantarell", "DejaVu Sans"):
        if fam in have:
            return fam
    return QApplication.font().family()


def has_japanese_font() -> bool:
    return bool(QFontDatabase.families(QFontDatabase.WritingSystem.Japanese))


def level_colors(frac: float, warn=0.7, hot=0.9) -> tuple[QColor, QColor]:
    if frac >= hot:
        return HOT, PEACH
    if frac >= warn:
        return PEACH, PINK
    return PINK, LAVENDER


def fmt_uptime(sec: float) -> str:
    d, r = divmod(int(sec), 86400)
    h, r = divmod(r, 3600)
    m = r // 60
    return f"{d}d {h}h {m}m" if d else f"{h}h {m}m"


# ================================================================ widgets
class RingGauge(QWidget):
    """Circular gauge with a gradient arc and a big number in the middle."""

    def __init__(self, size=128, thickness=12, parent=None):
        super().__init__(parent)
        self.setFixedSize(size, size)
        self.thick = thickness
        self.value = 0.0           # 0..1, animated toward target
        self.target = 0.0
        self.text = "--"
        self.sub = ""
        self.c1, self.c2 = PINK, LAVENDER
        self._anim = QTimer(self, interval=16, timeout=self._step)

    def set(self, frac: float | None, text: str, sub: str = "", colors=None):
        self.target = 0.0 if frac is None else max(0.0, min(1.0, frac))
        self.text, self.sub = text, sub
        if colors:
            self.c1, self.c2 = colors
        self._anim.start()

    def _step(self):
        self.value += (self.target - self.value) * 0.2
        if abs(self.target - self.value) < 0.002:
            self.value = self.target
            self._anim.stop()
        self.update()

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        m = self.thick / 2 + 2
        r = QRectF(m, m, self.width() - 2 * m, self.height() - 2 * m)

        # soft glow behind the ring
        glow = QRadialGradient(r.center(), r.width() / 2 + 6)
        gc = QColor(self.c1); gc.setAlpha(int(40 + 60 * self.value))
        glow.setColorAt(0.6, gc); glow.setColorAt(1.0, QColor(0, 0, 0, 0))
        p.setPen(Qt.NoPen); p.setBrush(glow); p.drawEllipse(r.adjusted(-6, -6, 6, 6))

        track = QPen(ink(28), self.thick); track.setCapStyle(Qt.RoundCap)
        p.setPen(track); p.setBrush(Qt.NoBrush); p.drawArc(r, 0, 360 * 16)

        if self.value > 0.001:
            grad = QConicalGradient(r.center(), 90)
            grad.setColorAt(0.0, self.c1)
            grad.setColorAt(1.0 - self.value, self.c2)
            grad.setColorAt(1.0, self.c1)
            arc = QPen(QBrush(grad), self.thick); arc.setCapStyle(Qt.RoundCap)
            p.setPen(arc)
            p.drawArc(r, 90 * 16, -int(self.value * 360 * 16))

        f = p.font()
        f.setPixelSize(int(self.height() * 0.2)); f.setBold(True); p.setFont(f)
        p.setPen(QColor(TEXT))
        p.drawText(r.adjusted(0, -8, 0, -8), Qt.AlignCenter, self.text)
        if self.sub:
            f.setPixelSize(max(10, int(self.height() * 0.095))); f.setBold(False); p.setFont(f)
            p.setPen(QColor(MUTED))
            p.drawText(r.adjusted(0, self.height() * 0.22, 0, 0), Qt.AlignCenter, self.sub)


class Sparkline(QWidget):
    """Rolling history graph. Supports one or two series (e.g. read/write)."""

    def __init__(self, colors, length=60, floor=1.0, fixed_max=None, parent=None):
        super().__init__(parent)
        self.colors = colors
        self.series = [deque([0.0] * length, maxlen=length) for _ in colors]
        self.floor = floor
        self.fixed_max = fixed_max
        self.setMinimumHeight(46)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)

    def push(self, *values):
        for s, v in zip(self.series, values):
            s.append(float(v or 0.0))
        self.update()

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        w, h = self.width(), self.height()
        bg = QPainterPath(); bg.addRoundedRect(QRectF(0, 0, w, h), 10, 10)
        p.fillPath(bg, ink(10))
        p.setClipPath(bg)
        p.setPen(QPen(ink(18), 1, Qt.DashLine))
        for i in (1, 2, 3):
            p.drawLine(QPointF(0, h * i / 4), QPointF(w, h * i / 4))

        top = self.fixed_max or max(self.floor, *(max(s) for s in self.series)) * 1.15
        for s, col in zip(self.series, self.colors):
            n = len(s)
            pts = [QPointF(w * i / (n - 1), h - 4 - (h - 8) * min(v / top, 1.0)) for i, v in enumerate(s)]
            path = QPainterPath(pts[0])
            for a, b in zip(pts, pts[1:]):           # smooth curve through the points
                mx = (a.x() + b.x()) / 2
                path.cubicTo(QPointF(mx, a.y()), QPointF(mx, b.y()), b)
            fill = QPainterPath(path); fill.lineTo(w, h); fill.lineTo(0, h); fill.closeSubpath()
            g = QLinearGradient(0, 0, 0, h)
            c = QColor(col); c.setAlpha(90); g.setColorAt(0, c)
            c = QColor(col); c.setAlpha(0); g.setColorAt(1, c)
            p.fillPath(fill, g)
            p.setPen(QPen(col, 2)); p.drawPath(path)
            p.setBrush(col); p.setPen(Qt.NoPen); p.drawEllipse(pts[-1], 3, 3)


class CoreBars(QWidget):
    """One tiny vertical bar per CPU thread."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.vals: list[float] = []
        self.setFixedHeight(30)

    def set(self, vals):
        self.vals = vals
        self.update()

    def paintEvent(self, _):
        if not self.vals:
            return
        p = QPainter(self); p.setRenderHint(QPainter.Antialiasing)
        n = len(self.vals); gap = 2 if n < 40 else 1
        bw = max(2.0, (self.width() - gap * (n - 1)) / n)
        h = self.height()
        for i, v in enumerate(self.vals):
            x = i * (bw + gap)
            p.setPen(Qt.NoPen)
            p.setBrush(ink(22)); p.drawRoundedRect(QRectF(x, 0, bw, h), 2, 2)
            bh = max(2.0, h * v / 100)
            c1, _ = level_colors(v / 100, 0.75, 0.92)
            p.setBrush(c1); p.drawRoundedRect(QRectF(x, h - bh, bw, bh), 2, 2)


class PillBar(QWidget):
    def __init__(self, color=None, parent=None):
        super().__init__(parent)
        self.frac, self.color = 0.0, color or MINT
        self.setFixedHeight(10)

    def set(self, frac):
        self.frac = max(0.0, min(1.0, frac)); self.update()

    def paintEvent(self, _):
        p = QPainter(self); p.setRenderHint(QPainter.Antialiasing); p.setPen(Qt.NoPen)
        r = QRectF(0, 0, self.width(), self.height())
        p.setBrush(ink(25)); p.drawRoundedRect(r, 5, 5)
        g = QLinearGradient(0, 0, self.width(), 0)
        g.setColorAt(0, self.color); g.setColorAt(1, PINK)
        p.setBrush(g); p.drawRoundedRect(QRectF(0, 0, max(10.0, r.width() * self.frac), r.height()), 5, 5)


def label(text="", size=12, color=None, bold=False) -> QLabel:
    color = color or TEXT
    l = QLabel(text)
    l.setStyleSheet(f"color:{color}; font-size:{size}px; font-weight:{'700' if bold else '500'}; background:transparent;")
    return l


class StatGrid(QWidget):
    """Two-column key/value list."""

    def __init__(self, keys, parent=None):
        super().__init__(parent)
        g = QGridLayout(self); g.setContentsMargins(0, 0, 0, 0)
        g.setHorizontalSpacing(10); g.setVerticalSpacing(3)
        self.vals = {}
        for i, k in enumerate(keys):
            g.addWidget(label(k, 12, MUTED), i, 0)
            v = label("--", 13, TEXT, True); v.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
            g.addWidget(v, i, 1)
            self.vals[k] = v

    def set(self, key, value):
        self.vals[key].setText(value)


class Card(QWidget):
    """Rounded translucent panel with a little title chip."""

    def __init__(self, title, jp, accent, show_jp=True, parent=None):
        super().__init__(parent)
        self.title, self.jp, self.accent = title, jp if show_jp else "", accent
        self.body = QVBoxLayout(self)
        self.body.setContentsMargins(16, 44, 16, 14)
        self.body.setSpacing(8)

    def paintEvent(self, _):
        p = QPainter(self); p.setRenderHint(QPainter.Antialiasing)
        r = QRectF(self.rect()).adjusted(1, 1, -1, -1)
        g = QLinearGradient(0, 0, 0, r.height())
        g.setColorAt(0, CARD_TOP); g.setColorAt(1, CARD_BOTTOM)
        border = QColor(self.accent); border.setAlpha(80)
        p.setPen(QPen(border, 1.2)); p.setBrush(g); p.drawRoundedRect(r, 18, 18)

        f = p.font(); f.setPixelSize(13); f.setBold(True); p.setFont(f)
        tw = QFontMetrics(f).horizontalAdvance(self.title) + 26
        chip = QRectF(14, 12, tw, 22)
        cc = QColor(self.accent); cc.setAlpha(55)
        p.setPen(Qt.NoPen); p.setBrush(cc); p.drawRoundedRect(chip, 11, 11)
        p.setPen(self.accent); p.drawText(chip, Qt.AlignCenter, self.title)
        if self.jp:
            f.setBold(False); f.setPixelSize(12); p.setFont(f)
            p.setPen(QColor(MUTED)); p.drawText(QRectF(chip.right() + 8, 12, 200, 22), Qt.AlignVCenter, self.jp)
        f.setPixelSize(15); p.setFont(f); p.setPen(self.accent)
        p.drawText(QRectF(r.right() - 34, 10, 24, 24), Qt.AlignCenter, "✿")


class Bubble(QLabel):
    """Speech bubble with a tail on top and a typewriter effect."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWordWrap(True)
        self.setContentsMargins(14, 20, 14, 12)
        self.setStyleSheet(f"color:{BUBBLE_TEXT}; font-size:13px; font-weight:600; background:transparent;")
        self.full, self.shown = "", 0
        self._t = QTimer(self, interval=22, timeout=self._type)

    def say(self, text: str):
        if text == self.full:
            return
        self.full, self.shown = text, 0
        self._fit()
        self._t.start()

    def _fit(self):
        self.ensurePolished()
        fm = QFontMetrics(self.font())
        w = max(60, self.width() - 30)
        h = fm.boundingRect(QRect(0, 0, w, 2000), Qt.TextWordWrap, self.full or " ").height()
        self.setMinimumHeight(h + 38)

    def resizeEvent(self, e):
        super().resizeEvent(e)
        self._fit()

    def _type(self):
        self.shown += 1
        self.setText(self.full[:self.shown])
        if self.shown >= len(self.full):
            self._t.stop()

    def paintEvent(self, e):
        p = QPainter(self); p.setRenderHint(QPainter.Antialiasing)
        r = QRectF(1, 10, self.width() - 2, self.height() - 11)
        path = QPainterPath(); path.addRoundedRect(r, 14, 14)
        tail = QPainterPath(); cx = self.width() / 2
        tail.moveTo(cx - 9, 11); tail.lineTo(cx, 0); tail.lineTo(cx + 9, 11); tail.closeSubpath()
        path = path.united(tail)
        p.setPen(QPen(PINK, 1.5)); p.setBrush(BUBBLE_BG); p.drawPath(path)
        p.end()
        super().paintEvent(e)


# Which image to use for each mood, in order of preference. Anything missing
# falls back to the main mascot image.
MOOD_FALLBACK = {
    "happy": ["happy"],
    "sleepy": ["sleepy"],
    "gaming": ["gaming", "excited", "happy"],
    "busy": ["busy"],
    "excited": ["excited", "happy"],
    "worried": ["worried"],
    "panic": ["panic", "worried"],
    "love": ["love", "happy"],
    "annoyed": ["annoyed"],
    "angry": ["angry", "annoyed"],
}
# Particle effect per mood, and seconds between spawns.
MOOD_EFFECT = {"happy": "twinkle", "sleepy": "zzz", "gaming": "notes", "busy": "sweat",
               "excited": "sparkle", "worried": "sweat", "panic": "sweat", "love": "hearts",
               "annoyed": "puff", "angry": "steam"}
EFFECT_INTERVAL = {"twinkle": 3.5, "zzz": 1.2, "notes": 0.6, "sweat": 1.6,
                   "sparkle": 0.3, "hearts": 0.45, "puff": 1.1, "steam": 0.3}
IMG_EXTS = (".gif", ".webp", ".png", ".jpg", ".jpeg")

# Dance routine: (move, length in beats). Every move returns to neutral on each
# beat, so they chain together without jumps.
DANCE = [("bounce", 4), ("sway", 4), ("hop", 4), ("spin", 2),
         ("bounce", 2), ("sway", 4), ("jump", 2), ("hop", 2)]
DANCE_BEATS = sum(n for _, n in DANCE)


class Mascot(QWidget):
    """The animated mascot.

    Code-driven animation: breathing, idle bob, head tilt, a hop when clicked,
    shaking on alerts, and particle effects per mood (Zzz, music notes, sweat
    drops, sparkles, hearts, a "!" when panicking).
    Optional per-mood images (PNG, or animated GIF/WebP) cross-fade on mood changes.
    """

    def __init__(self, image_path: str, folder: str = "", effects: bool = True,
                 dance_path: str = "", head_box=None, parent=None):
        super().__init__(parent)
        self.sources = {}
        if image_path and os.path.exists(image_path):
            src = self._load(image_path)
            if src is not None:
                self.sources["default"] = src
        if folder:
            folder = os.path.expanduser(folder)
            for mood in MOOD_FALLBACK:
                for ext in IMG_EXTS:
                    f = os.path.join(folder, mood + ext)
                    if os.path.exists(f):
                        src = self._load(f)
                        if src is not None:
                            self.sources[mood] = src
                            break
        self.effects = effects
        # Optional dance animation (GIF/WebP) played while dancing, instead of the code-driven moves.
        self.dance_src = None
        if dance_path and os.path.exists(dance_path):
            src = self._load(dance_path)
            if isinstance(src, QMovie):
                self.dance_src = src
        # Head area as fractions of the image [x0, y0, x1, y1]; None = guess from the shape.
        self.head_box = head_box
        self._gif_on = False
        self.mood = "happy"
        self.cur = self._resolve("happy")
        if isinstance(self.cur, QMovie):
            self.cur.start()
        self.prev_pix: QPixmap | None = None
        self.fade = 1.0
        self.phase = 0.0
        self.hop = 0.0
        self.hop_v = 0.0
        self.shake_until = 0.0
        self.particles: list[dict] = []
        self.spawn_acc = 0.0
        self._rect = QRectF(0, 0, 100, 100)
        self.dancing = False
        self.beat = 0.0
        self.bpm = 112.0
        self._dy = 0.0
        self.setMinimumHeight(260)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
        self.setCursor(Qt.PointingHandCursor)
        self.on_click = None

    # ---------------------------------------------------------- images
    def _load(self, path):
        if path.lower().endswith((".gif", ".webp")):
            mv = QMovie(path)
            if mv.isValid() and mv.frameCount() != 1:   # 0 = unknown length, still animated
                mv.setCacheMode(QMovie.CacheAll)
                mv.frameChanged.connect(lambda _f: self.update())
                return mv
        pm = QPixmap(path)
        return None if pm.isNull() else pm

    def _resolve(self, mood):
        for name in MOOD_FALLBACK.get(mood, [mood]):
            if name in self.sources:
                return self.sources[name]
        for name in ("default", "happy"):
            if name in self.sources:
                return self.sources[name]
        return None

    @staticmethod
    def _pix(src) -> QPixmap:
        if isinstance(src, QMovie):
            return src.currentPixmap()
        return src if src is not None else QPixmap()

    def _fit(self, pix: QPixmap) -> QRectF:
        w, h = self.width(), self.height()
        if pix.isNull():
            return QRectF(w / 2 - 70, h / 2 - 70, 140, 140)
        tall = pix.height() / pix.width() > 1.2          # full-body image
        grounded = tall or self.head_box is not None     # stands on the floor
        s = min(w / pix.width(), h / pix.height()) * (0.82 if tall else 0.97 if grounded else 0.94)
        tw, th = pix.width() * s, pix.height() * s
        top = h - th - h * 0.03 if grounded else (h - th) / 2 + h * 0.03
        return QRectF((w - tw) / 2, top, tw, th)

    def _grounded(self, r: QRectF) -> bool:
        return self.head_box is not None or r.height() / max(r.width(), 1) > 1.2

    def _head(self, r: QRectF) -> QRectF:
        """Area around the head/shoulders, where particle effects come from."""
        if self.head_box:
            x0, y0, x1, y1 = self.head_box
            return QRectF(r.left() + r.width() * x0, r.top() + r.height() * y0,
                          r.width() * (x1 - x0), r.height() * (y1 - y0))
        if r.height() / max(r.width(), 1) > 1.2:
            return QRectF(r.left(), r.top(), r.width(), r.height() * 0.52)
        return r

    def _playing_gif(self) -> bool:
        return self.dancing and self.dance_src is not None and self.mood not in ("panic", "sleepy")

    def set_dancing(self, on: bool, bpm: float = 112.0):
        was = self._gif_on
        self.dancing = on
        self.bpm = bpm
        now = self._playing_gif()
        if self.dance_src is None:
            return
        self.dance_src.setSpeed(int(max(80, min(160, 100 * bpm / 112))))   # busier PC = faster
        if now != was:
            # cross-fade between the still pose and the dance
            self.prev_pix = self._pix(self.dance_src if was else self.cur)
            self.fade = 0.0
            self._gif_on = now
            if now:
                self.dance_src.start()
            else:
                self.dance_src.stop()

    def _dance(self):
        """Current dance pose: (dx, dy, rotation, scale_x, scale_y)."""
        pos = self.beat % DANCE_BEATS
        for move, n in DANCE:
            if pos < n:
                break
            pos -= n
        s = math.sin(math.pi * pos)      # changes sign every beat, 0 on the beat
        a = abs(s)
        if move == "bounce":
            return 0.0, -a * 12, 0.0, 1 - 0.02 * a, 1 + 0.04 * a
        if move == "sway":
            return 10 * s, -a * 4, 7 * s, 1.0, 1.0
        if move == "hop":
            return 16 * s, -a * 16, -5 * s, 1.0, 1 + 0.03 * a
        if move == "spin":                # full turn over 2 beats, with a small hop
            c = math.cos(math.pi * pos)    # flip to her mirror side and back; never paper-thin
            return 0.0, -abs(math.sin(math.pi * pos / 2)) * 14, 0.0, math.copysign(0.3 + 0.7 * abs(c), c), 1.0
        k = math.sin(math.pi * pos / n)   # "jump": one big jump across the move
        return 0.0, -k * 32, 0.0, 1 - 0.03 * k, 1 + 0.06 * k

    # ---------------------------------------------------------- control
    def set_mood(self, mood: str):
        if mood == self.mood:
            return
        self.mood = mood
        new = self._resolve(mood)
        if new is not self.cur:
            self.prev_pix = self._pix(self.cur)
            self.fade = 0.0
            if isinstance(self.cur, QMovie):
                self.cur.stop()
            self.cur = new
            if isinstance(self.cur, QMovie):
                self.cur.start()
        self.spawn_acc = 99.0   # start the new effect right away

    def shake(self, seconds=1.2):
        self.shake_until = time.monotonic() + seconds

    def poke(self, hearts=True):
        if not hearts:
            return
        if self.hop == 0:
            self.hop_v = -260.0
        if self.effects:
            for _ in range(7):
                self._spawn("hearts")

    def mousePressEvent(self, e):
        if e.button() == Qt.LeftButton and self.on_click:
            self.on_click()
        super().mousePressEvent(e)

    # ---------------------------------------------------------- animation
    def tick(self, dt):
        dt = min(dt, 0.1)
        self.phase += dt
        if self.dancing:
            self.beat += dt * self.bpm / 60
        if self.hop < 0 or self.hop_v != 0:          # little jump with gravity
            self.hop_v += 1500 * dt
            self.hop += self.hop_v * dt
            if self.hop >= 0:
                self.hop, self.hop_v = 0.0, 0.0
        if self.fade < 1:
            self.fade = min(1.0, self.fade + dt / 0.45)
            if self.fade >= 1:
                self.prev_pix = None
        alive = []
        for pt in self.particles:
            pt["age"] += dt
            if pt["age"] < pt["life"]:
                pt["vy"] += pt.get("g", 0) * dt
                pt["x"] += pt["vx"] * dt
                pt["y"] += pt["vy"] * dt
                alive.append(pt)
        self.particles = alive
        eff = MOOD_EFFECT.get(self.mood)
        if self.dancing and self.mood in ("happy", "gaming", "excited", "busy"):
            eff = "notes"
        if self.effects and eff:
            self.spawn_acc += dt
            interval = EFFECT_INTERVAL[eff] * (0.45 if self.mood == "panic" else 1)
            if self.spawn_acc >= interval:
                self.spawn_acc = 0.0
                self._spawn(eff)
        self.update()

    def _spawn(self, kind):
        r = self._head(self._rect)
        U = random.uniform
        if kind == "zzz":
            pt = dict(x=r.left() + r.width() * 0.74, y=r.top() + r.height() * 0.2, vx=16, vy=-24, life=2.4)
        elif kind == "notes":
            side = random.choice((0.1, 0.9))
            pt = dict(x=r.left() + r.width() * side, y=r.top() + r.height() * 0.45,
                      vx=-12 if side < 0.5 else 12, vy=-38, life=2.0,
                      glyph=random.choice("♪♫"), c=random.choice((MINT, PINK, SKY)))
        elif kind in ("sparkle", "twinkle"):
            pt = dict(x=r.left() + r.width() * U(0.08, 0.92), y=r.top() + r.height() * U(0.03, 0.6),
                      vx=0, vy=-6, life=U(0.7, 1.1), size=U(5, 9))
        elif kind == "sweat":
            pt = dict(x=r.left() + r.width() * U(0.66, 0.74), y=r.top() + r.height() * 0.3,
                      vx=6, vy=8, g=70, life=1.4)
        elif kind in ("puff", "steam"):       # angry steam puffs from both sides of her head
            side = random.choice((-1, 1))
            pt = dict(x=r.center().x() + side * r.width() * 0.42, y=r.top() + r.height() * 0.35,
                      vx=side * U(20, 40), vy=U(-45, -30), life=U(0.8, 1.2), size=U(5, 8), k2="steam")
        elif kind == "hearts":
            pt = dict(x=r.center().x() + r.width() * U(-0.18, 0.18), y=r.top() + r.height() * 0.42,
                      vx=U(-28, 28), vy=U(-75, -45), life=U(1.4, 2.0), size=U(14, 20))
        else:
            return
        pt.update(k=pt.pop("k2", kind), age=0.0)
        self.particles.append(pt)
        if len(self.particles) > 60:
            self.particles = self.particles[-60:]

    # ---------------------------------------------------------- painting
    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing); p.setRenderHint(QPainter.SmoothPixmapTransform)
        w, h = self.width(), self.height()
        t = self.phase

        halo = QRadialGradient(QPointF(w / 2, h * 0.5), min(w, h) * 0.55)
        c = QColor(HOT if self.mood in ("panic", "angry") else PINK)
        c.setAlpha(int(60 + 25 * math.sin(t * 2))); halo.setColorAt(0, c); halo.setColorAt(1, QColor(0, 0, 0, 0))
        p.setPen(Qt.NoPen); p.setBrush(halo); p.drawEllipse(QPointF(w / 2, h * 0.5), w * 0.55, h * 0.55)

        gif = self._gif_on
        pix = self._pix(self.dance_src if gif else self.cur)
        r = self._fit(pix)
        self._rect = r

        # body motion
        dx = 0.0
        if gif:                                   # the animation already has all the motion
            dy, tilt, sx, sy = 0.0, 0.0, 1.0, 1.0
        elif self.dancing and self.mood not in ("panic", "sleepy"):
            dx, dy, tilt, sx, sy = self._dance()
        else:
            if self.mood == "annoyed":          # fuming: stiff, leaning away, trembling
                dy, tilt, breathe = 0.0, -4 + math.sin(t * 25) * 0.8, math.sin(t * 4.0)
            elif self.mood == "angry":          # turned her back on you, huffing
                dy, tilt, breathe = math.sin(t * 3) * 1.5, 3.0, math.sin(t * 6.0)
            elif self.mood == "sleepy":
                dy, tilt, breathe = math.sin(t * 1.0) * 3, 3.0 * math.sin(t * 0.5), math.sin(t * 1.0)
            elif self.mood in ("gaming", "excited", "love"):
                dy, tilt, breathe = -abs(math.sin(t * 4.0)) * 5, 2.0 * math.sin(t * 2.0), math.sin(t * 2.0)
            else:
                dy, tilt, breathe = math.sin(t * 2.2) * 4, 1.2 * math.sin(t * 0.7), math.sin(t * 1.6)
            sy, sx = 1 + 0.013 * breathe, 1 - 0.005 * breathe
            if self.mood == "angry":
                sx = -sx                        # mirror = turned away
        dy += self.hop
        if time.monotonic() < self.shake_until:
            dx += random.uniform(-3, 3)

        # floor shadow for full-body images: shrinks while she's in the air
        if not pix.isNull() and self._grounded(r):
            lift = min(1.0, max(0.0, -dy) / 40)
            sw = r.width() * 0.42 * (1 - 0.35 * lift)
            p.setPen(Qt.NoPen); sc = QColor(SHADOW); sc.setAlpha(int(110 * SHADOW_GAIN * (1 - 0.5 * lift))); p.setBrush(sc)
            p.drawEllipse(QPointF(r.center().x() + dx * 0.5, r.bottom() - 2), sw / 2, 6)

        p.save()
        p.translate(r.center().x() + dx, r.bottom() + dy)   # anchor at the bottom centre
        p.rotate(tilt); p.scale(sx, sy)
        if pix.isNull():
            p.setBrush(QColor(PINK)); p.drawEllipse(QPointF(0, -r.height() / 2), 60, 60)
            f = p.font(); f.setPixelSize(30); f.setBold(True); p.setFont(f); p.setPen(QColor("#3a2350"))
            p.drawText(QRectF(-r.width() / 2, -r.height(), r.width(), r.height()), Qt.AlignCenter, "^_^")
        else:
            if self.prev_pix is not None and not self.prev_pix.isNull():
                pr = self._fit(self.prev_pix)
                p.setOpacity(1 - self.fade)
                p.drawPixmap(QRectF(pr.left() - r.center().x(), pr.top() - r.bottom(), pr.width(), pr.height()),
                             self.prev_pix, QRectF(self.prev_pix.rect()))
                p.setOpacity(self.fade)
            p.drawPixmap(QRectF(-r.width() / 2, -r.height(), r.width(), r.height()), pix, QRectF(pix.rect()))
        p.restore()
        p.setOpacity(1.0)

        if self.effects:
            self._paint_particles(p)
            if self.mood == "panic":
                self._paint_alert(p, self._head(r), t)
            elif self.mood in ("annoyed", "angry"):
                hb = self._head(r)
                big = 1.4 if self.mood == "angry" else 1.0
                pulse = 1 + 0.18 * abs(math.sin(t * (9 if big > 1 else 5)))
                side = 0.15 if self.mood == "angry" else 0.85   # follows her when she turns away
                self._paint_vein(p, hb.left() + hb.width() * side, hb.top() + hb.height() * 0.16, 11 * big * pulse)

    def _paint_particles(self, p: QPainter):
        f = QFont(p.font())
        for pt in self.particles:
            k, life, age = pt["k"], pt["life"], pt["age"]
            a = min(1.0, age / 0.15) * (1 - age / life)
            p.setOpacity(max(0.0, a))
            if k == "zzz":
                f.setPixelSize(int(12 + 12 * age / life)); f.setBold(True); p.setFont(f)
                p.setPen(LAVENDER); p.drawText(QPointF(pt["x"] + math.sin(age * 3) * 4, pt["y"]), "Z")
            elif k == "notes":
                f.setPixelSize(20); f.setBold(True); p.setFont(f)
                p.setPen(pt["c"]); p.drawText(QPointF(pt["x"] + math.sin(age * 5) * 6, pt["y"]), pt["glyph"])
            elif k == "hearts":
                f.setPixelSize(int(pt["size"] + 6 * age / life)); f.setBold(False); p.setFont(f)
                p.setPen(PINK); p.drawText(QPointF(pt["x"], pt["y"]), "♥")
            elif k in ("sparkle", "twinkle"):
                s = pt["size"] * math.sin(math.pi * age / life)
                self._star(p, pt["x"], pt["y"], s, SPARKLE)
            elif k == "sweat":
                self._drop(p, pt["x"], pt["y"], 7)
            elif k == "steam":
                rad = pt["size"] * (1 + 1.5 * age / life)
                p.setPen(Qt.NoPen); p.setBrush(QColor(175, 160, 172, 150))
                p.drawEllipse(QPointF(pt["x"], pt["y"]), rad, rad * 0.8)
        p.setOpacity(1.0)

    @staticmethod
    def _star(p, x, y, s, col):
        path = QPainterPath(QPointF(x, y - s))
        for ex, ey in ((x + s, y), (x, y + s), (x - s, y), (x, y - s)):
            path.quadTo(QPointF(x, y), QPointF(ex, ey))
        p.setPen(Qt.NoPen); p.setBrush(col); p.drawPath(path)

    @staticmethod
    def _drop(p, x, y, s):
        path = QPainterPath(QPointF(x, y - s * 1.6))
        path.cubicTo(QPointF(x + s * 0.4, y - s * 0.6), QPointF(x + s, y), QPointF(x, y + s))
        path.cubicTo(QPointF(x - s, y), QPointF(x - s * 0.4, y - s * 0.6), QPointF(x, y - s * 1.6))
        p.setPen(QPen(DROP_EDGE, 1)); p.setBrush(QColor(150, 215, 255, 230)); p.drawPath(path)
        p.setPen(Qt.NoPen); p.setBrush(QColor(255, 255, 255, 220))
        p.drawEllipse(QPointF(x - s * 0.3, y - s * 0.1), s * 0.2, s * 0.3)

    @staticmethod
    def _paint_vein(p, x, y, s):
        """The classic anime anger mark: four curved strokes around a centre point."""
        pen = QPen(HOT, max(2.0, s * 0.22)); pen.setCapStyle(Qt.RoundCap)
        halo = QPen(QColor(255, 255, 255, 230), pen.widthF() + 3); halo.setCapStyle(Qt.RoundCap)
        rad = s * 0.5
        for theta in (45, 135, 225, 315):       # one stroke per corner, bowing toward the centre
            cx = x + math.cos(math.radians(theta)) * s * 0.62
            cy = y - math.sin(math.radians(theta)) * s * 0.62
            box = QRectF(cx - rad, cy - rad, rad * 2, rad * 2)
            start = int(((theta + 180 - 45) % 360) * 16)
            for pn in (halo, pen):
                p.setPen(pn); p.drawArc(box, start, 90 * 16)

    @staticmethod
    def _paint_alert(p, r, t):
        size = 34 * (1 + 0.15 * math.sin(t * 10))
        f = QFont(p.font()); f.setPixelSize(int(size)); f.setBold(True)
        path = QPainterPath()
        path.addText(QPointF(r.right() - r.width() * 0.16, r.top() + r.height() * 0.2), f, "!")
        p.setPen(QPen(QColor("white"), 4)); p.setBrush(Qt.NoBrush); p.drawPath(path)
        p.setPen(Qt.NoPen); p.setBrush(HOT); p.drawPath(path)


class PetalLayer(QWidget):
    """Background gradient with slowly falling sakura petals."""

    def __init__(self, petals=True, parent=None):
        super().__init__(parent)
        self.enabled = petals
        self.petals = [self._new(random.random()) for _ in range(18)] if petals else []

    def _new(self, y=None):
        return {"x": random.random(), "y": -0.05 if y is None else y, "s": random.uniform(5, 10),
                "vy": random.uniform(0.012, 0.03), "sway": random.uniform(0, 6.28),
                "rot": random.uniform(0, 360), "vr": random.uniform(-40, 40), "a": random.randint(60, 140)}

    def tick(self, dt):
        if not self.enabled:
            return
        for i, pt in enumerate(self.petals):
            pt["y"] += pt["vy"] * dt
            pt["sway"] += dt
            pt["rot"] += pt["vr"] * dt
            if pt["y"] > 1.05:
                self.petals[i] = self._new()
        self.update()

    def paintEvent(self, _):
        p = QPainter(self); p.setRenderHint(QPainter.Antialiasing)
        w, h = self.width(), self.height()
        g = QLinearGradient(0, 0, w * 0.3, h)
        g.setColorAt(0, BG_TOP); g.setColorAt(1, BG_BOTTOM)
        p.fillRect(self.rect(), g)
        # faint stars
        rnd = random.Random(7)
        p.setPen(Qt.NoPen)
        for _ in range(40):
            dc = QColor(DOTS); dc.setAlpha(rnd.randint(20, 70)); p.setBrush(dc)
            rad = 1.1 if INK_GAIN == 1.0 else rnd.uniform(2, 4)    # stars at night, polka dots by day
            p.drawEllipse(QPointF(rnd.random() * w, rnd.random() * h), rad, rad)
        for pt in self.petals:
            x = pt["x"] * w + math.sin(pt["sway"]) * 18
            y = pt["y"] * h
            p.save(); p.translate(x, y); p.rotate(pt["rot"])
            c = QColor(PETAL); c.setAlpha(pt["a"]); p.setBrush(c)
            s = pt["s"]
            path = QPainterPath(QPointF(0, -s))
            path.cubicTo(QPointF(s, -s * 0.6), QPointF(s * 0.7, s * 0.7), QPointF(0, s))
            path.cubicTo(QPointF(-s * 0.7, s * 0.7), QPointF(-s, -s * 0.6), QPointF(0, -s))
            p.drawPath(path); p.restore()


# ================================================================ cards
class CpuCard(Card):
    def __init__(self, show_jp):
        super().__init__("CPU", "プロセッサー", PINK, show_jp)
        top = QHBoxLayout(); self.body.addLayout(top)
        self.ring = RingGauge(); top.addWidget(self.ring)
        right = QVBoxLayout(); top.addLayout(right)
        self.name = label("", 12, MUTED); self.name.setWordWrap(True); right.addWidget(self.name)
        self.stats = StatGrid(["Temp", "Clock", "Load avg", "Threads"]); right.addWidget(self.stats)
        right.addStretch()
        self.cores = CoreBars(); self.body.addWidget(self.cores)
        self.spark = Sparkline([PINK], fixed_max=100); self.body.addWidget(self.spark)

    def update_from(self, c: S.CpuInfo, cfg):
        self.name.setText(c.name)
        hot = c.temp_c is not None and c.temp_c >= cfg["temp_warn_c"]
        cols = (HOT, PEACH) if hot else level_colors(c.usage / 100)
        self.ring.set(c.usage / 100, f"{c.usage:.0f}%", "usage", cols)
        self.stats.set("Temp", f"{c.temp_c:.0f}°C" if c.temp_c is not None else "--")
        self.stats.set("Clock", f"{c.freq_mhz / 1000:.2f} GHz" if c.freq_mhz else "--")
        self.stats.set("Load avg", " ".join(f"{x:.2f}" for x in c.load_avg))
        self.stats.set("Threads", str(len(c.per_core)))
        self.cores.set(c.per_core)
        self.spark.push(c.usage)


class GpuCard(Card):
    def __init__(self, show_jp):
        super().__init__("GPU", "グラフィック", LAVENDER, show_jp)
        top = QHBoxLayout(); self.body.addLayout(top)
        self.ring = RingGauge(); top.addWidget(self.ring)
        right = QVBoxLayout(); top.addLayout(right)
        self.name = label("", 12, MUTED); self.name.setWordWrap(True); right.addWidget(self.name)
        self.stats = StatGrid(["Temp", "VRAM", "Power"]); right.addWidget(self.stats)
        self.vram = PillBar(LAVENDER); right.addWidget(self.vram)
        right.addStretch()
        self.spark = Sparkline([LAVENDER], fixed_max=100); self.body.addWidget(self.spark)

    def update_from(self, g: S.GpuInfo, cfg):
        self.name.setText(f"{g.name}")
        hot = g.temp_c is not None and g.temp_c >= cfg["temp_warn_c"]
        u = g.usage
        cols = (HOT, PEACH) if hot else level_colors((u or 0) / 100)
        self.ring.set((u or 0) / 100, f"{u:.0f}%" if u is not None else "--", "usage", cols)
        self.stats.set("Temp", f"{g.temp_c:.0f}°C" if g.temp_c is not None else "--")
        if g.vram_used_mb is not None and g.vram_total_mb:
            self.stats.set("VRAM", f"{g.vram_used_mb / 1024:.1f} / {g.vram_total_mb / 1024:.1f} GB")
            self.vram.set(g.vram_used_mb / g.vram_total_mb)
        else:
            self.stats.set("VRAM", "--")
        self.stats.set("Power", f"{g.power_w:.0f} W" if g.power_w is not None else "--")
        self.spark.push(u or 0)


class DriveCard(Card):
    def __init__(self, title, jp, accent, show_jp):
        super().__init__(title, jp, accent, show_jp)
        self.accent_c = accent
        top = QHBoxLayout(); self.body.addLayout(top)
        self.ring = RingGauge(112, 11); top.addWidget(self.ring)
        right = QVBoxLayout(); top.addLayout(right)
        self.stats = StatGrid(["Mount", "Device", "Used", "Read", "Write"]); right.addWidget(self.stats)
        right.addStretch()
        self.spark = Sparkline([SKY, PEACH], floor=64 * 1024); self.body.addWidget(self.spark)
        legend = QHBoxLayout(); self.body.addLayout(legend)
        legend.addWidget(label("● read", 11, SKY.name())); legend.addWidget(label("● write", 11, PEACH.name()))
        legend.addStretch()

    def update_from(self, d: S.DriveInfo, cfg):
        if not d.present:
            self.ring.set(0, "--", "not found")
            self.stats.set("Mount", d.mount)
            for k in ("Device", "Used", "Read", "Write"):
                self.stats.set(k, "--")
            self.spark.push(0, 0)
            return
        self.ring.set(d.percent / 100, f"{d.percent:.0f}%", "full", level_colors(d.percent / 100, 0.8, 0.92))
        mount = d.mount if len(d.mount) <= 18 else "…" + d.mount[-17:]
        self.stats.set("Mount", mount)
        self.stats.set("Device", f"{d.device} · {d.fstype}")
        self.stats.set("Used", f"{d.used_gb:.0f} / {d.total_gb:.0f} GB")
        self.stats.set("Read", S.fmt_rate(d.read_bps))
        self.stats.set("Write", S.fmt_rate(d.write_bps))
        self.spark.push(d.read_bps, d.write_bps)


class NetCard(Card):
    def __init__(self, show_jp):
        super().__init__("Network", "ネットワーク", MINT, show_jp)
        row = QHBoxLayout(); self.body.addLayout(row)
        left = QVBoxLayout(); row.addLayout(left)
        self.down = label("↓ --", 22, MINT.name(), True); left.addWidget(self.down)
        self.up = label("↑ --", 22, PINK.name(), True); left.addWidget(self.up)
        self.stats = StatGrid(["Interface", "IP", "Session ↓", "Session ↑"]); left.addWidget(self.stats)
        left.addStretch()
        self.spark = Sparkline([MINT, PINK], length=90, floor=32 * 1024)
        self.spark.setMinimumWidth(170)
        row.addWidget(self.spark, 1)
        self.base = None

    def update_from(self, n: S.NetInfo, cfg):
        if self.base is None or self.base[0] != n.iface:
            self.base = (n.iface, n.total_down, n.total_up)
        self.down.setText(f"↓ {S.fmt_rate(n.down_bps)}")
        self.up.setText(f"↑ {S.fmt_rate(n.up_bps)}")
        self.stats.set("Interface", n.iface)
        self.stats.set("IP", n.ip or "--")
        self.stats.set("Session ↓", S.fmt_bytes(n.total_down - self.base[1]))
        self.stats.set("Session ↑", S.fmt_bytes(n.total_up - self.base[2]))
        self.spark.push(n.down_bps, n.up_bps)


class MemCard(Card):
    def __init__(self, show_jp):
        super().__init__("Memory", "メモリー", BERRY, show_jp)
        top = QHBoxLayout(); self.body.addLayout(top)
        self.ring = RingGauge(112, 11); top.addWidget(self.ring)
        right = QVBoxLayout(); top.addLayout(right)
        self.stats = StatGrid(["Used", "Available", "Cached", "Swap", "Top app"]); right.addWidget(self.stats)
        self.swap = PillBar(BERRY); right.addWidget(self.swap)
        right.addStretch()
        self.spark = Sparkline([BERRY, PEACH], fixed_max=100); self.body.addWidget(self.spark)
        legend = QHBoxLayout(); self.body.addLayout(legend)
        legend.addWidget(label("● RAM", 11, BERRY.name())); legend.addWidget(label("● swap", 11, PEACH.name()))
        legend.addStretch()

    def update_from(self, m: S.MemInfo, cfg):
        gb = lambda b: f"{b / 2**30:.1f}"
        self.ring.set(m.percent / 100, f"{m.percent:.0f}%", "in use", level_colors(m.percent / 100, 0.8, 0.92))
        self.stats.set("Used", f"{gb(m.used)} / {gb(m.total)} GB")
        self.stats.set("Available", f"{gb(m.available)} GB")
        self.stats.set("Cached", f"{gb(m.cached)} GB")
        if m.swap_total:
            kind = " · zram" if m.swap_kind == "zram" else ""
            self.stats.set("Swap", f"{gb(m.swap_used)} / {gb(m.swap_total)} GB{kind}")
        else:
            self.stats.set("Swap", "off")
        self.swap.set(m.swap_percent / 100)
        if m.top_name:
            name = m.top_name if len(m.top_name) <= 12 else m.top_name[:11] + "…"
            self.stats.set("Top app", f"{name} · {gb(m.top_bytes)} GB")
        self.spark.push(m.percent, m.swap_percent)


class MascotCard(Card):
    def __init__(self, cfg, show_jp):
        super().__init__(cfg["mascot_name"], "システムモニター", PINK, show_jp)
        assets = APP_DIR / "assets"
        if cfg["mascot_image"]:                   # your own picture
            img = os.path.expanduser(cfg["mascot_image"])
            dance = os.path.expanduser(cfg["mascot_dance"]) if cfg["mascot_dance"] else ""
            head = cfg["mascot_head_box"]
        else:                                     # bundled dancing chibi
            img = str(assets / "still.png")
            webp_ok = b"webp" in [bytes(f) for f in QImageReader.supportedImageFormats()]
            dance = os.path.expanduser(cfg["mascot_dance"]) if cfg["mascot_dance"] else \
                str(assets / ("dance.webp" if webp_ok else "dance.gif"))
            head = cfg["mascot_head_box"] or [0.25, 0.0, 0.75, 0.42]
        self.mascot = Mascot(img, cfg["mascot_folder"], cfg["mascot_effects"], dance, head)
        self.body.addWidget(self.mascot, 3)
        self.bubble = Bubble(); self.body.addWidget(self.bubble)
        self.info = StatGrid(["Host", "Kernel", "Uptime"]); self.body.addWidget(self.info)
        self.info.set("Host", socket.gethostname())
        k = platform.release()
        self.info.set("Kernel", k if len(k) <= 22 else k[:21] + "…")


# ================================================================ moods
DIALOG_PATH = CONFIG_PATH.parent / "dialog.json"

# Everything the mascot says. Copied to ~/.config/kawaii-monitor/dialog.json on
# first run; edit that file to change or add lines. Each category is a list, and
# she picks one line at random.
DEFAULT_DIALOG = {
    "greeting": ["Hi there! I'm {name}. I'll watch your system for you~ ♡"],
    "idle": [
        "All calm~ Everything is running smoothly ✿",
        "Your system feels nice and cozy today!",
        "I'm keeping an eye on things, don't worry~",
        "Click me if you need a little encouragement!",
        "Uptime {uptime}! We make a great team (^_~)☆",
        "CPU's at {cpu}%. Plenty of room to play!",
    ],
    "sleepy": ["Zzz... it's so quiet... wake me if anything happens~"],
    "click": [
        "Hehe, that tickles!",
        "You're doing great today! ♡",
        "Remember to drink some water~",
        "Have you stretched lately? Your back will thank you!",
        "Ganbatte! You've got this!",
        "Did you update today? `sudo pacman -Syu` ✿",
    ],
    "annoyed_first": ["Hey... that's enough poking."],
    "annoyed": [
        "Mou~ I'm trying to dance here!",
        "Stop it! That's not funny! (>_<)",
        "Seriously? Again?!",
        "One more poke and I'm not talking to you!",
    ],
    "angry_first": ["That's IT! Hmph! I'm not talking to you anymore!"],
    "sulking": ["...", "Hmph.", "*ignoring you*", "I said I'm not talking to you!", "...go poke your own CPU."],
    "calming_down": ["...I'm still a little mad at you, you know."],
    "forgive": ["...Fine. I forgive you. Just be gentle, okay? ♡"],
    "cpu_hot": ["Kyaa! The CPU is at {cpu_temp}°C! Please check your cooling!"],
    "gpu_hot": ["The GPU is burning up at {gpu_temp}°C! (>_<)"],
    "drive_full": ["{drive} is {percent}% full! Let's clean up some space..."],
    "memory_full": ["Memory is at {mem}%... I'm running out of room to think!"],
    "swapping": ["Memory's so full I'm spilling into swap ({swap}%)... things might get slow~",
                 "{top_app} is eating a lot of memory... could you close something?"],
    "cpu_warm": ["It's getting warm in here... CPU at {cpu_temp}°C"],
    "gaming": ["GPU at {gpu}%! Are we gaming? Can I watch? ♪"],
    "cpu_busy": ["Working sooo hard! CPU at {cpu}%~"],
    "downloading": ["Wheee! Downloading at {speed}!"],
    "uploading": ["Sending stuff out at {speed}~"],
    "disk_writing": ["Writing to {drive} at {speed}! Busy busy~"],
}

DIALOG_HELP = (
    "Edit the lines below. Each category is a list; she picks one at random. "
    "Placeholders: {name} {cpu} {cpu_temp} {gpu} {gpu_temp} {mem} {swap} {top_app} {uptime} {time} {host}; "
    "drive/network lines also get {drive} {percent} {speed}. "
    "Delete a category to use the built-in lines. Right-click the app > Reload dialogue to apply."
)

DIALOG = dict(DEFAULT_DIALOG)


def load_dialog() -> dict:
    """Read dialog.json (creating it on first run). Bad or missing categories use the defaults."""
    d = dict(DEFAULT_DIALOG)
    try:
        user = json.loads(DIALOG_PATH.read_text())
    except FileNotFoundError:
        DIALOG_PATH.parent.mkdir(parents=True, exist_ok=True)
        DIALOG_PATH.write_text(json.dumps({"_help": DIALOG_HELP, **DEFAULT_DIALOG}, indent=2, ensure_ascii=False))
        return d
    except (OSError, json.JSONDecodeError) as e:
        print(f"kawaii-monitor: couldn't read {DIALOG_PATH}: {e} (using built-in lines)", file=sys.stderr)
        return d
    for k, v in user.items():
        if k.startswith("_"):
            continue
        if isinstance(v, str):
            v = [v]
        if isinstance(v, list) and any(isinstance(x, str) and x.strip() for x in v):
            d[k] = [x for x in v if isinstance(x, str) and x.strip()]
    return d


class _Vars(dict):
    def __missing__(self, key):          # unknown {placeholder} is left as typed
        return "{" + key + "}"


def line(category: str, exclude: str = "", **values) -> str:
    """Pick a random line from a category and fill in its placeholders."""
    options = DIALOG.get(category) or DEFAULT_DIALOG.get(category) or ["..."]
    pool = [l for l in options if l != exclude] or options
    text = random.choice(pool)
    v = _Vars(DIALOG_VARS)
    v.update({k: str(x) for k, x in values.items()})
    try:
        return text.format_map(v)
    except (ValueError, IndexError, AttributeError, KeyError):
        return text                       # a stray brace or format spec: show the line as written


# Live values available to every line, refreshed each update.
DIALOG_VARS: dict = {"name": "Mimi", "cpu": "--", "cpu_temp": "--", "gpu": "--", "gpu_temp": "--",
                     "mem": "--", "swap": "--", "top_app": "--", "uptime": "--", "time": "--", "host": socket.gethostname()}


def mascot_mood(key: str) -> str:
    """Map a pick_mood() situation key to a mascot animation mood."""
    if key in ("cpuhot", "gpuhot", "mem") or key.startswith("full"):
        return "panic"
    if key in ("cpuwarm", "swap"):
        return "worried"
    if key == "gpubusy":
        return "gaming"
    if key == "cpubusy" or key.startswith("wMain") or key.startswith("wSecondary"):
        return "busy"
    if key in ("dl", "ul"):
        return "excited"
    return "happy"


def pick_mood(cpu, gpu, d1, d2, net, mem, cfg, state, swap=0.0):
    """Return (key, message, alarmed). The highest-priority situation wins.
    The key decides when the bubble changes; a new random line is picked only then."""
    hot = cfg["temp_hot_c"]
    warn = cfg["temp_warn_c"]

    def say(key, category, alarmed=False, **vals):
        if state.get("key") != key:       # keep the same line while the situation lasts
            state["key"], state["msg"] = key, line(category, **vals)
        return key, state["msg"], alarmed

    if cpu.temp_c and cpu.temp_c >= hot:
        return say("cpuhot", "cpu_hot", True)
    if gpu.temp_c and gpu.temp_c >= hot:
        return say("gpuhot", "gpu_hot", True)
    for d in (d1, d2):
        if d.present and d.percent >= 95:
            return say(f"full{d.label}", "drive_full", True, drive=d.label, percent=f"{d.percent:.0f}")
    if mem >= 92:
        return say("mem", "memory_full", True)
    if mem >= 80 and swap >= 50:
        return say("swap", "swapping")
    if cpu.temp_c and cpu.temp_c >= warn:
        return say("cpuwarm", "cpu_warm")
    if gpu.usage and gpu.usage >= 90:
        return say("gpubusy", "gaming")
    if cpu.usage >= 85:
        return say("cpubusy", "cpu_busy")
    if net.down_bps >= 10 * 2**20:
        return say("dl", "downloading", speed=S.fmt_rate(net.down_bps))
    if net.up_bps >= 5 * 2**20:
        return say("ul", "uploading", speed=S.fmt_rate(net.up_bps))
    for d in (d1, d2):
        if d.present and d.write_bps >= 100 * 2**20:
            return say(f"w{d.label}", "disk_writing", drive=d.label, speed=S.fmt_rate(d.write_bps))
    slot = int(time.time() // 12)         # idle: a new line every ~12 s
    return say(f"idle{slot}", "idle")


# ================================================================ window
class MainWindow(QWidget):
    def __init__(self, cfg):
        super().__init__()
        self.cfg = cfg
        self.setWindowTitle("Kawaii Monitor ✿")
        self.resize(1200, 820)
        self.setMinimumSize(1000, 720)
        icon = APP_DIR / "assets" / "icon.png"
        if icon.exists():
            self.setWindowIcon(QIcon(str(icon)))
        if cfg["always_on_top"]:
            self.setWindowFlag(Qt.WindowStaysOnTopHint, True)

        self.bg = PetalLayer(cfg["petals"], self)
        jp = has_japanese_font()

        grid = QGridLayout(self)
        grid.setContentsMargins(16, 16, 16, 16); grid.setSpacing(14)
        self.mascot_card = MascotCard(cfg, jp)
        self.mascot_card.setFixedWidth(300)
        self.cpu_card = CpuCard(jp)
        self.gpu_card = GpuCard(jp)
        self.d1_card = DriveCard("Main Drive", "メイン", SKY, jp)
        self.d2_card = DriveCard("Secondary Drive", "サブ", PEACH, jp)
        self.net_card = NetCard(jp)
        self.mem_card = MemCard(jp)
        grid.addWidget(self.mascot_card, 0, 0, 3, 1)
        grid.addWidget(self.cpu_card, 0, 1)
        grid.addWidget(self.gpu_card, 0, 2)
        grid.addWidget(self.d1_card, 1, 1)
        grid.addWidget(self.d2_card, 1, 2)
        grid.addWidget(self.mem_card, 2, 1)
        grid.addWidget(self.net_card, 2, 2)
        grid.setColumnStretch(1, 1); grid.setColumnStretch(2, 1)
        for r, s in ((0, 5), (1, 4), (2, 4)):
            grid.setRowStretch(r, s)

        # sensors
        sec = cfg["secondary_mount"] or S.guess_secondary_mount(cfg["main_mount"])
        self.cpu = S.CpuReader()
        self.gpu = S.GpuReader(cfg["refresh_ms"])
        self.d1 = S.DriveReader("Main drive", cfg["main_mount"])
        self.d2 = S.DriveReader("Secondary drive", sec)
        self.net = S.NetReader(cfg["network_interface"] or None)
        self.memr = S.MemReader()
        self.mood_state = {}
        self.mood_key = None
        self.click_until = 0.0
        self.love_until = 0.0
        self.anger = 0.0          # rises with each click, cools down over time
        self.anger_level = 0      # 0 = happy, 1 = annoyed, 2 = angry (sulking)
        self.last_click = 0.0
        self.calm_since = time.monotonic()
        self.mascot_card.mascot.on_click = self.poke

        self.timer = QTimer(self, timeout=self.refresh); self.timer.start(int(cfg["refresh_ms"]))
        self._last_anim = time.monotonic()
        self.anim = QTimer(self, timeout=self.animate)
        self.anim.start(40)
        QTimer.singleShot(300, self.refresh)
        DIALOG_VARS["name"] = cfg["mascot_name"]
        self.mascot_card.bubble.say(line("greeting"))
        self.click_until = time.monotonic() + 4

    def resizeEvent(self, e):
        self.bg.setGeometry(self.rect()); self.bg.lower()
        super().resizeEvent(e)

    def animate(self):
        now = time.monotonic(); dt = now - self._last_anim; self._last_anim = now
        self.bg.tick(dt)
        self.mascot_card.mascot.tick(dt)
        if self.anger > 0 and now - self.last_click > 2:     # cool down once you stop clicking
            self.anger = max(0.0, self.anger - 0.35 * dt)
            self._update_anger(now)

    def _update_anger(self, now) -> int:
        """Move between happy / annoyed / angry, with some hysteresis. Returns the old level."""
        old, lvl, a = self.anger_level, self.anger_level, self.anger
        if lvl == 0 and a >= 3.5:
            lvl = 1
        if lvl <= 1 and a >= 6.5:
            lvl = 2
        if lvl == 2 and a < 3.5:
            lvl = 1
        if lvl == 1 and a < 1.0:
            lvl = 0
        if lvl != old:
            self.anger_level = lvl
            mc = self.mascot_card
            if lvl == 2:
                mc.bubble.say(line("angry_first")); mc.mascot.shake(1.0); mc.mascot.set_mood("angry")
            elif lvl == 1 and old == 2:
                mc.bubble.say(line("calming_down")); mc.mascot.set_mood("annoyed")
            elif lvl == 0:
                mc.bubble.say(line("forgive")); mc.mascot.set_mood("happy")
                self.mood_key = None
            self.click_until = now + 5
        return old

    def _fresh(self, category):
        """Random line from a category that isn't the one she's already saying."""
        return line(category, exclude=self.mascot_card.bubble.full)

    def poke(self):
        mc = self.mascot_card
        now = time.monotonic()
        # clicks close together count more; a single click after a long pause barely matters
        self.anger = min(10.0, self.anger + (1.0 if now - self.last_click < 4 else 0.5))
        self.last_click = now
        old = self._update_anger(now)
        self.click_until = now + 5
        if self.anger_level == 0:
            mc.bubble.say(self._fresh("click"))
            self.love_until = now + 4
            mc.mascot.poke()
            mc.mascot.set_mood("love")
        elif self.anger_level == 1:
            if old == 0:
                mc.bubble.say(line("annoyed_first"))
            else:
                mc.bubble.say(self._fresh("annoyed"))
            mc.mascot.shake(0.4)
            mc.mascot.set_mood("annoyed")
        elif old == 2:                        # already sulking
            mc.bubble.say(self._fresh("sulking"))
            mc.mascot.shake(0.3)

    def refresh(self):
        c, g, d1, d2, n = self.cpu.read(), self.gpu.read(), self.d1.read(), self.d2.read(), self.net.read()
        m = self.memr.read()
        self.cpu_card.update_from(c, self.cfg)
        self.gpu_card.update_from(g, self.cfg)
        self.d1_card.update_from(d1, self.cfg)
        self.d2_card.update_from(d2, self.cfg)
        self.net_card.update_from(n, self.cfg)
        self.mem_card.update_from(m, self.cfg)
        mc = self.mascot_card
        mc.info.set("Uptime", fmt_uptime(time.time() - psutil.boot_time()))

        f0 = lambda x: f"{x:.0f}" if x is not None else "--"
        DIALOG_VARS.update(cpu=f0(c.usage), cpu_temp=f0(c.temp_c), gpu=f0(g.usage), gpu_temp=f0(g.temp_c),
                           mem=f0(m.percent), swap=f0(m.swap_percent), top_app=m.top_name or "--",
                           uptime=fmt_uptime(time.time() - psutil.boot_time()),
                           time=time.strftime("%H:%M"))
        key, msg, alarmed = pick_mood(c, g, d1, d2, n, m.percent, self.cfg, self.mood_state, m.swap_percent)
        now = time.monotonic()
        calm = key.startswith("idle") and c.usage < 8 and n.down_bps < 50 * 1024
        if not calm:
            self.calm_since = now
        mood = mascot_mood(key)
        if not alarmed and self.anger_level:
            mood = "angry" if self.anger_level == 2 else "annoyed"
        elif not alarmed and now < self.love_until:
            mood = "love"
        elif mood == "happy" and now - self.calm_since > 30 and self.cfg["dance"] != "always":
            mood = "sleepy"
            if self.mood_key != "sleepy":
                self.sleepy_line = line("sleepy")
            key, msg = "sleepy", self.sleepy_line
        mc.mascot.set_mood(mood)
        mode = self.cfg["dance"]
        dancing = (mode == "always" and mood not in ("panic", "worried", "annoyed", "angry")) or \
                  (mode == "active" and mood in ("gaming", "excited", "busy", "love"))
        mc.mascot.set_dancing(dancing, bpm=100 + c.usage * 0.6)   # busier PC = faster dance
        if alarmed:
            mc.mascot.shake(0.8)
        if self.anger_level and not alarmed:
            self.click_until = max(self.click_until, now + 1.5)   # she's too busy sulking to chat
        if key != self.mood_key and (alarmed or time.monotonic() > self.click_until):
            self.mood_key = key
            mc.bubble.say(msg)

    def contextMenuEvent(self, e):
        m = QMenu(self)
        top = QAction("Always on top", m); top.setCheckable(True)
        top.setChecked(bool(self.windowFlags() & Qt.WindowStaysOnTopHint))
        top.toggled.connect(self._set_on_top)
        m.addAction(top)
        petals = QAction("Sakura petals", m); petals.setCheckable(True); petals.setChecked(self.bg.enabled)
        petals.toggled.connect(self._set_petals); m.addAction(petals)
        dance = QAction("Dance", m); dance.setCheckable(True); dance.setChecked(self.cfg["dance"] != "off")
        dance.toggled.connect(lambda on: self.cfg.__setitem__("dance", "always" if on else "off"))
        m.addAction(dance)
        m.addSeparator()
        m.addAction("Open config file", lambda: os.system(f"xdg-open '{CONFIG_PATH}' >/dev/null 2>&1 &"))
        m.addAction("Edit dialogue", lambda: os.system(f"xdg-open '{DIALOG_PATH}' >/dev/null 2>&1 &"))
        m.addAction("Reload dialogue", self.reload_dialog)
        m.addAction("Quit", self.close)
        m.exec(e.globalPos())

    def reload_dialog(self):
        global DIALOG
        DIALOG = load_dialog()
        self.mood_state.clear(); self.mood_key = None
        self.mascot_card.bubble.say(line("click"))
        self.click_until = time.monotonic() + 4

    def _set_on_top(self, on):
        self.setWindowFlag(Qt.WindowStaysOnTopHint, on); self.show()

    def _set_petals(self, on):
        self.bg.enabled = on
        self.bg.petals = [self.bg._new(random.random()) for _ in range(18)] if on else []
        self.bg.update()

    def closeEvent(self, e):
        self.gpu.close()
        super().closeEvent(e)


def main():
    app = QApplication(sys.argv)
    app.setApplicationName("Kawaii Monitor")
    app.setDesktopFileName("kawaii-monitor")
    f = QFont(pick_font_family()); f.setPixelSize(13); app.setFont(f)
    cfg = load_config()
    apply_theme(cfg["theme"])
    global DIALOG
    DIALOG = load_dialog()
    pk = f"rgba({PINK.red()},{PINK.green()},{PINK.blue()},85)"
    app.setStyleSheet(f"""
        QMenu {{ background:{MENU_BG}; color:{TEXT}; border:1px solid {PINK.name()}; border-radius:8px; padding:6px; }}
        QMenu::item {{ padding:6px 18px; border-radius:6px; }}
        QMenu::item:selected {{ background:{pk}; }}
        QToolTip {{ background:{BUBBLE_BG.name()}; color:{BUBBLE_TEXT}; border:1px solid {PINK.name()}; }}
    """)
    w = MainWindow(cfg)
    w.show()
    sys.exit(app.exec())


if __name__ == "__main__":
    main()
