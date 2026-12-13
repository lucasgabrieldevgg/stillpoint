"""System tray icon: the same circle-pulse as the Linux tray, drawn with QPainter.

Shape and behaviour come from `stillpoint.bandeja_x11.desenhar`: a track ring (so the icon exists
on light and dark task bars), a state arc whose sweep grows with the state, and a centre dot.
calm/attention = amber, choking = coral. Left click opens the window; right click gives
Open Stillpoint / Take care automatically / Release everything / Exit.

PySide6 is imported lazily so this module imports on Linux without it.
"""
from __future__ import annotations

import logging

from . import theme_win

log = logging.getLogger(__name__)

STRINGS_EN: dict[str, str] = {
    "open": "Open Stillpoint",
    "auto": "Take care automatically",
    "release": "Release everything",
    "exit": "Exit",
    "tip_calm": "Stillpoint: everything is breathing",
    "tip_attention": "Stillpoint: the memory is getting tight ({pressure:.0f}, estimated)",
    "tip_choking": "Stillpoint: the system is struggling for memory ({pressure:.0f}, estimated)",
    "unavailable": "The task bar did not offer a notification area for Stillpoint. "
                   "Use the window instead.",
}


def state_for(pressure: float) -> str:
    if pressure >= 35:
        return "choking"
    if pressure >= 12:
        return "attention"
    return "calm"


def tip_for(state: str, pressure: float) -> str:
    return STRINGS_EN[f"tip_{state}"].format(pressure=pressure)


def draw_pulse(px: int, state: str, p: theme_win.Palette):
    """QIcon with the pulse. `px` is the drawn size; Windows task bars are DPI-scaled, so the
    pixmap is rendered at the device pixel ratio the icon reports."""
    from PySide6.QtCore import QPointF, QRectF, Qt
    from PySide6.QtGui import QIcon, QPainter, QPen, QPixmap
    icon = QIcon()
    for scale in (1, 2):
        size = px * scale
        pm = QPixmap(size, size)
        pm.fill(Qt.transparent)
        pm.setDevicePixelRatio(scale)
        tr = QPainter(pm)
        tr.setRenderHint(QPainter.Antialiasing)
        # track ring translucent white/black depending on the panel
        track = QPen(theme_win.qcolor(p.text, 0.22 if p.dark else 0.25),
                     max(1.8, px * 0.10), Qt.SolidLine, Qt.RoundCap)
        tr.setPen(track)
        r = px * 0.33
        tr.drawEllipse(QPointF(px / 2, px / 2), r, r)
        sweep = {"calm": 0.42, "attention": 0.70, "choking": 1.0}.get(state, 0.42)
        color = p.warn if state == "choking" else p.accent
        tr.setPen(QPen(theme_win.qcolor(color), max(1.8, px * 0.10), Qt.SolidLine, Qt.RoundCap))
        tr.drawArc(QRectF(px / 2 - r, px / 2 - r, 2 * r, 2 * r), 90 * 16, int(-sweep * 360 * 16))
        tr.setPen(Qt.NoPen)
        tr.setBrush(theme_win.qcolor(color))
        tr.drawEllipse(QPointF(px / 2, px / 2), px * 0.11, px * 0.11)
        tr.end()
        icon.addPixmap(pm)
    return icon


class Tray:
    """Owns the QSystemTrayIcon and its menu. Callbacks are plain functions from app_win."""

    def __init__(self, app, on_open, on_auto, on_release, on_exit, p: theme_win.Palette | None = None) -> None:
        from PySide6.QtWidgets import QMenu, QSystemTrayIcon
        self.p = p or theme_win.palette()
        self.app = app
        self.on_release = on_release
        self.state = "calm"
        self.auto = False
        self.icon = QSystemTrayIcon(draw_pulse(32, "calm", self.p), app)
        self.menu = QMenu()
        self.open_action = self.menu.addAction(STRINGS_EN["open"])
        self.open_action.triggered.connect(lambda *_: on_open())
        self.auto_action = self.menu.addAction(STRINGS_EN["auto"])
        self.auto_action.setCheckable(True)
        self.auto_action.triggered.connect(lambda checked: on_auto(bool(checked)))
        self.release_action = self.menu.addAction(STRINGS_EN["release"])
        self.release_action.triggered.connect(lambda *_: on_release())
        self.menu.addSeparator()
        self.exit_action = self.menu.addAction(STRINGS_EN["exit"])
        self.exit_action.triggered.connect(lambda *_: on_exit())
        self.icon.setContextMenu(self.menu)
        self.icon.setToolTip(tip_for("calm", 0.0))
        # Left / double click opens the window. A right click shows the context menu by
        # itself because we called setContextMenu, so it needs no handler here.
        self.icon.activated.connect(
            lambda reason: on_open() if reason in (QSystemTrayIcon.Trigger, QSystemTrayIcon.DoubleClick) else None)
        self.active = QSystemTrayIcon.isSystemTrayAvailable()
        self.icon.show()
        try:
            app.setQuitOnLastWindowClosed(False)   # closing the window keeps it in the tray
        except Exception:
            pass

    def update(self, state: str, pressure: float) -> None:
        """Repaint only when the state band changes: a per-second icon churn is noise."""
        if state != self.state:
            self.state = state
            self.icon.setIcon(draw_pulse(32, state, self.p))
        self.icon.setToolTip(tip_for(state, pressure))

    def set_auto(self, on: bool) -> None:
        self.auto = on
        self.auto_action.setChecked(on)

    def notify_unavailable(self) -> str | None:
        return None if self.active else STRINGS_EN["unavailable"]

    def close(self) -> None:
        self.icon.hide()
